from decimal import Decimal
from rest_framework.test import APITestCase

from accounts.models import User
from .models import WipMonthlySnapshot


class WipMonthlyTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('wip-admin', password='Wip-test-password-938!')
        self.client.force_authenticate(self.admin)
        self.url = '/api/erp/work-in-progress/monthly/'
        self.payload = {
            'asOf': '2026-12-01', 'group': 'Virgin', 'unit': 'kg', 'version': 0,
            'rates': {'Clear Plain / LD': '7716.44', 'Clear Plain / HD': '8011.86'},
            'details': [
                {'size': '12', 'customer': 'A', 'quantities': {'Clear Plain / LD': '10.5', 'Clear Plain / HD': '2'}},
                {'size': '14', 'customer': 'B', 'quantities': {'Clear Plain / LD': '3.5'}},
            ],
        }

    def test_monthly_totals_and_independent_groups(self):
        response = self.client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(float(response.data['totalQuantity']), 16)
        self.assertEqual(Decimal(response.data['totalValue']), 14 * Decimal('7716.44') + 2 * Decimal('8011.86'))
        self.assertEqual(self.client.post(self.url, self.payload, format='json').status_code, 409)
        rp = {**self.payload, 'group': 'Reprocessed'}
        self.assertEqual(self.client.post(self.url, rp, format='json').status_code, 201)
        self.assertEqual(len(self.client.get(self.url).data), 2)
        self.assertEqual(WipMonthlySnapshot.objects.count(), 2)

    def test_updates_validate_and_check_version(self):
        saved = self.client.post(self.url, self.payload, format='json').data
        url = f"{self.url}{saved['id']}/"
        update = {**self.payload, 'version': 1, 'rates': {'Clear Plain / LD': '1', 'Clear Plain / HD': '2'}}
        response = self.client.put(url, update, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(float(response.data['totalValue']), 18)
        self.assertEqual(self.client.put(url, update, format='json').status_code, 409)
        invalid = {**self.payload, 'asOf': '2027-01-01'}
        self.assertEqual(self.client.put(url, {**invalid, 'version': 2}, format='json').status_code, 400)
        invalid = {**self.payload, 'rates': {'Clear Plain / LD': None, 'Clear Plain / HD': '1'}}
        self.assertEqual(self.client.post(self.url, invalid, format='json').status_code, 400)

    def test_access(self):
        self.client.force_authenticate(User.objects.create_user('wip-ordinary', password='Wip-test-password-938!'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.payload, format='json').status_code, 403)

    def test_optional_costing_breakdown(self):
        payload = {**self.payload, 'costing': {'Clear Plain / LD': {
            'sellingPrice': '11800', 'vatPercent': '18', 'ledPercent': '2.5',
            'marginPercent': '15', 'lessBMOH': '500', 'printing': '100', 'extruder': '200',
        }}}
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        cost = response.data['costSummary'][0]
        self.assertEqual(Decimal(cost['afterVat']), Decimal('10000'))
        expected = Decimal('10000') / Decimal('1.025') / Decimal('1.15') - Decimal('400')
        self.assertAlmostEqual(Decimal(cost['copWip']), expected, places=20)
        self.assertAlmostEqual(Decimal(cost['total']), expected * 14, places=20)
        self.assertEqual(Decimal(response.data['totalValue']), 14 * Decimal('7716.44') + 2 * Decimal('8011.86'))
        invalid = {**self.payload, 'costing': {'Unknown': {'sellingPrice': '100'}}}
        self.assertEqual(self.client.post(self.url, invalid, format='json').status_code, 400)
        saved = self.client.put(f"{self.url}{response.data['id']}/", {**self.payload, 'version': 1}, format='json')
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data['costing'], response.data['costing'])
        self.assertTrue(self.client.get(self.url + 'capabilities/').data['costing'])

    def test_delete_and_restore_preserve_data_and_check_version(self):
        saved = self.client.post(self.url, self.payload, format='json').data
        url = f"{self.url}{saved['id']}/"
        self.assertEqual(self.client.delete(url + '?version=2').status_code, 409)
        response = self.client.delete(url + '?version=1')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.client.get(self.url).data, [])
        archived = self.client.get(self.url, {'deleted': 'true'}).data
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]['details'], saved['details'])
        self.assertEqual(self.client.put(url, {**self.payload, 'version': 2}, format='json').status_code, 404)
        self.assertEqual(self.client.post(url + 'restore/', {'version': 1}, format='json').status_code, 409)
        restored = self.client.post(url + 'restore/', {'version': 2}, format='json')
        self.assertEqual(restored.status_code, 200, restored.data)
        self.assertEqual(restored.data['version'], 3)
        self.assertEqual(restored.data['details'], saved['details'])
