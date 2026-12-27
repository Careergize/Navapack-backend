from copy import deepcopy
from uuid import uuid4
from rest_framework.test import APITestCase
from . import test_shared_entries
from .models import FinishedStockItem, SharedEntry, EntryRevision


class StockReceiptReferenceTests(APITestCase):
    setUp = test_shared_entries.SharedEntryTests.setUp
    save = test_shared_entries.SharedEntryTests.save

    def ledger(self, reference=''):
        product=FinishedStockItem.objects.filter(unit='ctn').first()
        return {'movements':[{'id':'client-receipt-1','productId':product.pk,'date':product.opening_date.isoformat(),'type':'IN','quantity':10,'unit':'ctn','reference':reference,'movementPurpose':'receipt'}], 'allocations':[], 'dispatches':[]}

    def test_old_pending_receipt_can_retry_without_duplicate_stock(self):
        ledger=self.ledger();original=deepcopy(ledger);command=str(uuid4())
        result=self.save(key='inventory-ledger',content=ledger,command=command)
        self.assertEqual(result.status_code,200,result.data)
        stored=SharedEntry.objects.get(pk='inventory-ledger')
        self.assertEqual(stored.content['movements'][0]['reference'],'SIN-client-receipt-1')
        self.assertEqual(ledger,original)
        retry=self.save(key='inventory-ledger',content=ledger,command=command)
        self.assertEqual(retry.status_code,200,retry.data)
        stored.refresh_from_db();self.assertEqual(stored.version,1)
        self.assertEqual(len(stored.content['movements']),1)
        self.assertEqual(EntryRevision.objects.filter(entry_id='inventory-ledger').count(),1)

    def test_supplied_reference_is_preserved_and_whitespace_gets_system_reference(self):
        result=self.save(key='inventory-ledger',content=self.ledger('CLIENT-DOC-12'))
        self.assertEqual(result.status_code,200,result.data)
        ledger=SharedEntry.objects.get(pk='inventory-ledger').content
        self.assertEqual(ledger['movements'][0]['reference'],'CLIENT-DOC-12')
        ledger['movements'].append({**ledger['movements'][0],'id':'client-receipt-2','reference':'   '})
        result=self.save(key='inventory-ledger',content=ledger,version=1)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(SharedEntry.objects.get(pk='inventory-ledger').content['movements'][1]['reference'],'SIN-client-receipt-2')

    def test_permissions_qc_and_stock_out_reference_are_not_bypassed(self):
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save(key='inventory-ledger',content=self.ledger()).status_code,400)
        self.client.force_authenticate(self.accounts)
        self.assertEqual(self.save(key='inventory-ledger',content=self.ledger()).status_code,403)
        self.client.force_authenticate(self.admin)
        ledger=self.ledger();ledger['movements'][0].update(type='OUT',movementPurpose='transfer',remarks='Transfer')
        self.assertEqual(self.save(key='inventory-ledger',content=ledger).status_code,400)
        ledger=self.ledger();ledger['movements'][0].update(jobCardId='fake-job',manufacturingItemId='fake-item')
        self.assertEqual(self.save(key='inventory-ledger',content=ledger).status_code,400)
