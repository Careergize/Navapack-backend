import uuid
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate
from accounts.models import User, Role
from .machine_views import MachineProductionEntries
from .machine_models import MachineProductionEntry


class MachineProductionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='machine-test', assigned_role=Role.objects.get(code='production_operator'))
        self.factory = APIRequestFactory()
        self.payload = dict(id=str(uuid.uuid4()), date='2026-01-01', machine='Bag machine 1', process='Bag making', shift='Night', start_time='22:00', end_time='06:00', overnight=True, idle_minutes=30, item='7 x 12', roll_weight_kg='88.500', output_weights_kg=['6.400', '6.400', '6.500'], waste_kg='3.500', operator='Operator A')

    def call(self, method='post', data=None, user=None):
        request = getattr(self.factory, method)('/api/erp/machine-production/', data if data is not None else self.payload, format='json')
        force_authenticate(request, user=user or self.user)
        return MachineProductionEntries.as_view()(request)

    def test_persistence_totals_and_retry(self):
        response = self.call()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['running_minutes'], 450)
        self.assertEqual(response.data['output_kg'], '19.300')
        self.assertEqual(self.call().status_code, 200)
        self.assertEqual(MachineProductionEntry.objects.count(), 1)
        self.payload['waste_kg'] = '4.000'
        self.assertEqual(self.call().status_code, 409)
        response = self.call('get', {'date_from': '2026-01-01', 'machine': 'Bag'})
        self.assertEqual(len(response.data['entries']), 1)

    def test_invalid_measurements_and_times(self):
        for changes in ({'idle_minutes': 481}, {'waste_kg': '-1'}, {'output_weights_kg': ['0']}, {'date': '2099-01-01'}, {'overnight': False}):
            with self.subTest(changes=changes):
                self.assertEqual(self.call(data={**self.payload, **changes}).status_code, 400)
        self.assertEqual(MachineProductionEntry.objects.count(), 0)

    def test_permissions(self):
        reader = User.objects.create_user(username='reader', assigned_role=Role.objects.get(code='accounts'))
        self.assertEqual(self.call(user=reader).status_code, 403)
        self.assertEqual(self.call('get', {}, user=reader).status_code, 200)
        outsider = User.objects.create_user(username='outsider', assigned_role=Role.objects.get(code='receptionist'))
        self.assertEqual(self.call('get', {}, user=outsider).status_code, 403)
