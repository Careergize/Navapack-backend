from uuid import uuid4

from accounts.identity import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import FinishedStockItem, SharedEntry


class WipTransferTests(APITestCase):
    def test_partial_transfer_replay_and_overpost(self):
        from accounting.models import PostingEvent

        user = get_user_model().objects.create_superuser(username='wip-transfer-test', password='local-test-password')
        self.client.force_authenticate(user)
        today = timezone.localdate()
        setup = self.client.post('/api/erp/accounting/setup/', {
            'company': 'WIP integration test', 'currency': 'UGX', 'startDate': today.isoformat(),
            'fiscalMonth': 1, 'valuation': 'weighted-average',
        }, format='json')
        self.assertEqual(setup.status_code, 200, setup.data)
        product = FinishedStockItem.objects.create(id='wip-test', name='Test film', category='packing',
                                                   unit='kg', opening_stock=0, opening_date=today)
        row = {'id': str(uuid4()), 'code': 'WIP-1', 'unit': 'kg', 'stage': 'Printing', 'group': 'Virgin',
               'date': today.isoformat(), 'quantity': '10', 'finishedProductId': product.pk}
        self.client.put('/api/erp/shared-entries/work-in-progress/', {
            'content': [row], 'commandId': str(uuid4()), 'expectedVersion': 0,
        }, format='json')
        url = '/api/erp/work-in-progress/transfers/'
        request = {'rowId': row['id'], 'quantity': '4.25', 'requestId': str(uuid4())}
        self.assertEqual(self.client.post(url, request, format='json').status_code, 400)
        review_url = '/api/erp/work-in-progress/review/'
        submitted = self.client.post(review_url, {'rowId': row['id'], 'requestId': str(uuid4()), 'action': 'submit'}, format='json')
        self.assertEqual(submitted.status_code, 201, submitted.data)
        approved = self.client.post(review_url, {'rowId': row['id'], 'requestId': str(uuid4()), 'action': 'approve'}, format='json')
        self.assertEqual(approved.status_code, 201, approved.data)
        saved = self.client.post(url, request, format='json')
        self.assertEqual(saved.status_code, 201, saved.data)
        self.assertEqual(self.client.post(url, request, format='json').status_code, 200)
        queued = PostingEvent.objects.get(pk=f"wip-transfer:{request['requestId']}")
        self.assertIsNone(queued.document_id)
        self.assertEqual(queued.payload['quantity'], '4.250000')
        self.assertEqual(self.client.post(url, {**request, 'quantity': '1'}, format='json').status_code, 409)
        self.assertEqual(self.client.post(url, {**request, 'requestId': str(uuid4()), 'quantity': '6'}, format='json').status_code, 400)
        entry = SharedEntry.objects.get(pk='work-in-progress')
        self.assertEqual(len(entry.content[0]['transfers']), 1)
        self.assertEqual(entry.content[0]['approvalStatus'], 'Approved')
        self.assertEqual([event['outcome'] for event in entry.content[0]['approvalHistory']], ['Pending', 'Approved'])
        forged = self.client.put('/api/erp/shared-entries/work-in-progress/', {
            'content': [row], 'commandId': str(uuid4()), 'expectedVersion': entry.version,
        }, format='json')
        self.assertEqual(forged.status_code, 400)
        receipts = self.client.get('/api/erp/finished-stock/').data['receipts']
        self.assertEqual([r['quantity'] for r in receipts if r.get('wipId') == row['id']], [4.25])
