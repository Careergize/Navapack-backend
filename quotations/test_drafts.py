from copy import deepcopy
from datetime import date
import json
from pathlib import Path
from uuid import uuid4
from accounts.identity import get_user_model
from rest_framework.test import APITestCase, APIClient
from .models import QuotationDraft


class DraftPersistenceTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('draft-owner', password='Draft-password-928!')
        self.client.force_authenticate(self.user)
        self.payload = json.loads(Path(__file__).with_name('sample.json').read_text())
        self.payload.update(id=str(uuid4()), rootId=str(uuid4()), date=date.today().isoformat(), salesRepresentative='Sales rep')
        self.payload['customer'].update(customerId='db:1', customerType='B2B')
        for line in self.payload['lines']:
            line.update(id=str(uuid4()), type='stock', productId='frontend-product-1')

    def save(self, payload=None, version=0):
        return self.client.post('/api/erp/quotation-drafts/', {'editor_data': payload or self.payload, 'expected_version': version}, format='json')

    def test_saved_draft_reloads_in_new_session_with_source_details(self):
        response = self.save()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(QuotationDraft.objects.count(), 1)
        fresh = APIClient(); fresh.force_authenticate(self.user)
        record = fresh.get('/api/erp/quotation-drafts/').data['results'][0]
        self.assertEqual(record['editor_data']['id'], self.payload['id'])
        self.assertEqual(record['editor_data']['salesRepresentative'], 'Sales rep')
        self.assertEqual(record['editor_data']['lines'][0]['productId'], 'frontend-product-1')
        self.assertEqual(record['editor_data']['lines'][0]['lineTotal'], '1200000.00')

    def test_planned_wip_product_is_reusable_and_can_be_updated_in_stock(self):
        from erp.models import SharedEntry, Unit

        Unit.objects.get_or_create(code='kg', defaults={'name': 'Kilogram'})
        line = self.payload['lines'][0]
        body = {'requestId': str(uuid4()), 'quotationId': self.payload['id'], 'lineId': line['id'],
                'code': 'Quote film', 'unit': 'kg', 'stage': 'Planned', 'group': 'Reprocessed',
                'date': self.payload['date'], 'size': '40 cm', 'grade': 'Blue', 'finish': 'Matte',
                'customer': 'Sample buyer', 'remarks': 'Artwork pending'}
        url = '/api/erp/quotation-wip-products/'
        saved = self.client.post(url, body, format='json')
        self.assertEqual(saved.status_code, 201, saved.data)
        self.assertEqual(self.client.post(url, body, format='json').data, saved.data)
        self.assertEqual(self.client.get(url).data, [saved.data])
        entry = SharedEntry.objects.get(pk='work-in-progress')
        row, = entry.content
        self.assertEqual(row['quantity'], '')
        self.assertEqual(row['cop'], '')
        self.assertEqual(row['remarks'], body['remarks'])
        self.assertEqual(row['quotationSource']['lineId'], line['id'])
        self.assertFalse(self.client.get('/api/erp/finished-stock/').data['receipts'])

        line.pop('productId')
        line.update(type='custom', wipId=row['id'], unit='kg')
        result = self.save()
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data['editor_data']['lines'][0]['wipId'], row['id'])
        result = self.client.put('/api/erp/shared-entries/work-in-progress/', {
            'content': [{**row, 'stage': 'Printing', 'quantity': '12.5'}],
            'commandId': str(uuid4()), 'expectedVersion': entry.version,
        }, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.client.get(url).data[0]['stage'], 'Printing')

    def test_finished_product_from_quote_reloads_with_details_and_no_receipt(self):
        line = self.payload['lines'][0]
        saved = self.client.post('/api/erp/finished-stock/', {
            'requestId': str(uuid4()), 'quotationId': self.payload['id'], 'quotationLineId': line['id'],
            'name': 'Finished quote film', 'category': 'packing', 'unit': 'ctn', 'size': '40 cm',
            'brand': 'Nava', 'packing_size': '10 rolls', 'customer': 'Sample buyer', 'subgroup': 'Film',
            'average_weight': '2.5', 'total_kg': '25',
        }, format='json')
        self.assertEqual(saved.status_code, 201, saved.data)
        self.assertEqual(saved.data['openingStock'], 0)
        self.assertIsNone(saved.data['sellingPriceUgx'])
        self.assertEqual(saved.data['quotationSource']['lineId'], line['id'])
        self.assertEqual(saved.data['dataNotes'], [])
        stock = self.client.get(f"/api/erp/finished-stock/items/{saved.data['id']}/").data
        self.assertEqual(stock['product']['subgroup'], 'Film')
        self.assertEqual(stock['product']['customer'], 'Sample buyer')
        self.assertEqual(stock['product']['totalKg'], 25)
        self.assertEqual(stock['settings']['averageWeight'], 2.5)
        self.assertFalse(self.client.get('/api/erp/finished-stock/').data['receipts'])

    def test_save_edits_same_row_with_version_and_rejects_stale_edit(self):
        self.assertEqual(self.save().status_code, 201)
        self.payload['salesRepresentative'] = 'Updated rep'
        response = self.save(version=1)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['version'], 2)
        self.assertEqual(self.save(version=1).data['version'], 2)  # lost-response replay
        self.payload['salesRepresentative'] = 'Stale rep'
        self.assertEqual(self.save(version=1).status_code, 409)
        self.assertEqual(QuotationDraft.objects.count(), 1)
        self.assertEqual(QuotationDraft.objects.get().editor_data['salesRepresentative'], 'Updated rep')

    def test_incomplete_draft_can_be_saved_and_forged_approval_is_discarded(self):
        self.payload['lines'] = []
        self.payload['customer']['name'] = ''
        self.payload.update(status='Approved', approval={'user': 'Forged manager'})
        response = self.save()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertNotIn('status', response.data['editor_data'])
        self.assertNotIn('approval', response.data['editor_data'])
        self.assertIsNone(response.data['review'])

    def test_drafts_are_owner_scoped(self):
        self.save()
        other = get_user_model().objects.create_superuser('other-draft-owner', password='Draft-password-928!')
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get('/api/erp/quotation-drafts/').data['count'], 0)
        self.assertEqual(self.client.get(f"/api/erp/quotation-drafts/{self.payload['id']}/").status_code, 404)
        self.assertEqual(self.save().status_code, 403)

    def test_submitted_draft_is_frozen_and_new_revision_is_saved_separately(self):
        self.save()
        public = deepcopy(self.payload)
        public['source_id'] = self.payload['id']
        quote = self.client.post('/api/erp/quotations/', public, format='json')
        self.assertEqual(quote.status_code, 201, quote.data)
        self.client.post(f"/api/erp/quotations/{quote.data['id']}/submit/")
        record = self.client.get(f"/api/erp/quotation-drafts/{self.payload['id']}/").data
        self.assertIsNotNone(record['review']['submitted_at'])
        self.payload['salesRepresentative'] = 'Changed after submit'
        self.assertEqual(self.save(version=1).status_code, 409)
        self.payload.update(id=str(uuid4()), revision=2)
        self.assertEqual(self.save().status_code, 201)
        self.assertEqual(QuotationDraft.objects.count(), 2)

    def test_delete_hides_quotation_and_prevents_resaving_deleted_record(self):
        self.assertEqual(self.save().status_code, 201)
        url = f"/api/erp/quotation-drafts/{self.payload['id']}/"
        public = deepcopy(self.payload)
        public['source_id'] = self.payload['id']
        snapshot = self.client.post('/api/erp/quotations/', public, format='json')
        self.assertEqual(snapshot.status_code, 201, snapshot.data)
        response = self.client.delete(url + '?expected_version=1')
        self.assertEqual(response.status_code, 204, response.data)
        self.assertEqual(self.client.get('/api/erp/quotation-drafts/').data['count'], 0)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertIn('deletedAt', QuotationDraft.objects.get().editor_data)
        self.assertEqual(self.client.get('/api/erp/quotations/').data['count'], 0)
        self.assertEqual(self.client.get(f"/api/erp/quotations/{snapshot.data['id']}/").status_code, 404)
        from .models import Quotation
        self.assertEqual(Quotation.objects.count(), 1)
        self.assertEqual(self.save(version=2).status_code, 409)

    def test_delete_rejects_other_owner_and_stale_version(self):
        self.save()
        url = f"/api/erp/quotation-drafts/{self.payload['id']}/"
        self.assertEqual(self.client.delete(url + '?expected_version=99').status_code, 409)
        other = get_user_model().objects.create_superuser('delete-other', password='Test-password-928!')
        self.client.force_authenticate(other)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertNotIn('deletedAt', QuotationDraft.objects.get().editor_data)

    def test_delete_protects_order_linked_quotations(self):
        self.payload['salesOrderId'] = 'existing-order'
        self.save()
        url = f"/api/erp/quotation-drafts/{self.payload['id']}/"
        self.assertEqual(self.client.delete(url).status_code, 409)
        self.assertNotIn('deletedAt', QuotationDraft.objects.get().editor_data)
