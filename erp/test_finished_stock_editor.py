from decimal import Decimal
from rest_framework.test import APITestCase
from . import test_shared_entries
from .models import FinishedStockItem, SharedEntry, EntryRevision, Unit


class FinishedEditorTests(APITestCase):
    setUp = test_shared_entries.SharedEntryTests.setUp

    def document(self):
        item = FinishedStockItem.objects.filter(unit='ctn').first()
        url = f'/api/erp/finished-stock/items/{item.pk}/'
        loaded = self.client.get(url)
        self.assertEqual(loaded.status_code,200,loaded.data)
        product = {k:loaded.data['product'][k] for k in ('itemDetails','category','subgroup','customer','size','brand','packingSize','unit','openingStock','openingDate')}
        return item,url,{'token':loaded.data['token'],'product':product,'settings':{'averageWeight':'7.2','unitPrice':'76000','marginPercent':'10','vatApplicable':True,'ledApplicable':True}}

    def test_save_all_inputs_reload_and_audit_without_posting_movements(self):
        item,url,body=self.document()
        body['product'].update(itemDetails='Edited finished bag',category='flat-bags',subgroup='Edited group',customer='Edited customer',size='40x50',brand='Edited brand',packingSize='100 PCS',openingStock='123.456789',openingDate='2026-08-01')
        response=self.client.put(url,body,format='json')
        self.assertEqual(response.status_code,200,response.data)
        item.refresh_from_db()
        self.assertEqual(item.opening_stock,Decimal('123.456789'))
        self.assertEqual(item.name,'Edited finished bag')
        self.assertEqual(item.customer,'Edited customer')
        self.assertEqual(item.size,'40x50')
        self.assertEqual(item.brand,'Edited brand')
        self.assertEqual(item.packing_size,'100 PCS')
        reloaded=self.client.get(url).data
        self.assertEqual(reloaded['settings'],body['settings'])
        self.assertEqual(reloaded['product']['openingDate'],'2026-08-01')
        self.assertNotEqual(reloaded['token'],body['token'])
        self.assertEqual(EntryRevision.objects.count(),2)
        self.assertFalse(SharedEntry.objects.filter(pk='inventory-ledger').exists())
        self.assertEqual(self.client.put(url,body,format='json').status_code,409)

    def test_invalid_cop_rolls_back_item_changes(self):
        item,url,body=self.document();original=item.name
        body['product']['itemDetails']='Must not save'
        body['settings']['marginPercent']='101'
        self.assertEqual(self.client.put(url,body,format='json').status_code,400)
        item.refresh_from_db();self.assertEqual(item.name,original)
        self.assertEqual(EntryRevision.objects.count(),0)

    def test_accounts_can_update_cost_inputs_but_not_stock_master(self):
        self.client.force_authenticate(self.accounts)
        item,url,body=self.document()
        self.assertFalse(self.client.get(url).data['canEditStock'])
        self.assertEqual(self.client.put(url,body,format='json').status_code,200)
        body['token']=self.client.get(url).data['token'];body['product']['openingStock']='999'
        self.assertEqual(self.client.put(url,body,format='json').status_code,403)
        self.client.force_authenticate(self.store)
        self.assertEqual(self.client.get(url).status_code,403)

    def test_unit_relabel_and_future_opening_date_are_rejected(self):
        item,url,body=self.document()
        item.opening_stock=10;item.save()
        body['token']=self.client.get(url).data['token'];body['product']['openingStock']=10
        Unit.objects.get_or_create(code='kg',defaults={'name':'Kilogram'})
        body['product']['unit']='kg'
        self.assertEqual(self.client.put(url,body,format='json').status_code,400)
        body['product']['unit']='ctn';body['product']['openingDate']='2099-01-01'
        self.assertEqual(self.client.put(url,body,format='json').status_code,400)

    def test_external_price_update_is_detected(self):
        item,url,body=self.document()
        SharedEntry.objects.create(key='finished-cop-settings',content={item.pk:{**body['settings'],'unitPrice':'80000'}},updated_by=self.admin)
        self.assertEqual(self.client.put(url,body,format='json').status_code,409)

    def test_item_details_can_save_with_unrecorded_costing_inputs(self):
        item,url,body=self.document()
        body['product']['customer']='New customer'
        body['settings'].update(averageWeight=None,unitPrice=None,marginPercent=None,ledApplicable=False)
        response=self.client.put(url,body,format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertIsNone(response.data['settings']['unitPrice'])
        item.refresh_from_db();self.assertEqual(item.customer,'New customer')
