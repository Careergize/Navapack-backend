from uuid import uuid4
from rest_framework.test import APITestCase
from . import tests as baseline
from .models import Document, VoucherDraft


class VoucherWorkflowTests(APITestCase):
    setUp=baseline.AccountingTests.setUp
    master=baseline.AccountingTests.master

    def send(self,payload):
        return self.client.post('/api/erp/accounting/voucher-entry/',payload,format='json')

    def test_details_are_saved_with_posting_and_invalid_details_roll_back(self):
        p={'kind':'payment','commandId':str(uuid4()),'date':'2026-02-01','currency':'UGX','fx':'1',
           'ledgerAccount':'6100','cashAccount':'1100','amount':'100','narration':'Sample',
           'voucherDetails':{'reference':{'number':'REF-1','date':'2026-01-31'},'bank':{'bankName':'Sample Bank'}}}
        r=self.send(p)
        self.assertEqual(r.status_code,201,r.data)
        doc=Document.objects.get(pk=r.data['document'])
        self.assertEqual(doc.voucher_details,p['voucherDetails'])
        bad={**p,'commandId':str(uuid4()),'voucherDetails':{'unknown':{'x':'y'}}}
        self.assertEqual(self.send(bad).status_code,400)
        self.assertEqual(Document.objects.count(),1)

    def test_optional_draft_can_be_posted_once_and_cancelled_draft_cannot(self):
        p={'action':'save-draft','kind':'payment','date':'2026-02-01','status':'optional',
           'commandId':str(uuid4()),'formState':{'f':{'amount':'100'}}}
        r=self.send(p);self.assertEqual(r.status_code,201,r.data)
        draft=VoucherDraft.objects.get(pk=r.data['id'])
        self.assertEqual(Document.objects.count(),0)
        post={'kind':'payment','commandId':str(uuid4()),'date':'2026-02-01','currency':'UGX','fx':'1',
              'ledgerAccount':'6100','cashAccount':'1100','amount':'100','draftId':draft.pk}
        r=self.send(post);self.assertEqual(r.status_code,201,r.data)
        draft.refresh_from_db();self.assertEqual(draft.status,'posted')
        self.assertEqual(self.send(post).status_code,201)
        self.assertEqual(self.send({**post,'commandId':str(uuid4())}).status_code,400)
        r=self.send({**p,'commandId':str(uuid4())});self.assertEqual(r.status_code,201,r.data)
        cancelled=r.data['id']
        self.assertEqual(self.send({'action':'cancel-draft','draftId':cancelled}).status_code,200)
        self.assertEqual(self.send({**post,'commandId':str(uuid4()),'draftId':cancelled}).status_code,400)

    def test_future_post_dated_draft_is_not_posted(self):
        from datetime import date,timedelta
        future=(date.today()+timedelta(days=10)).isoformat()
        r=self.send({'action':'save-draft','kind':'payment','date':future,'status':'post-dated',
                     'commandId':str(uuid4()),'formState':{}})
        self.assertEqual(r.status_code,201,r.data)
        r=self.send({'kind':'payment','commandId':str(uuid4()),'date':future,'currency':'UGX','fx':'1',
                     'ledgerAccount':'6100','cashAccount':'1100','amount':'100','draftId':r.data['id']})
        self.assertEqual(r.status_code,400,r.data)
        self.assertFalse(Document.objects.exists())

    def test_effective_date_posts_in_effective_period(self):
        p={'kind':'payment','commandId':str(uuid4()),'date':'2026-02-01','effectiveDate':'2026-02-02',
           'currency':'UGX','fx':'1','ledgerAccount':'6100','cashAccount':'1100','amount':'100'}
        r=self.send(p)
        self.assertEqual(r.status_code,201,r.data)
        doc=Document.objects.get(pk=r.data['document'])
        self.assertEqual(str(doc.date),'2026-02-02')
        self.assertEqual(doc.voucher_details['effective']['voucherDate'],'2026-02-01')
        self.assertEqual(self.send({**p,'commandId':str(uuid4()),'voucherDetails':['invalid']}).status_code,400)

    def test_voucher_balances_can_be_requested_as_of_a_different_date(self):
        r=self.send({'kind':'payment','commandId':str(uuid4()),'date':'2026-02-01',
                     'currency':'UGX','fx':'1','ledgerAccount':'6100','cashAccount':'1100','amount':'100'})
        self.assertEqual(r.status_code,201,r.data)
        url='/api/erp/accounting/voucher-entry/'
        before=self.client.get(url,{'date':'2026-02-02','balanceDate':'2026-01-31'})
        after=self.client.get(url,{'date':'2026-02-02','balanceDate':'2026-02-02'})
        self.assertEqual(before.status_code,200)
        self.assertEqual(after.status_code,200)
        def balance(response):
            from decimal import Decimal
            return Decimal(next(a['balance'] for a in response.data['accounts'] if a['code'].endswith('1100')))
        self.assertEqual(balance(after)-balance(before),-100)

    def test_correction_reverses_and_replaces_atomically(self):
        original={'kind':'payment','commandId':str(uuid4()),'date':'2026-02-01','currency':'UGX',
                  'fx':'1','ledgerAccount':'6100','cashAccount':'1100','amount':'100'}
        r=self.send(original);self.assertEqual(r.status_code,201,r.data)
        original_id=r.data['document']
        correction={**original,'commandId':str(uuid4()),'replaceId':original_id,
                    'correctionReason':'Correct amount','amount':'120'}
        bad={**correction,'commandId':str(uuid4()),'amount':'0'}
        self.assertEqual(self.send(bad).status_code,400)
        self.assertFalse(Document.objects.filter(reversal_of_id=original_id).exists())
        r=self.send(correction);self.assertEqual(r.status_code,201,r.data)
        self.assertTrue(Document.objects.filter(pk=r.data['reversalDocument'],reversal_of_id=original_id).exists())
        self.assertEqual(str(Document.objects.get(pk=r.data['document']).total),'120.00')
        self.assertEqual(self.send(correction).data,r.data)
        self.assertEqual(self.send({**correction,'commandId':str(uuid4())}).status_code,400)

    def test_receipts_and_payments_reconciles_and_excludes_transfers(self):
        from decimal import Decimal
        for p in [
            {'kind':'payment','ledgerAccount':'6100','cashAccount':'1100','amount':'100'},
            {'kind':'receipt','ledgerAccount':'4100','cashAccount':'1100','amount':'150'},
            {'kind':'transfer','fromAccount':'1100','toAccount':'1200','amount':'20'},
        ]:
            r=self.send({**p,'commandId':str(uuid4()),'date':'2026-02-01','currency':'UGX','fx':'1'})
            self.assertEqual(r.status_code,201,r.data)
        r=self.client.get('/api/erp/accounting/reports/',{'start':'2026-02-01','end':'2026-02-28'})
        self.assertEqual(r.status_code,200,r.data)
        data=r.data['receiptsAndPayments']
        incoming=sum((Decimal(v['amount']) for v in data['receipts']),Decimal(0))
        outgoing=sum((Decimal(v['amount']) for v in data['payments']),Decimal(0))
        self.assertEqual(incoming,150)
        self.assertEqual(outgoing,100)
        self.assertEqual(Decimal(data['opening'])+incoming-outgoing,Decimal(data['closing']))

    def test_statistics_counts_posted_and_cancelled_vouchers_in_period(self):
        payment={'kind':'payment','date':'2026-02-01','currency':'UGX','fx':'1',
                 'ledgerAccount':'6100','cashAccount':'1100','amount':'100'}
        self.assertEqual(self.send({**payment,'commandId':str(uuid4())}).status_code,201)
        draft=self.send({'action':'save-draft','kind':'payment','date':'2026-02-02','status':'optional',
                         'commandId':str(uuid4()),'formState':{}})
        self.assertEqual(draft.status_code,201,draft.data)
        self.assertEqual(self.send({'action':'cancel-draft','draftId':draft.data['id']}).status_code,200)
        r=self.client.get('/api/erp/accounting/statistics/',{'start':'2026-02-01','end':'2026-02-28'})
        self.assertEqual(r.status_code,200,r.data)
        payment=next(v for v in r.data['vouchers'] if v['name']=='Payment')
        self.assertEqual((payment['count'],payment['cancelled']),(1,1))
        self.assertEqual(len(payment['entries']),2)
        self.assertTrue(any(v['name']=='Ledgers' and v['count']>0 for v in r.data['masters']))

    def test_group_monthly_reconciles_to_group_summary(self):
        from decimal import Decimal
        from .models import Account
        p={'kind':'payment','date':'2026-02-01','currency':'UGX','fx':'1',
           'ledgerAccount':'6100','cashAccount':'1100','amount':'100'}
        self.assertEqual(self.send({**p,'commandId':str(uuid4())}).status_code,201)
        group=Account.objects.get(pk='6100').group_id
        self.assertIsNotNone(group)
        params={'start':'2026-01-01','end':'2026-02-28','group':group}
        r=self.client.get('/api/erp/accounting/group-monthly/',params)
        self.assertEqual(r.status_code,200,r.data)
        months=r.data['months']
        self.assertEqual([m['month'] for m in months],['2026-01','2026-02'])
        summary=self.client.get('/api/erp/accounting/reports/',params)
        expected=next(g for g in summary.data['groupSummary'] if g['id']==group)
        self.assertEqual(Decimal(months[-1]['balance']),Decimal(expected['balance']))
        self.assertEqual(Decimal(months[-1]['debit']),Decimal('100'))
        invalid=self.client.get('/api/erp/accounting/group-monthly/',{**params,'group':999999})
        self.assertEqual(invalid.status_code,400)
