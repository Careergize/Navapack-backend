from decimal import Decimal
from django.test import SimpleTestCase
from .finished_cop import calculate_cop, usd_rate, reference_settings
from . import test_shared_entries
from rest_framework.test import APITestCase


class COPCalculationTests(SimpleTestCase):
    def test_spreadsheet_row_four_and_unrounded_total(self):
        settings = {'averageWeight': 7.2, 'unitPrice': 76000, 'vatApplicable': True, 'ledApplicable': True, 'marginPercent': 10}
        result = calculate_cop(9, 'ctn', settings, {'rate': 3700})
        self.assertEqual(result['totalKG'], '64.80')
        self.assertEqual(result['pricePerKG'], '10555.56')
        self.assertEqual(result['withoutVAT'], '64406.78')
        self.assertEqual(result['led'], '1864.80')
        self.assertEqual(result['cop'], '56101.30')
        self.assertEqual(result['totalCOP'], '504911.72')

    def test_percentage_led_and_optional_vat_led(self):
        settings = {'averageWeight': 7.2, 'unitPrice': 176000, 'vatApplicable': True, 'ledApplicable': True, 'marginPercent': 10}
        result = calculate_cop(9, 'ctn', settings, {'rate': 3700})
        self.assertEqual(result['led'], '3728.81')
        result = calculate_cop(9, 'ctn', {**settings, 'vatApplicable': False, 'ledApplicable': False, 'marginPercent': 5}, None)
        self.assertEqual(result['withoutVAT'], '176000.00')
        self.assertEqual(result['led'], '0.00')
        self.assertEqual(result['cop'], '167200.00')

    def test_kg_uses_unit_weight_and_scales_once(self):
        settings = {'unitPrice': 13500, 'vatApplicable': True, 'ledApplicable': True, 'marginPercent': 10}
        result = calculate_cop(Decimal('67.6'), 'kg', settings, {'rate': 3700})
        self.assertEqual(result['totalKG'], '67.60')
        self.assertEqual(result['led'], '286.02')
        self.assertEqual(result['totalCOP'], '676716.10')

    def test_unknown_inputs_stay_unknown_and_zero_stock_is_valid(self):
        result = calculate_cop(None, 'ctn', {}, None)
        self.assertIsNone(result['totalCOP'])
        self.assertIn('Opening stock', result['missing'])
        settings = {'averageWeight': 7.2, 'unitPrice': 76000, 'vatApplicable': True, 'ledApplicable': True, 'marginPercent': 10}
        self.assertIsNone(calculate_cop(9, 'ctn', settings, None)['cop'])
        self.assertEqual(calculate_cop(0, 'ctn', settings, {'rate': 3700})['totalCOP'], '0.00')
        missing_weight = calculate_cop(9, 'ctn', {**settings, 'averageWeight': 0}, {'rate': 3700})
        self.assertIsNone(missing_weight['totalKG'])
        self.assertIn('Average weight', missing_weight['missing'])

    def test_rate_selection_and_reference_does_not_import_stock_or_fx(self):
        rates = [{'currency':'USD','date':'2026-12-01','rate':3700}, {'currency':'USD','date':'2026-12-21','rate':3800}, {'currency':'USD','date':'2026-12-01','rate':3750}]
        self.assertEqual(usd_rate(rates, '2026-12-20')['rate'], 3750)
        self.assertIsNone(usd_rate(rates, '2026-11-01'))
        self.assertEqual(len(reference_settings()), 153)
        self.assertTrue(all(set(row) == {'averageWeight','unitPrice','vatApplicable','ledApplicable','marginPercent','sourceRow'} for row in reference_settings().values()))


class COPAPITests(APITestCase):
    setUp = test_shared_entries.SharedEntryTests.setUp
    save = test_shared_entries.SharedEntryTests.save
    def test_cop_settings_permission_validation_and_report(self):
        from .models import FinishedStockItem, SharedEntry
        stock = FinishedStockItem.objects.filter(unit='ctn').first()
        settings = {stock.pk: {'averageWeight': 7.2, 'unitPrice': 76000, 'vatApplicable': True, 'ledApplicable': True, 'marginPercent': 10}}
        self.client.force_authenticate(self.accounts)
        result = self.save(key='finished-cop-settings',content=settings)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(self.save(key='exchange-rates',content=[{'id':'fx','currency':'USD','targetCurrency':'UGX','date':'2026-01-01','rate':3700}]).status_code,200)
        response = self.client.get('/api/erp/finished-stock/cop/?date=2026-12-21')
        self.assertEqual(response.status_code,200,response.data)
        row = next(r for r in response.data['rows'] if r['productId']==stock.pk)
        self.assertEqual(row['settings'],settings[stock.pk])
        self.assertEqual(row['quantity'],str(stock.opening_stock.quantize(Decimal('.01'))))
        self.assertEqual(row['cop'],'56101.30')
        self.assertEqual(self.client.get('/api/erp/finished-stock/cop/?date=bad').status_code,400)
        bad={stock.pk:{**settings[stock.pk],'marginPercent':101}}
        self.assertEqual(self.save(key='finished-cop-settings',content=bad,version=1).status_code,400)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.save(key='finished-cop-settings',content=settings,version=1).status_code,403)
        self.assertEqual(SharedEntry.objects.get(pk='finished-cop-settings').version,1)
