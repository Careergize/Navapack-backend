from accounts.identity import get_user_model
from accounts.models import Role
from uuid import uuid4
from rest_framework.test import APITestCase
from .models import Account, AccountGroup, Book, VoucherType
from .scope import _company


class CompanyCreationTests(APITestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user(
            'company-admin',role='admin',assigned_role=Role.objects.get(code='admin'))
        Book.all_objects.get_or_create(pk=1,defaults={'company':'Original Company','currency':'UGX',
            'start_date':'2026-01-01','created_by':self.user})
        self.client.force_authenticate(self.user)

    def test_creation_saves_details_and_separate_masters(self):
        payload={'company':'Sample Company','currency':'INR','financialYearStart':'2026-04-01',
                 'startDate':'2026-04-15','details':{'mailingName':'Sample Mailing',
                 'address':'Line one\nLine two','country':'India','currencySymbol':'₹',
                 'currencyName':'Indian Rupees'}}
        response=self.client.post('/api/erp/accounting/companies/',payload,format='json')
        self.assertEqual(response.status_code,201,response.data)
        book=Book.all_objects.get(pk=response.data['id'])
        self.assertEqual(book.fiscal_month,4)
        self.assertEqual(str(book.financial_year_start),'2026-04-01')
        self.assertEqual(book.company_details['address'],'Line one\nLine two')
        token=_company.set(book.pk)
        try:
            self.assertTrue(Account.objects.exists())
            self.assertTrue(AccountGroup.objects.exists())
            self.assertTrue(VoucherType.objects.exists())
            self.assertTrue(all(str(code).startswith(f'{book.pk}:') for code in Account.objects.values_list('code',flat=True)))
        finally:
            _company.reset(token)
        listed=self.client.get('/api/erp/accounting/companies/')
        self.assertEqual(next(c for c in listed.data if c['id']==book.pk)['company_details']['country'],'India')
        duplicate=self.client.post('/api/erp/accounting/companies/',payload,format='json')
        self.assertEqual(duplicate.status_code,400)

    def test_invalid_dates_do_not_create_company(self):
        before=Book.all_objects.count()
        response=self.client.post('/api/erp/accounting/companies/',{
            'company':'Invalid Company','currency':'UGX','startDate':'2026-01-01',
            'financialYearStart':'2026-04-01'},format='json')
        self.assertEqual(response.status_code,400,response.data)
        self.assertEqual(Book.all_objects.count(),before)

    def test_new_company_postings_are_isolated_and_reported(self):
        created=self.client.post('/api/erp/accounting/companies/',{
            'company':'Isolated Books','currency':'UGX','startDate':'2026-01-01',
            'financialYearStart':'2026-01-01'},format='json')
        self.assertEqual(created.status_code,201,created.data)
        scope={'HTTP_X_ACCOUNTING_COMPANY':str(created.data['id'])}
        party=self.client.post('/api/erp/accounting/masters/parties/',
            {'kind':'customer','name':'Sample Customer'},format='json',**scope)
        self.assertEqual(party.status_code,200,party.data)
        sale=self.client.post('/api/erp/accounting/commands/',{
            'commandId':str(uuid4()),'kind':'invoice','number':'SAMPLE-001',
            'date':'2026-02-01','currency':'UGX','party':party.data['id'],
            'items':[{'description':'Sample service','quantity':'2','unit':'Nos',
                      'price':'100','tax':'0','account':'6100'}]},format='json',**scope)
        self.assertEqual(sale.status_code,201,sale.data)
        params={'start':'2026-01-01','end':'2026-12-31'}
        report=self.client.get('/api/erp/accounting/reports/',params,**scope)
        self.assertEqual(report.status_code,200,report.data)
        self.assertEqual(report.data['profitLoss']['income'],'200.00')
        self.assertEqual(report.data['trialDifference'],'0.00')
        original=self.client.get('/api/erp/accounting/reports/',params)
        self.assertEqual(original.status_code,200,original.data)
        self.assertFalse(any(d['number']=='SAMPLE-001' for d in original.data['documents']))
