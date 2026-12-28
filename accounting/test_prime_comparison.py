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
        payload = {'group':group.pk,'expectedName':group.name,'expectedParent':parent.pk,'name':'Sample operating costs','parent':parent.pk}
        result = self.client.post('/api/erp/accounting/masters/group-update/',payload,format='json')
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(self.client.post('/api/erp/accounting/masters/group-update/',payload,format='json').status_code,400)
        group.refresh_from_db()
        result = self.client.post('/api/erp/accounting/masters/group-update/',{
            **payload,'expectedName':group.name,'parent':group.pk},format='json')
        self.assertEqual(result.status_code,400)
        self.assertEqual(self.client.post('/api/erp/accounting/masters/group-delete/',{
            'group':group.pk,'expectedName':group.name,'expectedParent':parent.pk},format='json').status_code,400)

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
