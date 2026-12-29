from decimal import Decimal
from uuid import uuid4
from rest_framework.test import APITestCase
from . import tests as baseline
from .models import JournalLine, StockValue
from .stock_models import StockEntry, StockMaster, StockProduct


class StockMasterOpeningTests(APITestCase):
    setUp = baseline.AccountingTests.setUp
    master = baseline.AccountingTests.master

    def post(self, **payload):
        return self.client.post('/api/erp/accounting/stock-workspace/', payload, format='json')

    def test_sample_opening_balances_and_master_details(self):
        unit = self.post(action='master', kind='unit', name='kg', formalName='Kilogram').data['id']
        group = self.post(action='master', kind='group', name='Raw Materials', alias='RM').data['id']
        packaging = self.post(action='master', kind='group', name='Packaging').data['id']
        finished = self.post(action='master', kind='group', name='Finished Goods').data['id']
        samples = [('LDPE Resin', '100', '5000', group), ('PP Resin', '80', '4500', group),
                   ('Packing Film', '40', '7000', packaging), ('Printed Film Roll', '60', '9000', finished),
                   ('Plain Film Roll', '50', '8000', finished)]
        ids = []
        for name, quantity, rate, item_group in samples:
            r = self.post(action='product', name=name, sku=name, unit=unit, group=item_group,
                          openingQuantity=quantity, openingRate=rate, alias=name+' alias')
            self.assertEqual(r.status_code, 201, r.data)
            ids.append(r.data['id'])
        self.assertEqual(StockMaster.objects.get(pk=unit).formal_name, 'Kilogram')
        self.assertEqual(StockMaster.objects.get(pk=group).alias, 'RM')
        self.assertEqual(sum(StockValue.objects.values_list('value', flat=True)), Decimal('2080000'))
        self.assertEqual(sum(StockValue.objects.values_list('quantity', flat=True)), Decimal('330'))
        self.assertEqual(StockEntry.objects.filter(kind='opening').count(), 5)
        self.assertEqual(sum(JournalLine.objects.filter(account_id='1400').values_list('debit', flat=True)), Decimal('2080000'))
        data = self.client.get('/api/erp/accounting/stock-workspace/', {'asOf':'2026-01-01'}).data
        product = next(p for p in data['products'] if p['id'] == ids[0])
        self.assertEqual(Decimal(product['openingQuantity']), 100)
        self.assertEqual(Decimal(product['openingRate']), 5000)
        self.assertEqual(Decimal(product['openingValue']), 500000)
        payload = dict(action='product', id=ids[0], name='LDPE Resin', sku='LDPE Resin',
                       unit=unit, group=group, openingQuantity='100', openingRate='5000', alias='Updated')
        self.assertEqual(self.post(**payload).status_code, 201)
        self.assertEqual(StockEntry.objects.filter(kind='opening').count(), 5)
        self.assertEqual(self.post(**{**payload, 'openingRate':'6000'}).status_code, 400)
        self.assertEqual(StockProduct.objects.get(pk=ids[0]).alias, 'Updated')

    def test_invalid_opening_rolls_back_product(self):
        unit = self.post(action='master', kind='unit', name='kg').data['id']
        r = self.post(action='product', name='Invalid', sku='BAD', unit=unit,
                      openingQuantity='0', openingRate='100')
        self.assertEqual(r.status_code, 400, r.data)
        self.assertFalse(StockProduct.objects.filter(sku='BAD').exists())

    def test_summary_period_group_and_movements_reconcile(self):
        unit = self.post(action='master', kind='unit', name='kg').data['id']
        root = self.post(action='master', kind='group', name='Raw Materials').data['id']
        child = self.post(action='master', kind='group', name='Resins', parent=root).data['id']
        item = self.post(action='product', name='LDPE', sku='LDPE', unit=unit, group=child,
                         openingQuantity='100', openingRate='5000').data['id']
        location = StockMaster.objects.get(kind='godown', name='Main Location').pk
        for kind, date, quantity, cost in [('receipt','2026-02-01','20','120000'),
                                            ('delivery','2026-03-01','10','0')]:
            r = self.post(action='movement', commandId=str(uuid4()), number=str(uuid4()),
                          kind=kind, date=date, product=item, godown=location,
                          quantity=quantity, totalCost=cost, netRevenue='80000')
            self.assertEqual(r.status_code, 201, r.data)
        r = self.client.get('/api/erp/accounting/stock-summary/',
                            {'start':'2026-02-01','end':'2026-03-31','group':root,'interval':'monthly'})
        self.assertEqual(r.status_code, 200, r.data)
        total = r.data['total']
        self.assertEqual(Decimal(total['opening']['value']), 500000)
        self.assertEqual(Decimal(total['inward']['value']), 120000)
        self.assertEqual(Decimal(total['outward']['quantity']), 10)
        self.assertEqual(Decimal(total['closing']['quantity']), 110)
        self.assertEqual(Decimal(total['closing']['value']), Decimal('568333.33'))
        self.assertEqual(Decimal(total['profit']), Decimal('28333.33'))
        self.assertEqual(len(r.data['periods']), 2)
        self.assertEqual(Decimal(r.data['periods'][0]['closing']['value']), 620000)
        self.assertEqual(Decimal(next(g for g in r.data['groups'] if g['id']==root)['closing']['value']),
                         Decimal('568333.33'))

    def test_summary_direct_and_ungrouped_filters(self):
        unit = self.post(action='master', kind='unit', name='kg').data['id']
        root = self.post(action='master', kind='group', name='Materials').data['id']
        child = self.post(action='master', kind='group', name='Resin', parent=root).data['id']
        for name, group, qty in [('Root item', root, '2'), ('Child item', child, '3'), ('Loose item', None, '4')]:
            response = self.post(action='product', name=name, sku=name, unit=unit, group=group,
                                 openingQuantity=qty, openingRate='100')
            self.assertEqual(response.status_code, 201, response.data)
        url = '/api/erp/accounting/stock-summary/'
        period = {'start':'2026-01-01', 'end':'2026-12-31', 'interval':'monthly'}
        direct = self.client.get(url, {**period, 'group':root, 'direct':'1'})
        self.assertEqual(direct.status_code, 200, direct.data)
        self.assertEqual([p['name'] for p in direct.data['products']], ['Root item'])
        self.assertEqual(Decimal(direct.data['total']['closing']['value']), 200)
        loose = self.client.get(url, {**period, 'group':'ungrouped'})
        self.assertEqual(loose.status_code, 200, loose.data)
        self.assertEqual([p['name'] for p in loose.data['products']], ['Loose item'])
        self.assertEqual(Decimal(loose.data['periods'][-1]['closing']['value']), 400)
