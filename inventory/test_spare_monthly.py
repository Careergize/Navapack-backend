from datetime import date
from decimal import Decimal
from io import BytesIO
from uuid import uuid4
from django.test import TestCase
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient
from accounts.models import User
from .catalog_models import SpareItem, SpareUnitPrice, SpareStockMovement
from .spare_openings import submit_opening, review_opening
from .catalogue_service import post_movement


class SpareMonthlyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='monthly-spares')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='inventory'))
        self.reviewer = User.objects.create_user(username='monthly-reviewer')
        self.reviewer.user_permissions.set(Permission.objects.filter(content_type__app_label='inventory', codename__in=['view_spareitem', 'review_spareopening']))
        self.client = APIClient(); self.client.force_authenticate(self.user)
        self.item = SpareItem.objects.create(code='MONTH-SP-01', name='Bearing', category='LOCAL', unit='Each', created_by=self.user)
        opening, _ = submit_opening(self.item.pk, {'submission_id': str(uuid4()), 'quantity': '100', 'unit': 'Each', 'date': '2026-11-01', 'remarks': 'November physical count'}, self.user)
        review_opening(opening.pk, {'command_id': str(uuid4()), 'outcome': 'APPROVED', 'expected_digest': opening.payload_digest, 'remarks': 'Checked'}, self.reviewer)
        self.movement('2026-11-10', 'IN', '20', '5')
        self.movement('2026-11-20', 'OUT', '30')
        self.movement('2026-12-01', 'IN', '10', '7')

    def movement(self, day, direction, qty, cost=None):
        return post_movement(self.item.pk, {'request_id': str(uuid4()), 'movement_type': direction, 'quantity': qty, 'unit': 'Each', 'date': day, 'unit_cost': cost}, self.user)

    def report(self, month, **extra):
        response = self.client.get('/api/erp/spares/monthly-ledger/', {'month': month, **extra})
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        return response

    def test_november_closing_is_december_opening_and_prices_are_historical(self):
        november = self.report('2026-11').data['rows'][0]
        december = self.report('2026-12').data['rows'][0]
        self.assertEqual(Decimal(november['opening_quantity']), 100)
        self.assertEqual(Decimal(november['stock_in']), 20)
        self.assertEqual(Decimal(november['stock_out']), 30)
        self.assertEqual(Decimal(november['closing_quantity']), 90)
        self.assertEqual(november['total_amount'], '450.00')
        self.assertEqual(december['opening_quantity'], november['closing_quantity'])
        self.assertEqual(Decimal(december['closing_quantity']), 100)
        self.assertEqual(december['total_amount'], '700.00')
        self.movement('2026-11-25', 'IN', '2', '6')
        self.assertEqual(Decimal(self.report('2026-12').data['rows'][0]['opening_quantity']), 92)
        self.assertEqual(self.report('2026-11').data['rows'][0]['total_amount'], '552.00')

    def test_effective_price_zero_retry_and_missing_opening(self):
        body = {'request_id': str(uuid4()), 'date': '2026-11-30', 'price': '0'}
        url = f'/api/erp/spares/{self.item.pk}/unit-prices/'
        self.assertEqual(self.client.post(url, body, format='json').status_code, 201)
        self.assertEqual(self.client.post(url, body, format='json').status_code, 200)
        self.assertEqual(SpareUnitPrice.objects.count(), 1)
        self.assertEqual(self.report('2026-11').data['rows'][0]['total_amount'], '0.00')
        self.assertEqual(self.client.post(url, {**body, 'price': '9'}, format='json').status_code, 400)
        before = self.report('2026-10').data['rows'][0]
        self.assertIsNone(before['closing_quantity'])
        self.assertIsNone(before['total_amount'])

    def test_excel_contains_typed_dates_numbers_and_literal_names(self):
        from openpyxl import load_workbook
        self.item.name = '=1+1'; self.item.save()
        response = self.report('2026-11', download='xlsx')
        self.assertIn('spares-2026-11.xlsx', response['Content-Disposition'])
        workbook = load_workbook(BytesIO(response.content), data_only=False)
        self.assertEqual(workbook.sheetnames, ['Monthly spares', 'Dated transactions'])
        sheet = workbook['Monthly spares']
        self.assertEqual(sheet['B6'].value, '=1+1')
        self.assertEqual(sheet['B6'].data_type, 's')
        self.assertEqual(sheet['I6'].value, 90)
        self.assertEqual(sheet['L6'].value, 450)
        self.assertEqual(sheet['L6'].number_format, '#,##0.00')
        self.assertEqual(sheet['J6'].number_format, '#,##0.00')
        self.assertEqual(sheet['B4'].number_format, '#,##0.00')
        self.assertEqual(sheet['E6'].value.date(), date(2026, 11, 1))
        self.assertEqual(len(list(workbook['Dated transactions'].iter_rows(min_row=4))), 3)

    def test_bad_month_and_permissions(self):
        self.assertEqual(self.client.get('/api/erp/spares/monthly-ledger/', {'month': 'bad'}).status_code, 400)
        reader = User.objects.create_user(username='spare-reader')
        reader.user_permissions.set(Permission.objects.filter(content_type__app_label='inventory', codename='view_spareitem'))
        self.client.force_authenticate(reader)
        self.assertEqual(self.client.get('/api/erp/spares/monthly-ledger/', {'month': '2026-11'}).status_code, 403)

    def test_quantity_date_is_saved_with_creation(self):
        body = {'creation_request_id': str(uuid4()), 'code': 'MONTH-SP-02', 'name': 'Backdated spare', 'category': 'LOCAL', 'unit': 'Each', 'quantity': '5', 'quantity_date': '2026-11-15', 'unit_cost': '2', 'supplier': 'Bearing supplier', 'storage_location': 'Shelf A'}
        response = self.client.post('/api/erp/spares/', body, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        item = SpareItem.objects.get(pk=response.data['id'])
        self.assertEqual(item.movements.get(is_opening=True).date, date(2026, 11, 15))
        self.assertEqual(item.movements.get(is_opening=True).supplier, 'Bearing supplier')
        self.assertEqual(item.movements.get(is_opening=True).storage_location, 'Shelf A')
        self.assertFalse(item.opening_requests.exists())
        self.assertEqual(item.unit_prices.get().date, date(2026, 11, 15))

    def test_stock_out_search_filters_available_stock_before_pagination(self):
        for index in range(30):
            SpareItem.objects.create(code=f'EMPTY-{index}', name=f'A spare without stock {index}', category='LOCAL', unit='Each', created_by=self.user)
        response = self.client.get('/api/erp/spares/', {'available_only': 'true', 'is_active': 'true'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)

        self.assertEqual(response.data['results'][0]['id'], str(self.item.pk))
        response = self.client.get('/api/erp/spares/', {'available_only': 'true', 'search': 'MONTH-SP-01'})
        self.assertEqual(response.data['count'], 1)

    def test_receipts_issues_table_balances_and_monthly_carry_forward(self):
        created = self.client.post('/api/erp/spares/', {'creation_request_id': str(uuid4()), 'code': 'LIVE-SP-01', 'name': 'Live balance spare', 'category': 'LOCAL', 'unit': 'Each', 'quantity': '100', 'quantity_date': '2026-11-01'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        item_id = created.data['id']
        for direction, quantity, day, expected in [('IN', '20', '2026-11-10', '120'), ('OUT', '5', '2026-11-20', '115')]:
            response = self.client.post(f'/api/erp/spares/{item_id}/movements/', {'request_id': str(uuid4()), 'movement_type': direction, 'quantity': quantity, 'unit': 'Each', 'date': day}, format='json')
            self.assertEqual(response.status_code, 201, response.data)
            stock = self.client.get(f'/api/erp/spares/{item_id}/').data['stock']
            self.assertEqual(Decimal(stock['current_stock']), Decimal(expected))
        listed = self.client.get('/api/erp/spares/', {'search': 'LIVE-SP-01'}).data['results'][0]['stock']
        self.assertEqual([Decimal(listed[k]) for k in ('opening_stock', 'stock_in', 'stock_out', 'current_stock')], [100, 20, 5, 115])
        history = self.client.get(f'/api/erp/spares/{item_id}/movements/').data['results']
        self.assertEqual({(r['movement_type'], Decimal(r['quantity']), r['date']) for r in history}, {('IN', Decimal('100'), '2026-11-01'), ('IN', Decimal('20'), '2026-11-10'), ('OUT', Decimal('5'), '2026-11-20')})
        november = self.report('2026-11', search='LIVE-SP-01').data['rows'][0]
        december = self.report('2026-12', search='LIVE-SP-01').data['rows'][0]
        self.assertEqual(Decimal(november['closing_quantity']), 115)
        self.assertEqual(december['opening_quantity'], november['closing_quantity'])
