import uuid
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate
from accounts.models import User, Role
from .machine_views import MachineProductionEntries, InventoryMachines, InventoryMachineDetail
from .machine_models import MachineProductionEntry, DailyRollSequence
from erp.models import ProductionMachine, ProductionProcess, SharedEntry


class MachineProductionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='machine-test', assigned_role=Role.objects.get(code='production_operator'))
        self.factory = APIRequestFactory()
        SharedEntry.objects.create(key='master-departments', content=[{'id': 'bag', 'name': 'Bag Machine'}, {'id': 'printing', 'name': 'Printing'}, {'id': 'production', 'name': 'Production'}], updated_by=self.user)
        self.machine = ProductionMachine.objects.create(name='Bag machine 1', data={'active': True, 'departmentId': 'bag', 'department': 'Bag Machine'})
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
        self.assertEqual(response.data['department'], 'Bag Machine')
        self.assertEqual(response.data['department_master_id'], 'bag')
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

    def test_machine_department_link_and_snapshot(self):
        manager = User.objects.create_user(username='dept-manager', assigned_role=Role.objects.get(code='store_keeper'))
        response = self.machine_call('post', {'name': 'Linked machine', 'departmentId': 'printing', 'department': 'Untrusted name'}, manager)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['department'], 'Printing')
        self.assertEqual(response.data['departmentId'], 'printing')
        self.assertEqual(self.machine_call('post', {'name': 'Unknown dept', 'departmentId': 'unknown'}, manager).status_code, 400)
        self.assertEqual(self.machine_call('post', {'name': 'No dept'}, manager).status_code, 400)
        self.assertEqual(self.call().status_code, 201)
        self.machine.data['departmentId'] = 'printing'
        self.machine.data['department'] = 'Printing'
        self.machine.save()
        self.assertEqual(self.call().status_code, 200)
        self.assertEqual(MachineProductionEntry.objects.get().department, 'Bag Machine')

    def test_date_and_saved_machine_filters_work_together(self):
        self.assertEqual(self.call().status_code, 201)
        other = ProductionMachine.objects.create(name='Bag machine 10', data={'active': True})
        self.assertEqual(self.call(data={**self.payload, 'id': str(uuid.uuid4()), 'machine_record': other.pk}).status_code, 201)
        self.assertEqual(self.call(data={**self.payload, 'id': str(uuid.uuid4()), 'date': '2026-01-02'}).status_code, 201)
        # Identity filtering includes the saved entry after a machine rename/deactivation.
        self.machine.name = 'Renamed bag machine'
        self.machine.data['active'] = False
        self.machine.save()
        response = self.call('get', {'date_from': '2026-01-01', 'date_to': '2026-01-01', 'machine_record': self.machine.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([str(row['id']) for row in response.data['entries']], [self.payload['id']])
        self.assertEqual(len(self.call('get', {}).data['entries']), 3)
        self.assertEqual(self.call('get', {'date_from': '2026-01-02', 'date_to': '2026-01-01'}).status_code, 400)

    def test_roll_numbers_use_entry_date_and_daily_sequence(self):
        first = self.call()
        self.assertEqual(first.data['roll_number'], 'ROLL-20260101-0001')
        retry = self.call()
        self.assertEqual(retry.data['roll_number'], first.data['roll_number'])
        self.assertEqual(DailyRollSequence.objects.get(date='2026-01-01').last_number, 1)
        second = self.call(data={**self.payload, 'id': str(uuid.uuid4()), 'roll_number': 'CLIENT-OVERRIDE'})
        self.assertEqual(second.data['roll_number'], 'ROLL-20260101-0002')
        next_day = self.call(data={**self.payload, 'id': str(uuid.uuid4()), 'date': '2026-01-02'})
        self.assertEqual(next_day.data['roll_number'], 'ROLL-20260102-0001')
        self.assertEqual(self.call(data={**self.payload, 'date': '2026-01-02'}).status_code, 409)

    def test_roll_number_validation_failures_and_legacy_collision(self):
        self.assertEqual(self.call(data={**self.payload, 'waste_kg': '-1'}).status_code, 400)
        self.assertFalse(DailyRollSequence.objects.exists())
        self.assertEqual(self.call().status_code, 201)
        MachineProductionEntry.objects.filter(pk=self.payload['id']).update(roll_number='ROLL-20260101-0002', roll_sequence=None)
        response = self.call(data={**self.payload, 'id': str(uuid.uuid4())})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['roll_number'], 'ROLL-20260101-0003')
        original = self.call()
        self.assertEqual(original.data['roll_number'], 'ROLL-20260101-0002')

    def test_supported_process_create_edit_and_permissions(self):
        from rest_framework.test import APIClient
        client = APIClient()
        manager = User.objects.create_user(username='process-manager', assigned_role=Role.objects.get(code='store_keeper'))
        client.force_authenticate(manager)
        body = {'name': 'Sealing', 'department': 'Bag Machine', 'inputUnit': 'kg', 'outputUnit': 'pcs', 'wasteUnit': 'kg'}
        response = client.post('/api/erp/production-workflow/processes/', body, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        process_id = response.data['id']
        self.machine.data['processIds'] = [process_id]
        self.machine.save()
        self.assertEqual(self.call(data={**self.payload, 'process': 'Sealing'}).status_code, 201)
        response = client.patch(f'/api/erp/production-workflow/processes/{process_id}/', {'name': 'Heat sealing'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['id'], process_id)
        self.machine.refresh_from_db()
        self.assertEqual(self.machine.data['processIds'], [process_id])
        self.assertEqual(MachineProductionEntry.objects.get().process, 'Sealing')
        self.assertEqual(self.call(data={**self.payload, 'id': str(uuid.uuid4()), 'process': 'Heat sealing'}).status_code, 201)
        duplicate = client.post('/api/erp/production-workflow/processes/', {**body, 'name': 'Cutting'}, format='json')
        self.assertEqual(duplicate.status_code, 201)
        self.assertEqual(client.patch(f'/api/erp/production-workflow/processes/{process_id}/', {'name': 'cutting'}, format='json').status_code, 400)
        client.force_authenticate(self.user)
        self.assertEqual(client.post('/api/erp/production-workflow/processes/', body, format='json').status_code, 403)
        self.assertEqual(client.patch(f'/api/erp/production-workflow/processes/{process_id}/', {'name': 'Forbidden'}, format='json').status_code, 403)

    def test_supported_process_units_can_be_omitted_or_cleared(self):
        from rest_framework.test import APIClient
        from erp.production_workflow import route
        from rest_framework.exceptions import ValidationError
        client = APIClient()
        manager = User.objects.create_user(username='optional-units', assigned_role=Role.objects.get(code='store_keeper'))
        client.force_authenticate(manager)
        response = client.post('/api/erp/production-workflow/processes/', {'name': 'Optional units', 'department': 'Bag Machine'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        process_id = response.data['id']
        for key in ('inputUnit', 'outputUnit', 'wasteUnit'):
            self.assertEqual(response.data[key], '')
        self.assertEqual(client.patch(f'/api/erp/production-workflow/processes/{process_id}/', {'inputUnit': 'kg', 'outputUnit': 'pcs', 'wasteUnit': 'kg'}, format='json').status_code, 200)
        response = client.patch(f'/api/erp/production-workflow/processes/{process_id}/', {'inputUnit': '', 'outputUnit': '', 'wasteUnit': ''}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        process = ProductionProcess.objects.get(pk=process_id)
        self.assertEqual([process.data[key] for key in ('inputUnit', 'outputUnit', 'wasteUnit')], ['', '', ''])
        with self.assertRaises(ValidationError):
            route([process.data])

    def test_delete_machine_permissions_and_history(self):
        self.assertEqual(self.machine_call('delete', machine_id=self.machine.pk).status_code, 403)
        admin = User.objects.create_superuser(username='machine-admin', password='test')
        self.assertTrue(self.machine_call(user=admin).data['canDelete'])
        unused = ProductionMachine.objects.create(name='Unused', data={})
        self.assertEqual(self.machine_call('delete', user=admin, machine_id=unused.pk).status_code, 204)
        self.assertFalse(ProductionMachine.objects.filter(pk=unused.pk).exists())
        self.assertEqual(self.machine_call('delete', user=admin, machine_id=unused.pk).status_code, 404)
        self.assertEqual(self.call().status_code, 201)
        self.assertEqual(self.machine_call('delete', user=admin, machine_id=self.machine.pk).status_code, 409)
        self.assertTrue(ProductionMachine.objects.filter(pk=self.machine.pk).exists())
        self.assertEqual(MachineProductionEntry.objects.count(), 1)

    def test_day_and_night_shift_without_times(self):
        for shift in ('Day', 'Night'):
            with self.subTest(shift=shift):
                payload = {key: value for key, value in self.payload.items() if key not in ('start_time', 'end_time', 'overnight')}
                payload.update(id=str(uuid.uuid4()), shift=shift)
                response = self.call(data=payload)
                self.assertEqual(response.status_code, 201, response.data)
                self.assertEqual(response.data['shift'], shift)
                self.assertIsNone(response.data['start_time'])
                self.assertIsNone(response.data['end_time'])
                self.assertIsNone(response.data['running_minutes'])
        self.assertEqual(MachineProductionEntry.objects.count(), 2)

    def test_department_options_and_department_only_waste(self):
        options = self.machine_call().data['departments']
        self.assertIn({'id': 'bag', 'name': 'Bag Machine'}, options)
        payload = {**self.payload, 'machine_record': None, 'department_master_id': 'printing'}
        response = self.call(data=payload)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['department'], 'Printing')
        self.assertEqual(response.data['department_master_id'], 'printing')
        self.assertEqual(self.call(data=payload).status_code, 200)
        payload.update(id=str(uuid.uuid4()), department_master_id='unknown')
        self.assertEqual(self.call(data=payload).status_code, 400)
        payload.update(id=str(uuid.uuid4()), machine_record=str(self.machine.pk), department_master_id='printing')
        response = self.call(data=payload)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['department_master_id'], 'bag')

    def test_production_stock_item_dropdown_options(self):
        from datetime import date
        from erp.models import FinishedStockItem
        item = FinishedStockItem.objects.create(id='production-stock-test', name='Test bag', category='flat-bags', size='7 x 12', unit='kg', opening_date=date(2026, 1, 1))
        response = self.call('get', {})
        self.assertEqual(response.status_code, 200)
        option = next(row for row in response.data['stockItems'] if row['id'] == item.pk)
        self.assertIn('Test bag', option['label'])
        self.assertIn('7 x 12', option['label'])
        saved = self.call(data={**self.payload, 'item': option['label']})
        self.assertEqual(saved.status_code, 201, saved.data)
        self.assertEqual(saved.data['item'], option['label'])
