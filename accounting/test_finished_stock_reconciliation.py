from datetime import date, timedelta
from uuid import uuid4

from django.utils import timezone

from rest_framework.test import APITestCase

from accounts.identity import get_user_model
from erp.models import FinishedStockItem, SharedEntry

from .models import Book, Document, PostingEvent, StockValue, ValueMovement


class FinishedStockReconciliationTests(APITestCase):
    def setUp(self):
        self.accountant = get_user_model().objects.create_user(username='reconciliation-accountant', role='accounts')
        self.book = Book.all_objects.create(pk=1, company='Test book', currency='UGX',
                                           start_date=date(2025, 1, 1), created_by=self.accountant)
        FinishedStockItem.objects.create(
            pk='reconcile-test', name='Reconciliation test', category='carrier-bags', unit='ctn',
            opening_stock='10', opening_date=date(2025, 1, 1),
        )
        SharedEntry.objects.create(key='inventory-ledger', updated_by=self.accountant, content={
            'movements': [
                {'id': 'receipt', 'productId': 'reconcile-test', 'date': '2025-01-02', 'type': 'IN', 'quantity': 5, 'unit': 'ctn'},
                {'id': 'issue', 'productId': 'reconcile-test', 'date': '2025-01-03', 'type': 'OUT', 'quantity': 2, 'unit': 'ctn'},
                {'id': 'legacy-other-unit', 'productId': 'reconcile-test', 'date': '2025-01-03', 'type': 'IN', 'quantity': 200, 'unit': 'kg'},
            ],
            'allocations': [{'productId': 'reconcile-test', 'quantity': 3, 'dispatched': 1}],
            'dispatches': [],
        })
        StockValue.all_objects.create(item='finished:reconcile-test', company=self.book, unit='Ctn', quantity=8,
                                      value=40, last_date=date(2025, 1, 3))
        PostingEvent.all_objects.create(source='finished-movement:receipt', company=self.book, actor=self.accountant,
                                       payload={'item': 'finished:reconcile-test'})
        self.client.force_authenticate(self.accountant)

    def test_compares_physical_reservations_and_posted_values_without_writing(self):
        response = self.client.get('/api/erp/accounting/finished-stock-reconciliation/')
        self.assertEqual(response.status_code, 200, response.data)
        row = next(row for row in response.data['rows'] if row['id'] == 'reconcile-test')
        self.assertEqual((row['physical'], row['reserved'], row['available'], row['posted'], row['difference']),
                         ('13', '2', '11', '8', '5'))
        self.assertEqual(row['pending'], 1)
        self.assertIn('Quantity mismatch', row['issues'])
        self.assertIn('Pending accounting postings', row['issues'])
        self.assertEqual(SharedEntry.objects.get(pk='inventory-ledger').version, 1)
        self.assertEqual(StockValue.all_objects.get(pk='finished:reconcile-test').quantity, 8)

    def test_future_posted_quantities_are_excluded_from_today(self):
        stock = StockValue.all_objects.get(pk='finished:reconcile-test')
        tomorrow = timezone.localdate() + timedelta(days=1)
        document = Document.all_objects.create(
            company=self.book, command=uuid4(), digest='future', kind='stock-receipt', number='FUTURE',
            date=tomorrow, currency='UGX', total=10, actor=self.accountant,
        )
        ValueMovement.objects.create(document=document, stock=stock, quantity=2, value=10)
        StockValue.all_objects.filter(pk=stock.pk).update(quantity=10, value=50, last_date=tomorrow)
        response = self.client.get('/api/erp/accounting/finished-stock-reconciliation/')
        self.assertEqual(response.status_code, 200, response.data)
        row = next(row for row in response.data['rows'] if row['id'] == 'reconcile-test')
        self.assertEqual(row['posted'], '8')

    def test_stock_clerk_cannot_read_accounting_quantities(self):
        clerk = get_user_model().objects.create_user(username='reconciliation-clerk', role='store_keeper')
        self.client.force_authenticate(clerk)
        response = self.client.get('/api/erp/accounting/finished-stock-reconciliation/')
        self.assertEqual(response.status_code, 403)
