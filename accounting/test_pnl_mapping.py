from rest_framework.test import APITestCase
from . import tests as baseline
from .detailed_profit_loss import report_group, section_for
from .models import Account, AccountGroup


class ProfitLossMappingTests(APITestCase):
    setUp = baseline.AccountingTests.setUp
    master = baseline.AccountingTests.master
    command = baseline.AccountingTests.command
    invoice = baseline.AccountingTests.invoice

    def test_explicit_income_classification_survives_invoice_use(self):
        group = AccountGroup.objects.get(name='Indirect Incomes')
        ledger = Account.objects.create(code='SAMPLE-OTHER', name='Other income', kind='income',
                                        group=group, pnl_section='other_income')
        self.assertEqual(section_for(ledger, {ledger.pk}), 'other_income')
        self.assertEqual(report_group(ledger, 'other_income'), 'Indirect Incomes')

    def test_purchase_and_sales_groups_reconcile_to_posted_profit(self):
        purchases = Account.objects.create(code='SAMPLE-PUR', name='Purchases', kind='expense',
            group=AccountGroup.objects.get(name='Purchase Accounts'))
        sales = Account.objects.create(code='SAMPLE-SALES', name='Sales ledger', kind='income',
            group=AccountGroup.objects.get(name='Sales Accounts'))
        result = self.command('journal', lines=[
            {'account': purchases.pk, 'debit': '4900', 'credit': '0'},
            {'account': sales.pk, 'debit': '0', 'credit': '7500'},
            {'account': '1100', 'debit': '2600', 'credit': '0'},
        ])
        self.assertEqual(result.status_code, 201, result.data)
        report = self.client.get('/api/erp/accounting/detailed-profit-loss/',
                                 {'start':'2026-02-01','end':'2026-02-28'}).data
        sections = {s['key']:s for s in report['sections']}
        self.assertEqual(sections['direct_expense']['accounts'][0]['reportGroup'], 'Purchase Accounts')
        self.assertEqual(sections['sales']['accounts'][0]['reportGroup'], 'Sales Accounts')
        self.assertEqual(report['totals']['grossProfit'], '2600.00')
        self.assertIn('particulars', sections['sales']['accounts'][0]['entries'][0])
