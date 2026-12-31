from uuid import uuid4
from django.test import TestCase
from .models import SharedEntry, WorkflowJob, ProductionModelRevision
from . import test_production_workflow as fixtures


class CostingProductJobTests(TestCase):
    setUp = fixtures.ProductionWorkflowTests.setUp
    action = fixtures.ProductionWorkflowTests.action

    def product(self):
        mix = {'id': 'carrier-mix', 'product': 'Best_Carrier Bag', 'colour': 'Black',
               'lines': [{'id': 'a', 'item': 'Saved costing material', 'kg': 80, 'actualKg': 90}]}
        entry = SharedEntry.objects.create(key='costing-mixing', content=[mix], updated_by=self.users['receptionist'])
        return entry, mix

    def payload(self):
        return {'creationKey': str(uuid4()), 'itemName': 'Client text is not authoritative', 'quantity': 200, 'unit': 'kg',
                'costingMixId': 'carrier-mix', 'costingMixVersion': 1, 'mixingBasis': 'kg', 'mixingOutputKG': 100,
                'mixingMaterials': {'a': self.raw.pk}, 'requiredDate': self.body['items'][0]['requiredDate'],
                'jobRouting': [{**self.model['routing'][0], 'inputUnit': 'kg', 'outputUnit': 'kg'}]}

    def test_saved_costing_product_loads_mixing_and_scales_requirements(self):
        entry, mix = self.product()
        options = self.client.get('/api/erp/production-workflow/order-options/').data
        self.assertEqual(options['costingProducts'], [{'mix': mix, 'version': entry.version}])
        body = self.payload()
        result = self.client.post('/api/erp/production-workflow/jobs/', body, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        child = result.data['manufacturingItems'][0]
        self.assertEqual(child['product'], 'Best_Carrier Bag - Black')
        self.assertEqual(child['requiredMaterials'][0]['requiredQuantity'], 160)
        self.assertEqual(child['costingMixing']['mix'], mix)
        self.assertNotIn('finishedProductId', child)
        self.assertEqual(ProductionModelRevision.objects.count(), 1)
        self.assertEqual(self.client.post('/api/erp/production-workflow/jobs/', body, format='json').status_code, 200)
        entry.content[0]['lines'][0]['kg'] = 99
        entry.version = 2
        entry.save()
        saved = WorkflowJob.objects.get().data
        self.assertEqual(saved['manufacturingItems'][0]['costingMixing']['mix']['lines'][0]['kg'], 80)
        costing = self.action(saved, 'costing', 'production_manager', itemId=child['id'])
        self.assertEqual(costing.status_code, 200, costing.data)
        self.assertEqual(costing.data['manufacturingItems'][0]['plannedCosting']['input']['materials'][0]['quantity'], 160)

    def test_actual_mixing_basis_and_explicit_output_yield(self):
        self.product()
        body = {**self.payload(), 'mixingBasis': 'actualKg', 'mixingOutputKG': 80}
        result = self.client.post('/api/erp/production-workflow/jobs/', body, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data['manufacturingItems'][0]['requiredMaterials'][0]['requiredQuantity'], 225)

    def test_invalid_or_stale_mix_does_not_create_a_job(self):
        self.product()
        for change in ({'costingMixId': 'missing'}, {'costingMixVersion': 2}, {'mixingMaterials': {}},
                       {'mixingMaterials': {'a': 'not-a-material'}}, {'mixingOutputKG': 0}, {'unit': 'ctn'},
                       {'mixingBasis': 'guessed'}, {'itemId': 'unconfirmed-finished-product'}):
            with self.subTest(change=change):
                result = self.client.post('/api/erp/production-workflow/jobs/', {**self.payload(), **change}, format='json')
                self.assertEqual(result.status_code, 400, result.data)
        self.assertFalse(WorkflowJob.objects.exists())

    def test_missing_actual_mixing_is_not_treated_as_zero(self):
        entry, _ = self.product()
        entry.content[0]['lines'][0]['actualKg'] = None
        entry.save()
        result = self.client.post('/api/erp/production-workflow/jobs/', {**self.payload(), 'mixingBasis': 'actualKg'}, format='json')
        self.assertEqual(result.status_code, 400, result.data)
        self.assertFalse(WorkflowJob.objects.exists())

    def test_manual_job_uses_one_saved_actual_batch_and_exact_stock_links(self):
        entry, _ = self.product()
        entry.content[0]['lines'][0]['item'] = self.raw.name
        entry.save()
        body = self.payload()
        for key in ('quantity', 'unit', 'mixingBasis', 'mixingOutputKG', 'mixingMaterials'):
            body.pop(key)
        result = self.client.post('/api/erp/production-workflow/jobs/', body, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        child = result.data['manufacturingItems'][0]
        self.assertEqual(child['qty'], 90)
        self.assertEqual(child['costingMixing']['basis'], 'actualKg')
        self.assertEqual(child['requiredMaterials'][0]['materialId'], self.raw.pk)
        self.assertEqual(child['requiredMaterials'][0]['requiredQuantity'], 90)

    def test_actual_batch_rejects_unmatched_stock_without_creating_job(self):
        self.product()
        body = self.payload()
        for key in ('quantity', 'unit', 'mixingBasis', 'mixingOutputKG', 'mixingMaterials'):
            body.pop(key)
        result = self.client.post('/api/erp/production-workflow/jobs/', body, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertFalse(WorkflowJob.objects.exists())
