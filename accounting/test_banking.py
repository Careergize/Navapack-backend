from decimal import Decimal
from rest_framework.test import APITestCase
from . import tests as baseline
from .models import Account, Document, JournalLine, VoucherDraft
from .bank_models import BankProfile, BankTransaction, BankStatement, BankReconcileLink, BankCheque, BankDeposit


class BankingTests(APITestCase):
    setUp=baseline.AccountingTests.setUp
    command=baseline.AccountingTests.command
    master=baseline.AccountingTests.master

    def bank(self,action,**values):
        payload={'action':action,'bank':getattr(self,'bank_id',None),**values}
        return self.client.post('/api/erp/accounting/banking/',payload,format='json')

    def configure(self):
        r=self.bank('profile',ledger='1200',kind='bank',bankName='Example Bank',country='User configured',accountNumber='123456789',provider='file')
        self.assertEqual(r.status_code,201,r.data);self.bank_id=r.data['id']
        return self.bank_id

    def statement(self,content,opening='0',closing='0',**extra):
        return {'name':'Synthetic statement','csv':content,'mapping':{'date':'Date','amount':'Amount','reference':'Reference','description':'Description'},'opening':opening,'closing':closing,**extra}

    def test_bank_reports_include_existing_ledgers_opening_and_period(self):
        bank=BankProfile.objects.get(ledger_id='1200')
        self.assertEqual(bank.kind,'bank')
        self.assertEqual(BankProfile.objects.get(ledger_id='1100').kind,'cash')
        Account.objects.filter(pk='1200').update(opening_balance=Decimal('1000'))
        self.bank_id=bank.pk
        payment=self.command('payment',number='PAY-REPORT',party=self.supplier,cashAccount='1200',amount='100')
        self.assertEqual(payment.status_code,201,payment.data)
        self.bank('import',**self.statement('Date,Amount,Reference,Description\n2026-02-03,-100,PAY-REPORT,Payment\n','1000','900'))
        response=self.client.get('/api/erp/accounting/banking/',{'bank':bank.pk,'start':'2026-02-01','asOf':'2026-02-28'})
        self.assertEqual(response.status_code,200,response.data)
        data=response.data
        self.assertEqual(Decimal(data['reconciliation']['bookBalance']),Decimal('900'))
        self.assertEqual(data['activity'][0]['bookCount'],1)
        self.assertEqual(data['activity'][0]['bankCount'],1)
        self.assertEqual(len(data['statementReport']),1)
        self.assertFalse(data['statementRows'][0]['reconciled'])
        self.assertEqual(data['bookRows'][0]['number'],'PAY-REPORT')
        self.assertEqual(self.bank('auto-match',asOf='2026-02-28').data['matched'],1)
        data=self.client.get('/api/erp/accounting/banking/',{'bank':bank.pk,'start':'2026-02-01','asOf':'2026-02-28'}).data
        self.assertTrue(data['statementRows'][0]['reconciled'])
        self.assertTrue(data['bookRows'][0]['reconciled'])
        earlier=self.client.get('/api/erp/accounting/banking/',{'bank':bank.pk,'start':'2026-01-01','asOf':'2026-01-31'}).data
        self.assertEqual(Decimal(earlier['reconciliation']['bookBalance']),Decimal('1000'))
        self.assertEqual(earlier['statementRows'],[])

    def test_new_bank_ledger_is_available_without_configuration(self):
        response=self.client.post('/api/erp/accounting/masters/accounts/',
            {'code':'BANK-NEW','name':'New Bank','kind':'asset','cash':True,'opening_balance':'250'},format='json')
        self.assertEqual(response.status_code,200,response.data)
        profile=BankProfile.objects.get(ledger_id='BANK-NEW')
        self.assertEqual(profile.kind,'bank')
        data=self.client.get('/api/erp/accounting/banking/',{'bank':profile.pk,'asOf':'2026-02-01'}).data
        self.assertEqual(Decimal(data['reconciliation']['bookBalance']),Decimal('250'))

    def test_manual_reconciliation_and_payment_advice(self):
        self.configure()
        payment=self.command('payment',number='PAY-ADVICE',party=self.supplier,cashAccount='1200',amount='40')
        self.assertEqual(payment.status_code,201,payment.data)
        line=JournalLine.objects.get(document_id=payment.data['id'],account_id='1200')
        result=self.bank('manual-reconcile',journals=[line.pk],bankDate='2026-02-05')
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(self.bank('manual-reconcile',journals=[line.pk],bankDate='2026-02-05').status_code,400)
        self.assertEqual(self.bank('advice-mark',journal=line.pk,mode='printed').status_code,200)
        self.assertEqual(self.bank('advice-mark',journal=line.pk,mode='emailed',email='invalid').status_code,400)
        self.assertEqual(self.bank('advice-mark',journal=line.pk,mode='emailed',email='test@example.com').status_code,200)
        report=self.client.get('/api/erp/accounting/banking/',{'bank':self.bank_id,'start':'2026-02-01','asOf':'2026-02-28'}).data
        self.assertEqual(report['manualRows'][0]['bankDate'],'2026-02-05')
        self.assertTrue(report['adviceReport'][0]['reconciled'])
        self.assertTrue(report['adviceReport'][0]['printed'])
        self.assertTrue(report['adviceReport'][0]['emailed'])
        self.assertEqual(self.bank('unreconcile',id=result.data['id'],reason='Correction').status_code,200)
        report=self.client.get('/api/erp/accounting/banking/',{'bank':self.bank_id,'asOf':'2026-02-28'}).data
        self.assertFalse(report['adviceReport'][0]['reconciled'])

    def test_postdated_summary_uses_bank_drafts_without_posting(self):
        from uuid import uuid4
        self.configure()
        draft=VoucherDraft.objects.create(command=uuid4(),kind='payment',date='2026-03-10',status='post-dated',
            payload={'number':'PDC-1','f':{'cashAccount':'1200','amount':'75'}},actor=self.admin)
        VoucherDraft.objects.create(command=uuid4(),kind='payment',date='2026-03-11',status='post-dated',
            payload={'f':{'cashAccount':'1100','amount':'20'}},actor=self.admin)
        response=self.client.get('/api/erp/accounting/banking/',{'bank':self.bank_id,'start':'2026-03-01','asOf':'2026-03-31'})
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual([r.get('draft') for r in response.data['postDated']],[draft.pk])
        self.assertFalse(Document.objects.exists())

    def test_import_matching_balances_duplicate_import_and_audit(self):
        self.configure()
        r=self.command('opening',date='2026-01-01',lines=[{'account':'1200','debit':'1000','credit':'0'},{'account':'3100','debit':'0','credit':'1000'}]);self.assertEqual(r.status_code,201,r.data)
        r=self.command('payment',number='PAY100',party=self.supplier,cashAccount='1200',amount='100');self.assertEqual(r.status_code,201,r.data)
        r=self.command('receipt',number='RCPT50',party=self.customer,cashAccount='1200',amount='50',date='2026-02-02');self.assertEqual(r.status_code,201,r.data)
        payload=self.statement('Date,Amount,Reference,Description\n2026-02-03,-100,PAY100,Vendor\n2026-02-04,50,RCPT50,Customer\n','1000','950')
        r=self.bank('import',**payload);self.assertEqual(r.status_code,201,r.data);self.assertEqual(r.data['imported'],2)
        r=self.bank('import',**payload);self.assertEqual(r.data['imported'],0);self.assertTrue(r.data['alreadyImported'])
        before=Document.objects.count()
        r=self.bank('auto-match',asOf='2026-02-28');self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data['matched'],2)
        self.assertEqual(Document.objects.count(),before)
        d=self.client.get('/api/erp/accounting/banking/',{'bank':self.bank_id,'asOf':'2026-02-28'}).data
        self.assertEqual(Decimal(d['reconciliation']['bookBalance']),Decimal('950'));self.assertEqual(Decimal(d['reconciliation']['bankBalance']),Decimal('950'))
        self.assertEqual(Decimal(d['reconciliation']['difference']),0)
        self.assertEqual(d['transactions'],[])
        group=d['matches'][0]['id']
        r=self.bank('unreconcile',id=group,reason='Review match');self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(BankReconcileLink.objects.filter(reconciliation_id=group,active=True).count(),0)

    def test_invalid_balance_and_overlap_imports_roll_back(self):
        self.configure()
        payload=self.statement('Date,Amount,Reference,Description\n2026-02-01,-5,FEE,Bank fee\n','100','90')
        r=self.bank('import',**payload);self.assertEqual(r.status_code,400,r.data);self.assertEqual(BankStatement.objects.count(),0)
        payload['closing']='95';self.assertEqual(self.bank('import',**payload).status_code,201)
        payload['csv']=payload['csv'].replace('Bank fee','Changed fee')
        self.assertEqual(self.bank('import',**payload).status_code,400)
        self.assertEqual(BankTransaction.objects.count(),1)

    def test_statement_voucher_creation_posts_once_and_reconciles(self):
        self.configure()
        r=self.bank('import',**self.statement('Date,Amount,Reference,Description\n2026-02-01,-25,FEE25,Bank charge\n','100','75'));self.assertEqual(r.status_code,201,r.data)
        row=BankTransaction.objects.get()
        r=self.bank('create-voucher',transaction=row.pk,target='account:6100',number='BANK-FEE');self.assertEqual(r.status_code,201,r.data)
        doc=Document.objects.get(pk=r.data['id']);self.assertEqual(doc.kind,'payment')
        self.assertEqual(doc.journal.get(account_id='1200').credit,Decimal('25'))
        self.assertEqual(doc.journal.get(account_id='6100').debit,Decimal('25'))
        self.assertEqual(self.bank('create-voucher',transaction=row.pk,target='account:6100',number='BANK-FEE').status_code,400)
        self.assertEqual(Document.objects.count(),1)
        self.assertEqual(self.command('reverse',document=doc.pk,notes='Cannot reverse matched').status_code,400)

    def test_ambiguous_reference_matches_are_not_automatically_reconciled(self):
        self.configure()
        self.command('payment',number='PAY-10',ledgerAccount='6100',cashAccount='1200',amount='5')
        self.command('payment',number='PAY-11',ledgerAccount='6100',cashAccount='1200',amount='5')
        r=self.bank('import',**self.statement('Date,Amount,Reference,Description\n2026-02-02,-5,PAY-1,Ambiguous\n','100','95'));self.assertEqual(r.status_code,201,r.data)
        r=self.bank('auto-match',asOf='2026-02-28');self.assertEqual(r.data['matched'],0)

    def test_manual_split_matching_checks_total_and_account_identity(self):
        self.configure()
        a=self.command('payment',ledgerAccount='6100',cashAccount='1200',amount='30');b=self.command('payment',ledgerAccount='6100',cashAccount='1200',amount='20')
        self.bank('import',**self.statement('Date,Amount,Reference,Description\n2026-02-02,-50,BATCH,Combined transfer\n','100','50'))
        row=BankTransaction.objects.get();ids=list(JournalLine.objects.filter(document_id__in=[a.data['id'],b.data['id']],account_id='1200').values_list('id',flat=True))
        self.assertEqual(self.bank('reconcile',transactions=[row.pk],journals=ids[:1]).status_code,400)
        self.assertEqual(self.bank('reconcile',transactions=[row.pk],journals=ids).status_code,201)

    def test_cheque_printing_cancellation_and_deposit_advice(self):
        self.configure()
        payment=self.command('payment',number='CHEQUE-PAY',party=self.supplier,cashAccount='1200',amount='125')
        line=JournalLine.objects.get(document_id=payment.data['id'],account_id='1200')
        book=self.bank('cheque-book',first=100,last=102,prefix='CH')
        self.assertEqual(book.status_code,201,book.data)
        issued=self.bank('cheque',journal=line.pk,book=book.data['id'],direction='outgoing',date='2026-02-01',payee='Supplier Example')
        self.assertEqual(issued.status_code,201,issued.data)
        pdf=self.client.post('/api/erp/accounting/banking/documents/',{'cheque':issued.data['id']},format='json')
        self.assertEqual(pdf.status_code,200);self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertEqual(BankCheque.objects.get().print_count,1)
        self.assertEqual(self.command('reverse',document=payment.data['id'],notes='Must cancel cheque').status_code,400)
        result=self.bank('cheque-cancel',id=issued.data['id'],confirmation='Cancelled before delivery',reversalNumber='CH-VOID',date='2026-02-02')
        self.assertEqual(result.status_code,200,result.data);self.assertTrue(Document.objects.filter(reversal_of_id=payment.data['id']).exists())
        receipt=self.command('receipt',party=self.customer,cashAccount='1200',amount='50')
        journal=JournalLine.objects.get(document_id=receipt.data['id'],account_id='1200')
        slip=self.bank('deposit',number='DEP-1',date='2026-02-02',journals=[journal.pk],notes='Customer deposit')
        self.assertEqual(slip.status_code,201,slip.data)
        self.assertEqual(self.bank('deposit',number='DEP-2',date='2026-02-02',journals=[journal.pk]).status_code,400)
        pdf=self.client.get('/api/erp/accounting/banking/documents/',{'bank':self.bank_id,'kind':'deposit','id':slip.data['id']});self.assertEqual(pdf.status_code,200)
        self.assertTrue(pdf.content.startswith(b'%PDF'))

    def test_payment_file_is_not_a_live_bank_transfer(self):
        self.configure()
        result=self.command('payment',party=self.supplier,cashAccount='1200',amount='25')
        line=JournalLine.objects.get(document_id=result.data['id'],account_id='1200')
        p=self.bank('payment-instruction',journal=line.pk,payee='Example Supplier',beneficiaryAccount='987654321',reference='PAY-25')
        self.assertEqual(p.status_code,201,p.data)
        exported=self.bank('payment-export',id=p.data['id']);self.assertEqual(exported.status_code,200)
        self.assertIn(b'987654321',exported.content)
        data=self.client.get('/api/erp/accounting/banking/',{'bank':self.bank_id,'asOf':'2026-02-28'}).data
        self.assertFalse(data['livePaymentProcessing']);self.assertEqual(data['payments'][0]['status'],'exported')
        self.assertNotIn('123456789',str(data));self.assertNotIn('987654321',str(data))
        advice=self.client.get('/api/erp/accounting/banking/documents/',{'bank':self.bank_id,'kind':'advice','id':result.data['id']});self.assertEqual(advice.status_code,200)

    def test_banking_permissions_and_company_scope(self):
        self.configure();self.client.force_authenticate(self.accounts)
        self.assertEqual(self.bank('profile',ledger='1100',kind='cash').status_code,403)
        self.client.force_authenticate(self.admin)
        company=self.client.post('/api/erp/accounting/companies/',{'company':'Other bank company','currency':'UGX','startDate':'2026-01-01'},format='json')
        self.client.credentials(HTTP_X_ACCOUNTING_COMPANY=str(company.data['id']))
        self.assertEqual(self.client.get('/api/erp/accounting/banking/',{'bank':self.bank_id}).status_code,400)
