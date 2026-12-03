import csv
import json
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
from accounts.identity import get_user_model
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APITestCase
from .models import RawMaterial, RawMovement


class RawExportTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('raw-export-admin', password='test-password')
        self.client.force_authenticate(self.user)
        self.item = RawMaterial.objects.create(id='export-grade', name='=Exact grade', family='HDPE', category='virgin', unit='kg', opening_stock=Decimal('10.125'), opening_date=date(2026, 1, 1))
        self.unknown = RawMaterial.objects.create(id='export-unknown', name='Unknown ink', family='Ink', category='ink', unit='litre', opening_stock=None, opening_date=date(2026, 1, 1))
        RawMovement.objects.create(id='export-prior', material=self.item, date=date(2026, 1, 15), movement_type='IN', quantity='2.125', source_category='LOCAL')
        RawMovement.objects.create(id='export-in', material=self.item, date=date(2026, 2, 10), movement_type='IN', quantity='3.5', source_category='IMPORTED', reference='=literal reference', bag_count=1, kg_per_bag=Decimal('3.5'))
        RawMovement.objects.create(id='export-out', material=self.item, date=date(2026, 2, 11), movement_type='OUT', quantity='1.25')

    def download(self, **params):
        return self.client.get('/api/erp/raw-inventory/export/', {'export': 'xlsx', 'view': 'report', 'month': '2026-02', 'material_ids': json.dumps([self.item.pk]), **params})

    def test_monthly_excel_dates_balances_and_literal_names(self):
        response = self.download()
        self.assertEqual(response.status_code, 200)
        self.assertIn('2026-02.xlsx', response['Content-Disposition'])
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertIn('2026-02-01 to 2026-02-28', sheet['A2'].value)
        self.assertEqual(sheet['A5'].value, '=Exact grade')
        self.assertEqual(sheet['A5'].data_type, 's')
        self.assertEqual(sheet['C5'].value.date(), date(2026, 1, 1))
        self.assertEqual([sheet.cell(5, col).value for col in range(5, 9)], [12.25, 3.5, 1.25, 14.5])
        self.assertEqual(sheet.freeze_panes, 'B5')

    def test_movements_export_matches_material_and_direction_filters(self):
        response = self.download(view='movements', movement_type='IN')
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet.max_row, 6)
        self.assertEqual(sheet['A5'].value.date(), date(2026, 2, 10))
        self.assertEqual(sheet['D5'].value, 'Imported')
        self.assertEqual(sheet['J5'].value, 1)
        self.assertEqual(sheet['K5'].value, 3.5)
        self.assertEqual(sheet['H5'].value, '=literal reference')
        self.assertEqual(sheet['H5'].data_type, 's')
        self.assertEqual(sheet['D6'].value, 'Local')

    def test_unknown_and_empty_exports_do_not_invent_balances(self):
        sheet = load_workbook(BytesIO(self.download(view='levels', material_ids=json.dumps([self.unknown.pk])).content)).active
        self.assertIsNone(sheet['E5'].value)
        self.assertIsNone(sheet['H5'].value)
        self.assertEqual(sheet['D5'].value, 'litre')
        self.assertEqual(sheet['I5'].value, 'Not recorded')
        empty = load_workbook(BytesIO(self.download(material_ids='[]').content)).active
        self.assertEqual(empty.max_row, 4)

    def test_monthly_csv_includes_period_dates_and_exact_balances(self):
        response = self.download(export='csv', material_ids=json.dumps([self.item.pk, self.unknown.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Type'].startswith('text/csv'))
        self.assertIn('2026-02.csv', response['Content-Disposition'])
        rows = list(csv.reader(StringIO(response.content.decode('utf-8-sig'))))
        self.assertIn('2026-02-01 to 2026-02-28', rows[1][0])
        self.assertEqual(rows[4][0], "'=Exact grade")
        self.assertEqual(rows[4][2], '2026-01-01')
        self.assertEqual([Decimal(value) for value in rows[4][4:8]], [Decimal('12.25'), Decimal('3.5'), Decimal('1.25'), Decimal('14.5')])
        self.assertEqual(rows[5][4], '')
        self.assertEqual(rows[5][7], '')

    def test_pdf_is_a_download_for_each_view(self):
        for view in ['levels', 'movements', 'report']:
            response = self.download(export='pdf', view=view)
            self.assertEqual(response.status_code, 200, response.content[:300])
            self.assertEqual(response['Content-Type'], 'application/pdf')
            self.assertTrue(response.content.startswith(b'%PDF-'))

    def test_permissions_and_input_validation(self):
        for changes in [{'month': '2026-13'}, {'view': 'unknown'}, {'export': 'unsupported'}, {'material_ids': '{}'}, {'movement_type': 'INVALID'}]:
            self.assertEqual(self.download(**changes).status_code, 400)
        user = get_user_model().objects.create_user('raw-export-no-access', password='test-password')
        self.client.force_authenticate(user)
        self.assertEqual(self.download().status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.download().status_code, [401, 403])
