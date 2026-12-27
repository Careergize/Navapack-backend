from copy import deepcopy
from decimal import Decimal
from uuid import uuid4

from accounts.identity import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import Customer, FinishedStockItem
from .operational_records import commercial_totals


class SalesOrderItemTaxTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('item-tax-admin', password='test-password')
        self.client.force_authenticate(self.user)
        self.product = FinishedStockItem.objects.create(id='item-tax-bags', name='Bags', unit='kg', category='packing', opening_stock=100, opening_date=timezone.localdate())
        customer = self.client.post('/api/erp/customers/', {'name': 'New order customer', 'customer_type': 'B2B', 'creation_key': str(uuid4())}, format='json')
        self.assertEqual(customer.status_code, 201, customer.data)
        self.customer_id = f"db:{customer.data['id']}"
        self.lines = [dict(id='taxed', itemId=self.product.pk, itemName='Bags', fulfillmentSource='stock', quantity=1, unit='kg', unitPrice=100, vatApplicable=True),
                      dict(id='untaxed', itemId=self.product.pk, itemName='Bags', fulfillmentSource='stock', quantity=1, unit='kg', unitPrice=100, vatApplicable=False)]

    def body(self):
        return {'creationKey': str(uuid4()), 'customerId': self.customer_id, 'customerName': 'New order customer', 'marketingPersonName': 'Representative', 'customerType': 'B2B', 'currency': 'UGX', 'taxRate': 18, 'date': timezone.localdate().isoformat(), 'items': deepcopy(self.lines), 'commercialPricing': {'taxMode': 'exclusive', 'discount': 0}}

    def test_new_customer_is_an_order_option_and_item_checkboxes_are_persisted(self):
        options = self.client.get('/api/erp/production-workflow/order-options/')
        self.assertEqual(options.status_code, 200, options.data)
        self.assertIn(self.customer_id, [row['id'] for row in options.data['customers']])
        body = self.body()
        saved = self.client.post('/api/erp/production-workflow/orders/', body, format='json')
        self.assertEqual(saved.status_code, 201, saved.data)
        self.assertEqual(saved.data['orderTotal'], 218)
        self.assertEqual([row['vatApplicable'] for row in saved.data['items']], [True, False])
        orders = self.client.get('/api/erp/production-workflow/orders/').data
        self.assertEqual(orders[0]['orderTotal'], 218)
        self.assertEqual(self.client.post('/api/erp/production-workflow/orders/', body, format='json').data['id'], saved.data['id'])
        self.assertEqual(Customer.objects.filter(name='New order customer').count(), 1)

    def test_mixed_inclusive_prices_and_proportional_discount(self):
        self.lines[0]['unitPrice'] = 118
        subtotal, tax, total, _ = commercial_totals(self.lines, Decimal(0), Decimal(18), 'inclusive')
        self.assertEqual((subtotal, tax, total), (Decimal(218), Decimal(18), Decimal(218)))
        _, tax, total, _ = commercial_totals(self.lines, Decimal('21.80'), Decimal(18), 'inclusive')
        self.assertEqual((tax, total), (Decimal('16.20'), Decimal('196.20')))

    def test_led_can_be_selected_independently_from_vat(self):
        self.lines[1]['ledSnapshot'] = {'selectedAmount': 10, 'vatOnLED': True}
        _, tax, total, led = commercial_totals(self.lines, Decimal(0), Decimal(18), 'exclusive')
        self.assertEqual((tax, total, led), (Decimal(18), Decimal(228), Decimal(10)))
        self.lines[0]['ledSnapshot'] = {'selectedAmount': 10, 'vatOnLED': True}
        _, tax, total, led = commercial_totals(self.lines, Decimal(0), Decimal(18), 'exclusive')
        self.assertEqual((tax, total, led), (Decimal('19.80'), Decimal('239.80'), Decimal(20)))

    def test_no_vat_and_legacy_unselected_flags(self):
        for line in self.lines:
            line['vatApplicable'] = False
        self.assertEqual(commercial_totals(self.lines, Decimal(0), Decimal(18), 'exclusive')[2], Decimal(200))
        for line in self.lines:
            line.pop('vatApplicable')
        self.assertEqual(commercial_totals(self.lines, Decimal(0), Decimal(18), 'exclusive')[2], Decimal(236))

    def test_invalid_checkbox_value_is_rejected(self):
        body = self.body()
        body['items'][0]['vatApplicable'] = 'false'
        response = self.client.post('/api/erp/production-workflow/orders/', body, format='json')
        self.assertEqual(response.status_code, 400, response.data)
