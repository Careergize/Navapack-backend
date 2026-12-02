import uuid
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate
from accounts.models import User, Role
from .machine_views import MachineProductionEntries, InventoryMachines, InventoryMachineDetail
from .machine_models import MachineProductionEntry
from erp.models import ProductionMachine, ProductionProcess


class MachineProductionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='machine-test', assigned_role=Role.objects.get(code='production_operator'))
        self.factory = APIRequestFactory()
        self.machine = ProductionMachine.objects.create(name='Bag machine 1', data={'active': True})
        self.payload = dict(id=str(uuid.uuid4()), date='2026-01-01', machine='Bag machine 1', process='Bag making', shift='Night', start_time='22:00', end_time='06:00', overnight=True, idle_minutes=30, item='7 x 12', roll_weight_kg='88.500', output_weights_kg=['6.400', '6.400', '6.500'], waste_kg='3.500', operator='Operator A')
        self.payload['machine_record'] = str(self.machine.pk)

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
        for changes in ({'idle_minutes': 481}, {'waste_kg': '-1'}, {'output_weights_kg': ['0']}, {'date': '2099-01-01'}, {'overnight': False}, {'shift': 'Evening'}):
            with self.subTest(changes=changes):
                self.assertEqual(self.call(data={**self.payload, **changes}).status_code, 400)
        self.assertEqual(MachineProductionEntry.objects.count(), 0)

    def test_permissions(self):
        reader = User.objects.create_user(username='reader', assigned_role=Role.objects.get(code='accounts'))
        self.assertEqual(self.call(user=reader).status_code, 403)
        self.assertEqual(self.call('get', {}, user=reader).status_code, 200)
        outsider = User.objects.create_user(username='outsider', assigned_role=Role.objects.get(code='receptionist'))
        self.assertEqual(self.call('get', {}, user=outsider).status_code, 403)

    def machine_call(self, method='get', data=None, user=None, machine_id=None):
        request = getattr(self.factory, method)('/api/erp/machines/', data or {}, format='json')
        force_authenticate(request, user=user or self.user)
        if machine_id:
            return InventoryMachineDetail.as_view()(request, machine_id=machine_id)
        return InventoryMachines.as_view()(request)

    def test_register_create_selection_and_duplicates(self):
        manager = User.objects.create_user(username='manager', assigned_role=Role.objects.get(code='store_keeper'))
        process = ProductionProcess.objects.create(name='Printing', data={'department': 'Production'})
        payload = {'name': 'Printer 2', 'department': 'Printing', 'type': 'Printer', 'processIds': [str(process.pk)]}
        response = self.machine_call('post', payload, manager)
        self.assertEqual(response.status_code, 201, response.data)
        machine_id = response.data['id']
        self.assertTrue(ProductionMachine.objects.filter(pk=machine_id).exists())
        snapshot = self.machine_call()
        self.assertTrue(any(m['id'] == machine_id for m in snapshot.data['machines']))
        self.assertFalse(snapshot.data['canAdd'])
        self.assertEqual(self.machine_call('post', {**payload, 'name': 'printer 2'}, manager).status_code, 400)
        self.assertEqual(self.machine_call('post', {**payload, 'name': 'New', 'processIds': ['999999']}, manager).status_code, 400)
        entry = self.call(data={**self.payload, 'machine_record': machine_id, 'process': 'Printing', 'machine': 'Spoofed machine'})
        self.assertEqual(entry.status_code, 201, entry.data)
        self.assertEqual(entry.data['machine'], 'Printer 2')
        self.assertEqual(str(entry.data['machine_record']), machine_id)

    def test_archive_rename_preserves_history_and_retry(self):
        self.assertEqual(self.call().status_code, 201)
        manager = User.objects.create_user(username='manager', assigned_role=Role.objects.get(code='production_manager'))
        response = self.machine_call('patch', {'name': 'Renamed machine', 'active': False}, manager, self.machine.pk)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.call().status_code, 200)
        self.assertEqual(MachineProductionEntry.objects.get().machine, 'Bag machine 1')
        self.payload['id'] = str(uuid.uuid4())
        self.assertEqual(self.call().status_code, 400)

    def test_register_permission_and_required_machine(self):
        self.assertEqual(self.machine_call('post', {'name': 'Forbidden'}).status_code, 403)
        self.assertEqual(self.machine_call('patch', {'active': False}, machine_id=self.machine.pk).status_code, 403)
        self.assertEqual(self.call(data={**self.payload, 'machine_record': 999999}).status_code, 400)
        payload = {k: v for k, v in self.payload.items() if k != 'machine_record'}
        self.assertEqual(self.call(data=payload).status_code, 201)

    def test_waste_only_entry_and_retry(self):
        payload = {'id': str(uuid.uuid4()), 'waste_kg': '1.250'}
        response = self.call(data=payload)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(response.data['machine_record'])
        self.assertIsNone(response.data['running_minutes'])
        self.assertIsNone(response.data['output_kg'])
        self.assertIsNone(response.data['waste_percent'])
        self.assertIsNone(response.data['roll_weight_kg'])
        self.assertEqual(self.call(data=payload).status_code, 200)
        self.assertEqual(MachineProductionEntry.objects.count(), 1)

    def test_waste_is_required_and_other_fields_can_be_empty(self):
        self.assertEqual(self.call(data={'id': str(uuid.uuid4())}).status_code, 400)
        self.assertEqual(self.call(data={'id': str(uuid.uuid4()), 'waste_kg': None}).status_code, 400)
        payload = {**self.payload, 'machine_record': None, 'process': '', 'shift': '', 'start_time': None, 'end_time': None, 'idle_minutes': None, 'cartons': None, 'roll_weight_kg': None, 'item': '', 'operator': '', 'output_weights_kg': [], 'waste_kg': '0'}
        response = self.call(data=payload)
        self.assertEqual(response.status_code, 201, response.data)

    def test_legacy_records_remain_readable(self):
        self.assertEqual(self.call().status_code, 201)
        MachineProductionEntry.objects.update(machine_record=None)
        response = self.call('get', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['entries'][0]['machine'], 'Bag machine 1')

    def test_machine_type_and_processes_are_optional(self):
        manager = User.objects.create_user(username='optional-manager', assigned_role=Role.objects.get(code='store_keeper'))
        for extra in ({}, {'type': '', 'processIds': []}):
            with self.subTest(extra=extra):
                response = self.machine_call('post', {'name': 'Optional ' + str(len(extra)), 'department': 'Production', **extra}, manager)
                self.assertEqual(response.status_code, 201, response.data)
                self.assertEqual(response.data['type'], '')
                self.assertEqual(response.data['processIds'], [])

    def test_removed_details_are_not_exposed(self):
        self.machine.data.update(manufacturer='Legacy', model_number='M1', serial_number='S1', location='Old location')
        self.machine.save()
        response = self.machine_call()
        row = next(m for m in response.data['machines'] if m['id'] == str(self.machine.pk))
        for field in ('manufacturer', 'model_number', 'serial_number', 'location'):
            self.assertNotIn(field, row)
