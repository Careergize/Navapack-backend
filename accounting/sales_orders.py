"""Sales-tab order entry uses the AccountERP inventory order ledger."""
from django.db import transaction, IntegrityError
from django.db.models import Sum
from decimal import Decimal
from uuid import uuid5, NAMESPACE_URL
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from erp.operational_policy import authorize
from .api import AccountingAPIView
from .scope import company_id
from .models import Book, Party
from .stock_models import StockProduct, StockOrder, StockMaster
from .stock_api import save_stock_order
from .services import require

class SalesOrders(AccountingAPIView):
    order_kind="sale"
    party_kind="customer"
    def check_access(self,request):
        authorize(request.user,'invoice')
        require(company_id()==1,'Dashboard Sales belongs to the original ERP company.')

    def get(self,request):
        book=Book.objects.first()
        require(book is not None,'Configure AccountERP before entering a sales order.')
        orders=[]
        for order in StockOrder.objects.filter(kind=self.order_kind).select_related('product__unit','party').order_by('-date','-pk'):
            completed=order.stockentry_set.aggregate(q=Sum('quantity'))['q'] or 0
            orders.append({'id':order.pk,'number':order.number,'date':str(order.date),'requiredDate':str(order.required_date),'customer':order.party.name,'item':order.product.name,'unit':order.product.unit.name,'quantity':str(order.quantity),'unitPrice':str(order.unit_price),'discount':str(order.discount),'currency':order.currency,'completed':str(completed),'cancelled':order.cancelled})
        if self.order_kind == 'purchase':
            from inventory.models import RawMaterial
            products = [{'id':'raw:'+p.pk,'name':p.name,'unit':p.unit} for p in RawMaterial.objects.order_by('name','pk')]
        else:
            from erp.models import FinishedStockItem
            products=[{'id':str(p.pk),'name':p.name,'unit':p.unit.name} for p in StockProduct.objects.select_related('unit').order_by('name')]
            linked=set(StockProduct.objects.exclude(source_reference='').values_list('source_reference',flat=True))
            products.extend({'id':'finished:'+p.pk,'name':p.name,'unit':p.unit} for p in FinishedStockItem.objects.order_by('name','pk') if 'finished:'+p.pk not in linked)
        return Response({'currency':book.currency,'products':products,'customers':list(Party.objects.filter(kind=self.party_kind).order_by('name').values('id','name')),'orders':orders})

    @transaction.atomic
    def post(self,request):
        require(Book.objects.select_for_update().first() is not None,'Configure AccountERP first.')
        require(not request.data.get('id'),'Edit existing orders in AccountERP inventory.')
        payload={**request.data,'kind':self.order_kind}
        source=str(payload.get('product',''))
        if self.order_kind == 'purchase':
            require(source.startswith('raw:'), 'Select an existing raw material.')
        if source.startswith('finished:') or (self.order_kind == 'purchase' and source.startswith('raw:')):
            from hashlib import sha256
            if self.order_kind == 'purchase':
                from inventory.models import RawMaterial
                item=RawMaterial.objects.filter(pk=source[len('raw:'):]).first()
                require(item is not None, 'Select an existing raw material.')
            else:
                from erp.models import FinishedStockItem
                item=FinishedStockItem.objects.filter(pk=source[len('finished:'):]).first()
                require(item is not None,'Select an existing finished-goods item.')
            matches=list(StockProduct.objects.filter(source_reference=source))
            require(len(matches)<=1,'Multiple AccountERP items link to this inventory item. Correct their source references first.')
            if matches:
                product=matches[0]
                require(product.unit.name==item.unit,'The linked item unit differs from ERP inventory. Correct the item mapping first.')
            else:
                unit,_=StockMaster.objects.get_or_create(kind='unit',name=item.unit)
                sku=('ERP-RM-' if self.order_kind == 'purchase' else 'ERP-FG-')+sha256(source.encode()).hexdigest()[:32]
                require(not StockProduct.objects.filter(sku=sku).exists(),'An item SKU conflicts with this ERP mapping. Correct it in AccountERP.')
                product=StockProduct.objects.create(name=item.name,sku=sku,unit=unit,source_reference=source)
            payload['product']=product.pk
        try:order=save_stock_order(payload)
        except IntegrityError:raise ValidationError('This order number already exists. Refresh the order list before retrying.')
        return Response({'id':order.pk,'number':order.number},status=201)


class PurchaseOrders(SalesOrders):
    order_kind='purchase'
    party_kind='supplier'

    def check_access(self,request):
        from rest_framework.exceptions import PermissionDenied
        permission='erp.add_purchaseorder' if request.method=='POST' else 'erp.view_purchaseorder'
        if not request.user.is_authenticated or not request.user.is_active or not request.user.has_perm(permission):
            raise PermissionDenied('Your account cannot perform this purchase order action.')
        require(company_id()==1,'Dashboard purchases belong to the original ERP company.')

    @transaction.atomic
    def _link_operational_purchase(self, order, user):
        """Keep the GRN/inventory PO as a projection of the single AccountERP order."""
        from erp.models import PurchaseOrder, PurchaseOrderLine, SharedEntry
        from inventory.models import RawMaterial

        source = order.product.source_reference
        require(source.startswith('raw:'), 'AccountERP purchase orders must map to a raw material before they can be received.')
        material = RawMaterial.objects.filter(pk=source.removeprefix('raw:')).first()
        require(material is not None and material.unit == order.product.unit.name,
                'The AccountERP item does not map to a current raw material with the same unit.')
        rate = Decimal(1) if order.currency == 'UGX' else None
        if order.currency == 'USD':
            shared = SharedEntry.objects.filter(pk='exchange-rates').first()
            entries = shared.content if shared and isinstance(shared.content, list) else []
            candidates = [row for row in entries if row.get('currency') == 'USD'
                          and row.get('targetCurrency', 'UGX') == 'UGX'
                          and row.get('date', '') <= str(order.date)
                          and Decimal(str(row.get('rate', 0))) > 0]
            if candidates:
                latest_date = max(row['date'] for row in candidates)
                rate = Decimal(str([row for row in candidates if row['date'] == latest_date][-1]['rate']))
        operational, created = PurchaseOrder.objects.get_or_create(
            accounting_order=order,
            defaults={
                'request_id': uuid5(NAMESPACE_URL, f'navapack-accounting-purchase:{order.company_id}:{order.pk}'),
                'number': f'ACC-{order.pk}', 'supplier_name': order.party.name,
                'supplier_reference': order.number, 'supplier_contact': order.party.contact,
                'order_date': order.date, 'delivery_date': order.required_date,
                'currency': order.currency, 'exchange_rate_to_ugx': rate,
                'status': 'awaiting_receipt', 'receipt_method': 'grn', 'created_by': user,
            })
        if created:
            net_price = order.unit_price * (Decimal(1) - order.discount / Decimal(100))
            PurchaseOrderLine.objects.create(
                order=operational, description=material.name, unit=material.unit,
                quantity=order.quantity, unit_price=net_price,
                raw_material=material, stock_mode='raw')
        return operational

    @transaction.atomic
    def post(self, request):
        response = super().post(request)
        order = StockOrder.objects.select_related('party', 'product__unit').get(pk=response.data['id'])
        self._link_operational_purchase(order, request.user)
        return response


def sync_accounting_purchase_orders(user):
    """Backfill AccountERP purchase orders created before the GRN link existed."""
    if not user.is_authenticated or not user.has_perm('erp.add_purchaseorder') or not Book.objects.exists():
        return
    linker = PurchaseOrders()
    for order in StockOrder.objects.filter(kind='purchase').select_related('party', 'product__unit').order_by('pk'):
        if hasattr(order, 'operational_purchase_order'):
            continue
        try:
            linker._link_operational_purchase(order, user)
        except ValidationError:
            # An invalid legacy item remains visible in the AccountERP order list,
            # but it must not make the GRN order list unavailable.
            continue
