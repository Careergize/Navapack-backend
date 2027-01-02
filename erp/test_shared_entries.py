from uuid import uuid4
from accounts.identity import get_user_model
from django.core.exceptions import ValidationError
from rest_framework.test import APITestCase
from .models import SharedEntry, EntryRevision, ProductionMachine
from accounts.models import Role


class SharedEntryTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user('entry-admin', role='admin', assigned_role=Role.objects.get(code='admin'))
        self.accounts = User.objects.create_user('entry-accounts', role='accounts', assigned_role=Role.objects.get(code='accounts'))
        self.store = User.objects.create_user('entry-store', role='store_keeper', assigned_role=Role.objects.get(code='store_keeper'))
        self.manager = User.objects.create_user('entry-manager', role='project_manager', assigned_role=Role.objects.get(code='project_manager'))
        self.qc = User.objects.create_user('entry-qc', role='qc_inspector', assigned_role=Role.objects.get(code='qc_inspector'))
        self.client.force_authenticate(self.admin)

    def save(self, key='commercial-prospects', content=None, version=0, command=None):
        return self.client.put(f'/api/erp/shared-entries/{key}/', {
            'commandId': command or str(uuid4()), 'expectedVersion': version,
            'content': content if content is not None else [{'id': 'p1', 'name': 'Customer prospect'}],
        }, format='json')

    def test_save_reload_other_account_and_management_history(self):
        response = self.save()
        self.assertEqual(response.status_code, 200, response.data)
        self.client.force_authenticate(self.manager)
        result = self.client.get('/api/erp/shared-entries/').data
        self.assertEqual(result['entries'][0]['content'][0]['name'], 'Customer prospect')
        event = self.client.get('/api/erp/management/activity/').data['results'][0]
        self.assertEqual(event['actorId'], str(self.admin.pk))
        self.assertEqual(event['version'], 1)
        self.assertEqual(event['content'][0]['id'], 'p1')

    def test_retry_is_idempotent_and_changed_retry_conflicts(self):
        command = str(uuid4())
        self.assertEqual(self.save(command=command).status_code, 200)
        self.assertEqual(self.save(command=command).status_code, 200)
        self.assertEqual(EntryRevision.objects.count(), 1)
        self.assertEqual(self.save(command=command, content=[]).status_code, 409)

    def test_stale_write_cannot_replace_another_users_change(self):
        self.save()
        response = self.save(content=[{'id': 'p2'}])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(SharedEntry.objects.get().content[0]['id'], 'p1')
        self.assertEqual(EntryRevision.objects.count(), 1)

    def test_revisions_are_retained_and_immutable(self):
        self.save()
        self.save(content=[{'id': 'p1', 'name': 'Revised'}], version=1)
        self.assertEqual(EntryRevision.objects.count(), 2)
        original = EntryRevision.objects.order_by('id').first()
        self.assertEqual(original.content[0]['name'], 'Customer prospect')
        with self.assertRaises(ValidationError):
            original.delete()
        with self.assertRaises(ValidationError):
            EntryRevision.objects.filter(pk=original.pk).update(content=[])

    def test_permissions_and_anonymous_access(self):
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save().status_code, 403)
        self.assertEqual(self.client.get('/api/erp/management/activity/').status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get('/api/erp/shared-entries/').status_code, 401)
        self.assertEqual(self.save().status_code, 401)

    def test_read_scope_hides_commercial_records_from_qc(self):
        self.save()
        self.client.force_authenticate(self.qc)
        response = self.client.get('/api/erp/shared-entries/').data
        self.assertNotIn('commercial-prospects', response['readable'])
        self.assertEqual(response['entries'], [])

    def test_department_add_rename_and_delete_protection(self):
        departments = [{'id': 'bag', 'name': 'Bag Machine'}, {'id': 'slitting', 'name': 'Slitting'}]
        self.assertEqual(self.save('master-departments', departments).status_code, 200)
        machine = ProductionMachine.objects.create(name='Bag 1', data={'department': 'Bag Machine'})
        renamed = [{'id': 'bag', 'name': 'Bag Making'}, departments[1]]
        self.assertEqual(self.save('master-departments', renamed, version=1).status_code, 200)
        machine.refresh_from_db()
        self.assertEqual(machine.data['departmentId'], 'bag')
        self.assertEqual(machine.data['department'], 'Bag Making')
        self.assertEqual(self.save('master-departments', [departments[1]], version=2).status_code, 400)
        self.assertEqual(self.save('master-departments', [renamed[0]], version=2).status_code, 200)
        self.assertEqual(len(SharedEntry.objects.get(pk='master-departments').content), 1)

    def test_department_names_are_unique_and_admin_only(self):
        self.assertEqual(self.save('master-departments', [{'id': 'a', 'name': 'Printing'}, {'id': 'b', 'name': 'printing'}]).status_code, 400)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('master-departments', [{'id': 'a', 'name': 'Printing'}]).status_code, 403)

    def test_purchase_order_writer_can_save_supplier_details(self):
        self.client.force_authenticate(self.store)
        supplier = {'id': 'supplier-1', 'name': 'Sample Supplier', 'materialSupplied': '',
                    'phone': '+256700000000', 'email': 'supplier@example.test',
                    'address': 'Kampala', 'tin': 'TIN-123'}
        response = self.save('master-suppliers', [supplier])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(SharedEntry.objects.get(pk='master-suppliers').content, [supplier])
        self.client.force_authenticate(self.qc)
        self.assertEqual(self.save('master-suppliers', [supplier], version=1).status_code, 403)

    def test_inactive_account_and_unknown_scope_fail_closed(self):
        self.assertEqual(self.save(key='unknown-ledger').status_code, 403)
        self.admin.is_active = False; self.admin.save()
        self.assertEqual(self.save().status_code, 403)

    def test_production_level_rates_and_per_product_selections(self):
        self.client.force_authenticate(self.accounts)
        rates = {'extruder': 1800, 'printing': 500, 'slitting': 500, 'bagMaking': 500}
        self.assertEqual(self.save('production-level-rates', rates).status_code, 200)
        self.assertEqual(self.save('production-level-rates', {**rates, 'extruder': -1}, version=1).status_code, 400)
        mix = {'id': 'm1', 'product': 'Bag', 'colour': '', 'levelIds': ['extruder', 'bagMaking'], 'lines': [{'id': 'a', 'item': 'Material', 'kg': 100, 'actualKg': None}]}
        self.assertEqual(self.save('costing-mixing', [mix]).status_code, 200)
        for levels in ([], ['unknown'], ['extruder', 'extruder']):
            self.assertEqual(self.save('costing-mixing', [{**mix, 'levelIds': levels}], version=1).status_code, 400)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('production-level-rates', rates, version=1).status_code, 403)
        entries = self.client.get('/api/erp/shared-entries/').data['entries']
        self.assertEqual(next(row for row in entries if row['key'] == 'costing-mixing')['content'][0]['levelIds'], ['extruder', 'bagMaking'])

    def test_product_prices_require_saved_mix_and_valid_costs(self):
        self.client.force_authenticate(self.accounts)
        record = {'id': 'price1', 'mixId': 'mix1', 'lines': [{'id': 'a', 'item': 'Material', 'priceKg': 3000, 'vatKg': 0}], 'batchKg': 100, 'wastePercent': 12, 'printingKg': 0, 'overheadKg': 2700, 'ohDeduction': 100, 'ledKg': 322, 'salesVatPercent': 18, 'margins': [5, 10, 20]}
        self.assertEqual(self.save('product-prices', [record]).status_code, 400)
        mix = {'id': 'mix1', 'product': 'Bag', 'colour': 'Black', 'lines': [{'id': 'a', 'item': 'Material', 'kg': 100, 'actualKg': None}]}
        self.assertEqual(self.save('costing-mixing', [mix]).status_code, 200)
        self.assertEqual(self.save('product-prices', [record]).status_code, 200)
        for change in ({'ohDeduction': -1}, {'batchKg': 0}, {'overheadKg': -1}, {'margins': []}, {'mixId': 'missing'}, {'lines': []}):
            self.assertEqual(self.save('product-prices', [{**record, **change}], version=1).status_code, 400)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('product-prices', [record], version=1).status_code, 403)
        entries = self.client.get('/api/erp/shared-entries/').data['entries']
        self.assertEqual(next(row for row in entries if row['key'] == 'product-prices')['content'], [record])

    def test_product_mixing_has_independent_items_and_validation(self):
        self.client.force_authenticate(self.accounts)
        first = {'id': 'mix1', 'product': 'Best_Carrier Bag', 'colour': 'Black', 'lines': [{'id': 'a', 'item': 'HD - RP - Jerry can / Nairobi', 'kg': 38.96, 'actualKg': 45}]}
        second = {'id': 'mix2', 'product': 'Other product', 'colour': '', 'lines': [{'id': 'b', 'item': 'Filler', 'kg': 10, 'actualKg': None}]}
        self.assertEqual(self.save('costing-mixing', [first, second]).status_code, 200)
        for bad in ({**first, 'lines': []}, {**first, 'product': ''}, {**first, 'lines': [{**first['lines'][0], 'kg': -1}]}):
            self.assertEqual(self.save('costing-mixing', [bad], version=1).status_code, 400)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('costing-mixing', [first], version=1).status_code, 403)
        entries = self.client.get('/api/erp/shared-entries/').data['entries']
        self.assertEqual(next(row for row in entries if row['key'] == 'costing-mixing')['content'], [first, second])

    def test_wip_revisions_require_admin_and_retain_prior_stage(self):
        row = {'id': 'wip-test', 'code': 'WIP-100', 'date': '2025-05-05', 'group': 'Virgin',
               'unit': 'kg', 'stage': 'Extrusion', 'quantity': '', 'cop': ''}
        self.assertEqual(self.save('work-in-progress', [row]).status_code, 200)
        self.assertEqual(self.save('work-in-progress', [{**row, 'stage': 'Printing'}], version=1).status_code, 200)
        original = EntryRevision.objects.get(entry_id='work-in-progress', version=1)
        self.assertEqual(original.content[0]['stage'], 'Extrusion')
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('work-in-progress', [row], version=2).status_code, 403)

    def test_import_row_retains_independent_settings_with_nullable_charges(self):
        defaults = {'exchangeRate': 4600, 'bagWeight': 25, 'iflPercent': 2.5, 'exciseUsdPerMT': 70,
                    'transportUsd': 3900, 'transportWeightKg': 25500, 'offloadingUgxPerBag': 200,
                    'bagPriceBasis': 'landed'}
        self.assertEqual(self.save('import-price-settings', defaults).status_code, 200)
        base = {'description': 'Test Grade', 'quantityMT': 25, 'usdPerMT': 1200}
        prior = {**base, 'id': 'prior'}
        current = {**base, 'id': 'current', 'settings': {**defaults, 'exchangeRate': 4700,
                   'iflPercent': None, 'vatPercent': None, 'ledtUgxPerKg': None}}
        self.assertEqual(self.save('import-prices', [prior, current]).status_code, 200)
        result = self.save('import-price-settings', {**defaults, 'exchangeRate': 5000}, version=1)
        self.assertEqual(result.status_code, 400, result.data)
        stored = SharedEntry.objects.get(pk='import-prices')
        self.assertEqual(stored.content, [prior, current])
        self.assertEqual(SharedEntry.objects.get(pk='import-price-settings').content, defaults)

    def test_import_prices_settings_and_permissions(self):
        self.client.force_authenticate(self.accounts)
        settings = {'exchangeRate': 4600, 'bagWeight': 25, 'iflPercent': 2.5, 'exciseUsdPerMT': 70, 'transportUsd': 3900, 'transportWeightKg': 25500, 'offloadingUgxPerBag': 200, 'bagPriceBasis': 'landed'}
        self.assertEqual(self.save('import-price-settings', settings).status_code, 200)
        for change in ({'exchangeRate': 0}, {'bagWeight': 0}, {'transportWeightKg': 0}, {'iflPercent': -1}, {'bagPriceBasis': 'invalid'}):
            self.assertEqual(self.save('import-price-settings', {**settings, **change}, version=1).status_code, 400)
        row = {'id': 'imp1', 'description': 'LLDPE 118WJ-SABIC', 'quantityMT': 24.75, 'usdPerMT': 1180}
        self.assertEqual(self.save('import-prices', [row]).status_code, 200)
        self.assertEqual(self.save('import-prices', [{**row, 'quantityMT': 0}], version=1).status_code, 400)
        self.assertEqual(self.save('import-prices', [row, row], version=1).status_code, 400)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('import-prices', [row], version=1).status_code, 403)
        self.assertEqual(self.save('import-price-settings', settings, version=1).status_code, 403)
        self.assertIn('import-prices', self.client.get('/api/erp/shared-entries/').data['readable'])

    def test_rm_bag_weight_setting(self):
        self.client.force_authenticate(self.accounts)
        self.assertEqual(self.save('rm-price-settings', {'bagWeight': 25}).status_code, 200)
        for value in (0, -1, True, '25', None):
            self.assertEqual(self.save('rm-price-settings', {'bagWeight': value}, version=1).status_code, 400)
        self.assertEqual(self.save('rm-prices', [{'id': 'rm1', 'label': 'Grade', 'bagPrice': 1180}]).status_code, 200)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('rm-price-settings', {'bagWeight': 50}, version=1).status_code, 403)
        entries = self.client.get('/api/erp/shared-entries/').data['entries']
        self.assertEqual(next(row for row in entries if row['key'] == 'rm-price-settings')['content']['bagWeight'], 25)

    def test_rm_prices_validation_and_permissions(self):
        row = {'id': 'rm1', 'label': 'Material grade', 'bagPrice': 1180, 'bagWeight': 25}
        self.client.force_authenticate(self.accounts)
        self.assertEqual(self.save('rm-prices', [row]).status_code, 200)
        for change in ({'bagWeight': 0}, {'bagWeight': -1}, {'bagPrice': -1}, {'label': ''}, {'bagWeight': True}):
            self.assertEqual(self.save('rm-prices', [{**row, **change}], version=1).status_code, 400)
        self.assertEqual(self.save('rm-prices', [row, row], version=1).status_code, 400)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save('rm-prices', [row], version=1).status_code, 403)
        result = self.client.get('/api/erp/shared-entries/').data
        self.assertEqual(next(entry for entry in result['entries'] if entry['key'] == 'rm-prices')['content'], [row])

    def test_currency_rate_append_only_and_validation(self):
        self.client.force_authenticate(self.accounts)
        rate = {'id': 'fx1', 'date': '2026-10-25', 'currency': 'USD', 'rate': 3700}
        saved_rate = {**rate, 'enteredBy': self.accounts.get_full_name() or self.accounts.get_username()}
        self.assertEqual(self.save(key='exchange-rates', content=[rate]).status_code, 200)
        self.assertEqual(self.save(key='exchange-rates', content=[], version=1).status_code, 400)
        self.assertEqual(self.save(key='exchange-rates', content=[{**rate, 'rate': -1}], version=1).status_code, 400)
        self.assertEqual(self.save(key='exchange-rates', content=[saved_rate, {**rate, 'id': 'fx2', 'rate': 3710, 'correctionOf': 'fx1'}], version=1).status_code, 200)

    def test_no_release_or_approval_bypass_through_supporting_storage(self):
        state = {'inspections': [], 'releases': [{'id': 'fake-release'}], 'nonConformances': []}
        self.assertNotEqual(self.save(key='quality-state', content=state).status_code, 200)
        self.assertNotEqual(self.save(key='costing-estimates', content=[{'id': 'fake', 'status': 'Approved'}]).status_code, 200)
        self.assertEqual(SharedEntry.objects.count(), 0)

    def test_management_history_filter_and_cursor(self):
        for version in range(3):
            self.save(content=[{'id': 'p1', 'name': str(version)}], version=version)
        result = self.client.get('/api/erp/management/activity/', {'key': 'commercial-prospects', 'before': 3})
        self.assertEqual([row['version'] for row in result.data['results']], [2, 1])
        self.assertEqual(self.client.get('/api/erp/management/activity/', {'before': 'bad'}).status_code, 400)

    def test_malformed_data_cannot_create_a_record(self):
        self.assertEqual(self.save(content={'bad': 'root'}).status_code, 400)
        response = self.client.put('/api/erp/shared-entries/commercial-prospects/', {'expectedVersion': True, 'commandId': str(uuid4()), 'content': []}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(SharedEntry.objects.exists())

    def test_quotation_workspaces_are_scoped_to_the_authenticated_author(self):
        draft = [{'id': 'q1', 'lines': [], 'events': [], 'responses': []}]
        self.assertEqual(self.save(key='quotation-workspace', content=draft).status_code, 200)
        self.client.force_authenticate(self.accounts)
        self.assertNotIn('quotation-workspace', [row['key'] for row in self.client.get('/api/erp/shared-entries/').data['entries']])
        self.assertEqual(self.save(key='quotation-workspace', content=draft).status_code, 200)
        self.assertEqual(SharedEntry.objects.filter(key__startswith='quotation-workspace:').count(), 2)
        self.client.force_authenticate(self.manager)
        self.assertEqual(len(self.client.get('/api/erp/management/activity/').data['results']), 2)

    def test_malformed_nested_quality_data_is_rejected(self):
        content = {'inspections': [None], 'releases': [], 'nonConformances': []}
        self.assertEqual(self.save(key='quality-state', content=content).status_code, 400)
        content['inspections'] = [{'id': 'i1', 'status': 'Draft'}, {'id': 'i1', 'status': 'Draft'}]
        self.assertEqual(self.save(key='quality-state', content=content).status_code, 400)

    def test_role_label_without_server_capability_cannot_write(self):
        unconfigured = get_user_model().objects.create_user('unconfigured-entry-user', role='admin')
        self.client.force_authenticate(unconfigured)
        self.assertEqual(self.save().status_code, 403)
