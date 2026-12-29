from decimal import Decimal
from uuid import uuid4

from rest_framework.test import APITestCase

from . import tests as baseline
from .models import Account


class FinancialAnalysisTests(APITestCase):
    setUp = baseline.AccountingTests.setUp
    master = baseline.AccountingTests.master
    command = baseline.AccountingTests.command
    invoice = baseline.AccountingTests.invoice

    def test_current_classification_inherits_groups_and_respects_override(self):
        from .financial_classification import is_current_ledger
        from .models import AccountGroup
        group=AccountGroup.objects.get(name='Current Assets')
        child=AccountGroup.objects.create(name='Short-term deposits',kind='asset',parent=group)
        ledger=Account.objects.create(code='TEST-CURRENT',name='Deposit',kind='asset',group=child)
        self.assertTrue(is_current_ledger(ledger))
        r=self.client.post('/api/erp/accounting/mis/',{'account':ledger.pk,'isCurrent':False},format='json')
        self.assertEqual(r.status_code,200,r.data)
        ledger.refresh_from_db()
        self.assertFalse(is_current_ledger(ledger))
        r=self.client.post('/api/erp/accounting/mis/',{'account':ledger.pk,'isCurrent':True},format='json')
        self.assertEqual(r.status_code,200,r.data)
        ledger.refresh_from_db()
        self.assertTrue(is_current_ledger(ledger))

    def test_funds_flow_and_ratios_reconcile_with_posted_vouchers(self):
        Account.objects.filter(pk__in=['1100','1200','2100']).update(is_current=True)
        ids=[]
        for payload in [
            {'kind':'payment','ledgerAccount':'6100','cashAccount':'1100','amount':'100'},
            {'kind':'receipt','ledgerAccount':'4100','cashAccount':'1100','amount':'150'},
            {'kind':'transfer','fromAccount':'1100','toAccount':'1200','amount':'20'},
        ]:
            r=self.client.post('/api/erp/accounting/voucher-entry/',{
                **payload,'commandId':str(uuid4()),'date':'2026-02-01','currency':'UGX','fx':'1'},format='json')
            self.assertEqual(r.status_code,201,r.data); ids.append(r.data['document'])
        params={'start':'2026-02-01','end':'2026-02-28'}
        for interval in ['daily','weekly','fortnightly','monthly','quarterly','half-yearly','yearly']:
            r=self.client.get('/api/erp/accounting/funds-flow/',{**params,'interval':interval})
            self.assertEqual(r.status_code,200,r.data)
            self.assertEqual(Decimal(r.data['closing'])-Decimal(r.data['opening']),50)
            self.assertEqual(sum(Decimal(m['fundsFlow']) for m in r.data['months']),50)
            self.assertEqual(sum(Decimal(m['difference']) for m in r.data['months']),0)
        r=self.client.get('/api/erp/accounting/ratio-analysis/',params)
        self.assertEqual(r.status_code,200,r.data)
        groups={v['name']:v for v in r.data['groups']}; ratios={v['name']:v for v in r.data['ratios']}
        self.assertEqual(Decimal(groups['Working Capital']['value']),50)
        self.assertEqual(Decimal(ratios['Nett Profit %']['value']),Decimal('33.33'))
        self.assertIsNone(ratios['Current Ratio']['value'])
        self.assertTrue(set(ids[:2]).issubset(groups['Working Capital']['voucherIds']))
        self.assertEqual(self.client.get('/api/erp/accounting/funds-flow/',{**params,'interval':'invalid'}).status_code,400)
