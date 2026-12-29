from decimal import Decimal
from uuid import uuid4

from rest_framework.test import APITestCase

from . import tests as baseline
from .models import Document


class ScenarioTests(APITestCase):
    setUp = baseline.AccountingTests.setUp
    master = baseline.AccountingTests.master
    command = baseline.AccountingTests.command
    invoice = baseline.AccountingTests.invoice
    url = '/api/erp/accounting/scenarios/'

    def test_reversing_journal_is_scoped_to_preview_and_expiry(self):
        journal = {'action':'save-journal', 'commandId':str(uuid4()), 'number':'RJ-1',
                   'date':'2026-02-01', 'until':'2026-02-28', 'narration':'Forecast',
                   'lines':[{'account':'6100','debit':'100','credit':'0'},
                            {'account':'1100','debit':'0','credit':'100'}]}
        r = self.client.post(self.url,journal,format='json')
        self.assertEqual(r.status_code,201,r.data)
        jid = r.data['id']
        self.assertEqual(self.client.post(self.url,journal,format='json').data['id'],jid)
        r = self.client.post(self.url,{'action':'save-scenario','name':'Forecast',
            'includeActuals':True,'includeReversing':True},format='json')
        self.assertEqual(r.status_code,200,r.data)
        sid = r.data['id']
        params = {'scenario':sid,'start':'2026-02-01','end':'2026-02-28'}
        r = self.client.get(self.url,params)
        self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(r.data['applied'],[jid])
        rows = {v['code']:v for v in r.data['preview']}
        self.assertEqual(Decimal(rows['6100']['adjustment']),100)
        self.assertEqual(Decimal(rows['1100']['adjustment']),-100)
        self.assertFalse(Document.objects.exists())
        r = self.client.get(self.url,{**params,'end':'2026-03-01'})
        self.assertEqual(r.data['applied'],[])
        r = self.client.post(self.url,{'action':'cancel-journal','id':jid},format='json')
        self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(self.client.get(self.url,params).data['applied'],[])

    def test_rejects_unbalanced_or_control_lines(self):
        p = {'action':'save-journal','commandId':str(uuid4()),'number':'RJ-2',
             'date':'2026-02-01','until':'2026-02-28',
             'lines':[{'account':'6100','debit':'100'},{'account':'1100','credit':'99'}]}
        self.assertEqual(self.client.post(self.url,p,format='json').status_code,400)
        p['lines'][1] = {'account':'1300','credit':'100'}
        self.assertEqual(self.client.post(self.url,p,format='json').status_code,400)
