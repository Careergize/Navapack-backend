from uuid import uuid4

from rest_framework.test import APITestCase

from accounting.models import Book, Document, PostingEvent

from . import test_shared_entries
from .models import EntryRevision, FinishedStockItem, SharedEntry


class FinishedStockCorrectionTests(APITestCase):
    url = '/api/erp/finished-stock/corrections/'

    def setUp(self):
        test_shared_entries.SharedEntryTests.setUp(self)
        self.product = FinishedStockItem.objects.create(
            id='correction-fixture', name='Correction fixture', category='carrier-bags',
            unit='ctn', opening_stock=0, opening_date='2025-01-01',
        )
        base = {'productId': self.product.pk, 'unit': 'ctn'}
        ledger = {'allocations': [], 'dispatches': [], 'movements': [
            {**base, 'id': 'test-in', 'type': 'IN', 'quantity': 10, 'date': '2025-02-01',
             'reference': 'Receipt', 'movementPurpose': 'receipt',
             'receiptPricing': {'cartons': 10, 'kgPerCarton': 2, 'unitPrice': 5,
                                'currency': 'UGX', 'priceBasis': 'kg'},
             'quantitySnapshot': {'originalQuantity': 10, 'convertedKG': 20}},
            {**base, 'id': 'test-out', 'type': 'OUT', 'quantity': 6, 'date': '2025-02-03',
             'reference': 'Transfer', 'movementPurpose': 'transfer', 'remarks': 'Warehouse transfer'},
        ]}
        response = test_shared_entries.SharedEntryTests.save(self, key='inventory-ledger', content=ledger)
        self.assertEqual(response.status_code, 200, response.data)
        self.client.force_authenticate(self.accounts)

    def body(self, **changes):
        return {
            'commandId': str(uuid4()), 'productId': self.product.pk, 'movementId': 'test-in',
            'expectedDate': '2025-02-01', 'expectedQuantity': '10', 'expectedCorrectionId': None,
            'date': '2025-02-02', 'quantity': '8', 'reason': 'Verified against the warehouse count',
            **changes,
        }

    def test_accountant_corrects_in_and_out_with_an_idempotent_audit(self):
        body = self.body()
        for _ in range(2):
            response = self.client.post(self.url, body, format='json')
            self.assertEqual(response.status_code, 200, response.data)
        response = self.client.post(self.url, self.body(quantity='9'), format='json')
        self.assertEqual(response.status_code, 409, response.data)
        response = self.client.post(self.url, self.body(movementId='test-out', expectedQuantity='6',
                                    expectedDate='2025-02-03', date='2025-02-03', quantity='5'), format='json')
        self.assertEqual(response.status_code, 200, response.data)
        entry = SharedEntry.objects.get(pk='inventory-ledger')
        original, corrected = EntryRevision.objects.filter(entry=entry).order_by('version')[:2]
        self.assertEqual(original.content['movements'][0]['quantity'], 10)
        self.assertEqual(corrected.actor_id, self.accounts.pk)
        first, second = entry.content['movements']
        self.assertEqual((first['date'], first['quantity'], second['quantity']), ('2025-02-02', 8, 5))
        self.assertEqual(first['lastCorrection']['reason'], body['reason'])
        self.assertEqual(first['receiptPricing']['cartons'], 8)
        self.assertEqual(first['quantitySnapshot']['convertedKG'], 16)
        self.assertEqual(entry.version, 3)

    def test_permission_and_negative_historical_balance_are_enforced(self):
        self.client.force_authenticate(self.store)
        self.assertEqual(self.client.post(self.url, self.body(), format='json').status_code, 403)
        self.client.force_authenticate(self.accounts)
        for change in ({'quantity': '5'}, {'date': '2025-02-04'}):
            response = self.client.post(self.url, self.body(**change), format='json')
            self.assertEqual(response.status_code, 400, response.data)
            self.assertIn('historical stock negative', str(response.data))
        self.assertEqual(SharedEntry.objects.get(pk='inventory-ledger').version, 1)

    def test_pending_value_is_updated_and_posted_movement_is_protected(self):
        book = Book.all_objects.create(pk=1, company='Test', currency='UGX', start_date='2025-01-01',
                                       created_by=self.admin)
        event = PostingEvent.all_objects.create(company=book, source='finished-movement:test-in', actor=self.admin,
                                                payload={'quantity': '10', 'date': '2025-02-01', 'value': '100'})
        status_response = self.client.get(self.url, {'productId': self.product.pk})
        self.assertEqual(status_response.status_code, 200, status_response.data)
        self.assertEqual(status_response.data['statuses']['test-in'], 'Pending posting')
        body = self.body()
        response = self.client.post(self.url, body, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        event.refresh_from_db()
        self.assertEqual(event.payload['value'], '80.00')
        self.assertEqual(event.payload['date'], '2025-02-02')
        event.document = Document.all_objects.create(
            company=book, command=uuid4(), digest='original', kind='stock-receipt', number='TEST',
            date='2025-02-02', currency='UGX', total='80.00', actor=self.admin,
        )
        event.save(update_fields=['document'])
        response = self.client.post(self.url, self.body(expectedDate=body['date'], expectedQuantity='8',
                                    expectedCorrectionId=body['commandId'], quantity='9'), format='json')
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('accounting history', str(response.data))
