from decimal import Decimal
from rest_framework.test import APITestCase
from . import tests as baseline
from . import test_voucher_entry as vouchers
from .models import Account, AccountGroup
from .detailed_profit_loss import section_for


class PrimeComparisonTests(APITestCase):
    setUp = baseline.AccountingTests.setUp
    master = baseline.AccountingTests.master
    voucher = vouchers.VoucherEntryTests.voucher

    def test_company_profiles_are_scoped_versioned_and_admin_only(self):
        response=self.client.get('/api/erp/accounting/company-features/')
        self.assertEqual(response.status_code,200,response.data)
        settings=response.data['settings']
        self.assertEqual(settings['country'],'UG')
        settings['tin']='SAMPLE-TIN'
        response=self.client.post('/api/erp/accounting/company-features/',{'expectedVersion':0,'settings':settings},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(response.data['version'],1)
        self.assertEqual(self.client.post('/api/erp/accounting/company-features/',{'expectedVersion':0,'settings':settings},format='json').status_code,409)
        self.client.force_authenticate(self.accounts)
        self.assertEqual(self.client.post('/api/erp/accounting/company-features/',{'expectedVersion':1,'settings':settings},format='json').status_code,403)
        self.client.force_authenticate(self.admin)
        other=self.client.post('/api/erp/accounting/companies/',{'company':'Sample India','currency':'INR','startDate':'2026-01-01'},format='json')
        self.assertEqual(other.status_code,201,other.data)
        self.client.credentials(HTTP_X_ACCOUNTING_COMPANY=str(other.data['id']))
        profile=self.client.get('/api/erp/accounting/company-features/').data
        self.assertEqual(profile['settings']['country'],'IN')
        self.assertEqual(profile['settings']['tin'],'')
        self.assertEqual(profile['version'],0)

    def test_group_edit_cycle_protection_and_inherited_profit_section(self):
        parent = AccountGroup.objects.get(name='Indirect Expenses')
        response = self.client.post('/api/erp/accounting/masters/groups/', {
            'name':'Operating Expenses Sample','alias':'OPEX Sample','kind':'expense','parent':parent.pk}, format='json')
        self.assertEqual(response.status_code,201,response.data)
        group = AccountGroup.objects.get(pk=response.data['id'])
        self.assertEqual(group.alias,'OPEX Sample')
        ledger = Account.objects.create(code='SAMPLE-RENT',name='Sample Rent',kind='expense',group=group)
        self.assertEqual(section_for(ledger),'indirect_expense')
        payload = {'group':group.pk,'expectedName':group.name,'expectedAlias':group.alias,'expectedParent':parent.pk,'name':'Sample operating costs','alias':'Op Costs','parent':parent.pk}
        result = self.client.post('/api/erp/accounting/masters/group-update/',payload,format='json')
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(self.client.post('/api/erp/accounting/masters/group-update/',payload,format='json').status_code,400)
        group.refresh_from_db()
        self.assertEqual(group.alias,'Op Costs')
        result = self.client.post('/api/erp/accounting/masters/group-update/',{
            **payload,'expectedName':group.name,'parent':group.pk},format='json')
        self.assertEqual(result.status_code,400)
        self.assertEqual(self.client.post('/api/erp/accounting/masters/group-delete/',{
            'group':group.pk,'expectedName':group.name,'expectedParent':parent.pk},format='json').status_code,400)

    def test_ledger_alter_updates_alias_and_party_registration_without_reposting(self):
        from .models import Party, JournalLine
        account=Account.objects.create(code='SAMPLE-LEDGER',name='Sample ledger',kind='expense')
        result=self.client.post('/api/erp/accounting/masters/ledger-update/',{
            'ledgerType':'account','ledger':account.pk,'expectedName':account.name,'expectedAlias':'','expectedGroup':None,
            'name':'Sample ledger altered','alias':'Sample alias','group':None},format='json')
        self.assertEqual(result.status_code,200,result.data)
        account.refresh_from_db();self.assertEqual((account.name,account.alias),('Sample ledger altered','Sample alias'))
        party=Party.objects.get(pk=self.customer)
        result=self.client.post('/api/erp/accounting/masters/ledger-update/',{
            'ledgerType':'party','ledger':party.pk,'expectedName':party.name,'expectedAlias':party.alias,
            'expectedGroup':party.group_id,'name':party.name,'alias':'Prime Customer','group':party.group_id,
            'contact':'Sample 555-0100','gstin':'SAMPLE-GST-01','tax_registration':'SAMPLE-TIN-01'},format='json')
        self.assertEqual(result.status_code,200,result.data)
        party.refresh_from_db()
        self.assertEqual((party.alias,party.contact,party.gstin,party.tax_registration),
                         ('Prime Customer','Sample 555-0100','SAMPLE-GST-01','SAMPLE-TIN-01'))
        self.assertEqual(JournalLine.objects.count(),0)

    def test_tally_group_and_ledger_details_persist_and_opening_balances_report(self):
        parent=AccountGroup.objects.get(name='Indirect Expenses')
        result=self.client.post('/api/erp/accounting/masters/groups/',{
            'name':'Sample Tally Group Details','alias':'Tally Group','kind':'expense','parent':parent.pk,
            'behaves_like_subledger':True,'net_debit_credit':True,'used_for_calculation':True,
            'purchase_allocation':'by_value'},format='json')
        self.assertEqual(result.status_code,201,result.data)
        group=AccountGroup.objects.get(pk=result.data['id'])
        self.assertTrue(group.behaves_like_subledger)
        self.assertTrue(group.net_debit_credit)
        self.assertTrue(group.used_for_calculation)
        self.assertEqual(group.purchase_allocation,'by_value')

        assets=AccountGroup.objects.get(name='Current Assets')
        result=self.client.post('/api/erp/accounting/masters/accounts/',{
            'name':'Sample Bank Ledger','code':'SAMPLE-BANK-PRIME','kind':'asset','group':assets.pk,'cash':True,
            'ledger_type':'not_applicable','mailing_name':'Sample Bank Ledger','mailing_address':'1 Sample Road',
            'state':'Central','country':'Uganda','pincode':'00000','provide_bank_details':True,
            'bank_name':'Sample Bank','bank_branch':'Main','bank_account_name':'NavaPack Sample',
            'bank_account_number':'000123','bank_routing_code':'SAMPLE-UG','tax_registration':'SAMPLE-TIN',
            'maintain_bill_by_bill':False,'default_credit_period_days':0,'check_credit_days':False,
            'opening_balance':'1250.00'},format='json')
        self.assertEqual(result.status_code,200,result.data)
        account=Account.objects.get(pk=result.data['id'])
        self.assertEqual((account.mailing_address,account.bank_name,account.tax_registration),
                         ('1 Sample Road','Sample Bank','SAMPLE-TIN'))
        self.assertEqual(account.opening_balance,Decimal('1250.00'))

        liabilities=AccountGroup.objects.get(name='Current Liabilities')
        result=self.client.post('/api/erp/accounting/masters/accounts/',{
            'name':'Sample Credit Opening Ledger','code':'SAMPLE-CREDIT-PRIME','kind':'liability','group':liabilities.pk,
            'opening_balance':'-85.50'},format='json')
        self.assertEqual(result.status_code,200,result.data)
        credit_opening=Account.objects.get(pk=result.data['id'])
        self.assertEqual(credit_opening.opening_balance,Decimal('-85.50'))

        customer_group=AccountGroup.objects.get(name='Sundry Debtors')
        result=self.client.post('/api/erp/accounting/masters/parties/',{
            'name':'Sample Tally Customer','kind':'customer','group':customer_group.pk,
            'mailing_name':'Sample Customer','mailing_address':'2 Sample Road','state':'Central','country':'Uganda',
            'pincode':'00001','provide_bank_details':False,'maintain_bill_by_bill':True,
            'default_credit_period_days':30,'check_credit_days':True,'opening_balance':'300.00',
            'contact':'000-123','gstin':'SAMPLE-GST','tax_registration':'SAMPLE-CUST-TIN'},format='json')
        self.assertEqual(result.status_code,200,result.data)
        party=self.client.get('/api/erp/accounting/setup/').data['parties']
        saved=next(p for p in party if p['id']==result.data['id'])
        self.assertEqual(saved['default_credit_period_days'],30)
        self.assertTrue(saved['check_credit_days'])
        self.assertEqual(saved['mailing_address'],'2 Sample Road')
        self.assertEqual(Decimal(saved['opening_balance']),Decimal('300.00'))

        supplier_group=AccountGroup.objects.get(name='Sundry Creditors')
        result=self.client.post('/api/erp/accounting/masters/parties/',{
            'name':'Sample Tally Supplier','kind':'supplier','group':supplier_group.pk,'opening_balance':'-475.25'},format='json')
        self.assertEqual(result.status_code,200,result.data)
        supplier=self.client.get('/api/erp/accounting/setup/').data['parties']
        supplier_saved=next(p for p in supplier if p['id']==result.data['id'])
        self.assertEqual(Decimal(supplier_saved['opening_balance']),Decimal('-475.25'))

        report=self.client.get('/api/erp/accounting/reports/',{'start':'2026-02-01','end':'2026-02-28'}).data
        bank=next(row for row in report['trialBalance'] if row['code']==account.code)
        receivables=next(row for row in report['trialBalance'] if row['code']=='1300')
        self.assertEqual(bank['opening'],'1250.00')
        self.assertEqual(receivables['opening'],'300.00')
        credit=next(row for row in report['trialBalance'] if row['code']==credit_opening.code)
        payables=next(row for row in report['trialBalance'] if row['code']=='2100')
        self.assertEqual(credit['opening'],'-85.50')
        self.assertEqual(payables['opening'],'-475.25')

        income=Account.objects.get(code='4100')
        result=self.client.post('/api/erp/accounting/masters/ledger-update/',{
            'ledgerType':'account','ledger':income.pk,'expectedName':income.name,'expectedAlias':income.alias,
            'expectedGroup':income.group_id,'name':income.name,'alias':income.alias,'group':income.group_id,
            'opening_balance':'1.00'},format='json')
        self.assertEqual(result.status_code,400,result.data)

    def test_tally_sample_journals_have_the_same_profit_and_balances(self):
        # Same debit/credit entries verified in the isolated Tally sample company.
        groups = {'capital':('equity','Capital Account'), 'purchase':('expense','Purchase Accounts'),
                  'sales':('income','Sales Accounts'), 'rent':('expense','Indirect Expenses'),
                  'utilities':('expense','Indirect Expenses'), 'accrual':('liability','Current Liabilities')}
        for code,(kind,name) in groups.items():
            Account.objects.create(code=code,name='Sample '+code,kind=kind,group=AccountGroup.objects.get(name=name))
        entries = [('1100','capital','10000'),('purchase','1100','5000'),('1100','sales','8000'),
                   ('rent','1100','1000'),('1200','1100','2000'),('utilities','accrual','500'),
                   ('sales','1100','500'),('1100','purchase','200')]
        for debit,credit,amount in entries:
            result = self.voucher('journal',lines=[{'account':debit,'debit':amount,'credit':'0'},
                                                 {'account':credit,'debit':'0','credit':amount}])
            self.assertEqual(result.status_code,201,result.data)
        from .models import JournalLine
        from django.db.models import Sum
        for code,expected in [('1100','9700'),('1200','2000')]:
            totals=JournalLine.objects.filter(account_id=code).aggregate(d=Sum('debit'),c=Sum('credit'))
            self.assertEqual(totals['d']-totals['c'],Decimal(expected))
        from .detailed_profit_loss import detailed_profit_loss
        data=detailed_profit_loss('2026-02-01','2026-02-28')
        self.assertEqual(data['totals']['netProfit'],'1200.00')
        self.assertEqual(data['totals']['grossProfit'],'2700.00')

    def test_receipt_and_payment_match_tally_cash_and_expense_postings(self):
        capital=Account.objects.create(code='sample-capital',name='Sample Capital',kind='equity',group=AccountGroup.objects.get(name='Capital Account'))
        rent=Account.objects.create(code='sample-rent',name='Sample Rent',kind='expense',group=AccountGroup.objects.get(name='Indirect Expenses'))
        receipt=self.voucher('receipt',cashAccount='1100',ledgerAccount=capital.code,amount='250')
        self.assertEqual(receipt.status_code,201,receipt.data)
        payment=self.voucher('payment',cashAccount='1100',ledgerAccount=rent.code,amount='75')
        self.assertEqual(payment.status_code,201,payment.data)
        from .models import JournalLine
        self.assertEqual(JournalLine.objects.get(document_id=receipt.data['document'],account_id='1100').debit,Decimal('250'))
        self.assertEqual(JournalLine.objects.get(document_id=receipt.data['document'],account=capital).credit,Decimal('250'))
        self.assertEqual(JournalLine.objects.get(document_id=payment.data['document'],account_id='1100').credit,Decimal('75'))
        self.assertEqual(JournalLine.objects.get(document_id=payment.data['document'],account=rent).debit,Decimal('75'))
