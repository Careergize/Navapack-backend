from datetime import timedelta
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from accounts.models import Role, User
from erp.models import ProductionMachine, SharedEntry
from .catalog_models import Consumable, SpareItem
from .catalogue_service import balance, post_movement
from uuid import uuid4


class PreventiveWorkflowTests(TestCase):
    url = '/api/erp/machine-preventives/'

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='clerk', assigned_role=Role.objects.get(code='receptionist'))
        self.client.force_authenticate(self.user)
        SharedEntry.objects.create(key='master-departments', content=[{'id': 'd1', 'name': 'Press room'}], updated_by=self.user)
        self.machine = ProductionMachine.objects.create(name='Press 4', data={'type': 'Press', 'departmentId': 'd1'})
        self.oil = Consumable.objects.create(code='O1', name='Oil', unit='Litre', created_by=self.user)
        self.bearing = SpareItem.objects.create(code='B1', name='Bearing', unit='Each', category='LOCAL', created_by=self.user)
        admin = User.objects.create_superuser(username='stockadmin', password='test')
        for item in [self.oil, self.bearing]:
            post_movement(item.pk, dict(request_id=uuid4(), movement_type='IN', quantity=5, unit=item.unit,
                                        is_opening=True), admin, type(item))
        self.line = {'kind': 'Consumable', 'id': str(self.oil.pk), 'quantity': '2'}
        self.plan = {'machine': self.machine.pk, 'assigned_to': 'Engineer', 'work_type': 'Preventive service',
                     'tasks': ['Oil slide'], 'materials': [self.line]}
        self.result = {'signed_by': 'Ravi', 'service_date': timezone.localdate().isoformat(),
                       'tasks': [{'done': True, 'remarks': 'Lubricated and checked travel'}],
                       'materials': [self.line, {'kind': 'Spare', 'id': str(self.bearing.pk), 'quantity': '1'}]}

    def issue(self):
        reply = self.client.post(self.url, self.plan, format='json')
        self.assertEqual(reply.status_code, 201, reply.data)
        return self.url + str(reply.data['id']) + '/'

    def test_machine_register_add_and_edit_are_visible_in_preventives(self):
        url = '/api/erp/machines/'
        created = self.client.post(url, {'name': 'B14', 'departmentId': 'd1'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        machine_id = created.data['id']
        self.assertNotEqual(machine_id, str(self.machine.pk))
        self.assertIn(machine_id, [row['id'] for row in self.client.get(url).data['machines']])

        # A legacy row can have old metadata without a current department or process link.
        self.machine.data = {'name': 'Old label', 'departmentId': 'retired', 'processIds': ['999999']}
        self.machine.save(update_fields=['data'])
        edited = self.client.patch(f'{url}{self.machine.pk}/', {'notes': 'Checked'}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(edited.data['name'], 'Press 4')
        self.assertEqual(edited.data['departmentId'], 'retired')
        self.assertEqual(edited.data['processIds'], ['999999'])
        register = self.client.get(self.url).data
        machines = {row['id']: row for row in register['machines']}
        self.assertEqual(machines[machine_id]['name'], 'B14')
        self.assertEqual(machines[machine_id]['department'], 'Press room')
        self.assertEqual(machines[str(self.machine.pk)]['notes'], 'Checked')
        materials = {(row['kind'], row['code']): row for row in register['materials']}
        self.assertEqual(materials[('Consumable', 'O1')]['unit'], 'Litre')
        self.assertEqual(materials[('Spare', 'B1')]['unit'], 'Each')
        self.assertEqual(materials[('Spare', 'B1')]['category'], 'Local Spare')
        self.assertEqual(float(materials[('Consumable', 'O1')]['current_stock']), 5)

    def test_signed_return_history_print_and_retry(self):
        path = self.issue()
        self.assertEqual(self.client.post(self.url, self.plan, format='json').status_code, 409)
        self.machine.refresh_from_db()
        self.assertFalse(self.machine.data['active'])
        pdf = self.client.get(path + 'pdf/')
        self.assertTrue(b''.join(pdf.streaming_content).startswith(b'%PDF'))
        self.assertEqual(balance(self.oil)['current_stock'], 5)
        response = self.client.post(path + 'complete/', self.result, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.client.post(path + 'complete/', self.result, format='json').status_code, 409)
        self.machine.refresh_from_db()
        self.assertTrue(self.machine.data['active'])
        self.assertEqual(self.machine.data['serviceStatus'], 'Working (serviced)')
        self.assertEqual(balance(self.oil)['current_stock'], 3)
        self.assertEqual(balance(self.bearing)['current_stock'], 4)
        job = self.client.get(self.url).data['jobs'][0]
        self.assertEqual(job['machine_snapshot']['department'], 'Press room')
        self.assertEqual(job['tasks'][0]['remarks'], self.result['tasks'][0]['remarks'])
        self.assertEqual(job['completed_by'], 'clerk')
        self.assertEqual(job['materials'][1]['planned'], '0')

    def test_print_attachment_is_validated(self):
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        endpoint = self.issue() + 'pdf/'
        invalid = SimpleUploadedFile('seal.png', b'not an image', content_type='image/png')
        self.assertEqual(self.client.post(endpoint, {'seal': invalid}, format='multipart').status_code, 400)
        stream = BytesIO()
        Image.new('RGB', (20, 20), 'blue').save(stream, format='PNG')
        signature = SimpleUploadedFile('signature.png', stream.getvalue(), content_type='image/png')
        response = self.client.post(endpoint, {'signature': signature}, format='multipart')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))

    def test_errors_leave_job_open_and_stock_intact(self):
        path = self.issue()
        self.result['materials'][1]['quantity'] = '6'
        for changes in [{}, {'tasks': []}, {'materials': []},
                        {'service_date': (timezone.localdate() + timedelta(days=1)).isoformat()}]:
            response = self.client.post(path + 'complete/', {**self.result, **changes}, format='json')
            self.assertEqual(response.status_code, 400, response.data)
        self.machine.refresh_from_db()
        self.assertFalse(self.machine.data['active'])
        self.assertEqual(balance(self.oil)['current_stock'], 5)
        self.assertIsNone(self.client.get(self.url).data['jobs'][0]['completed_at'])

    def test_reader_cannot_issue_or_complete(self):
        path = self.issue()
        reader = User.objects.create_user(username='reader', assigned_role=Role.objects.get(code='accounts'))
        self.client.force_authenticate(reader)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, self.plan, format='json').status_code, 403)
        self.assertEqual(self.client.post(path + 'complete/', self.result, format='json').status_code, 403)
