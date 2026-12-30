from decimal import Decimal
import hashlib
import json
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import FinishedStockItem, PurchaseOrderLine, GoodsReceivedLine, SharedEntry


class FinishedStockInput(serializers.Serializer):
    requestId = serializers.UUIDField()
    quotationId = serializers.UUIDField(required=False)
    quotationLineId = serializers.UUIDField(required=False)
    name = serializers.CharField(max_length=250)
    category = serializers.ChoiceField(choices=FinishedStockItem._meta.get_field('category').choices)
    unit = serializers.CharField(max_length=30)
    opening_date = serializers.DateField(required=False)
    subgroup = serializers.CharField(max_length=200, allow_blank=True, default='')
    customer = serializers.CharField(max_length=200, allow_blank=True, default='')
    size = serializers.CharField(max_length=100, allow_blank=True, default='')
    brand = serializers.CharField(max_length=100, allow_blank=True, default='')
    packing_size = serializers.CharField(max_length=100, allow_blank=True, default='')

    average_weight = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'), required=False)
    total_kg = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=0, required=False)
    selling_price_ugx = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=0, required=False)
    selling_price_per_kg_ugx = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=0, required=False)

    def validate(self, data):
        if ('quotationId' in data) != ('quotationLineId' in data):
            raise serializers.ValidationError('Provide both the quotation and line references.')
        if 'quotationId' not in data and 'opening_date' not in data:
            raise serializers.ValidationError({'opening_date': 'Enter the opening date.'})
        return data

    def validate_opening_date(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError('Opening date cannot be in the future.')
        return value


def item_data(item):
    return {'sourceSheet': 'Manual entry', 'sourceRow': 0, 'sourceCustomer': '',
            'customerInherited': False, 'sourceUnit': item.unit, 'sourceClosingStock': None, 'dataNotes': [],
            **item.reference, 'id': item.pk, 'itemDetails': item.name, 'category': item.category,
            'subgroup': item.subgroup, 'customer': item.customer, 'size': item.size, 'brand': item.brand,
            'packingSize': item.packing_size, 'unit': item.unit,
            'averageWeight': float(item.average_weight) if item.average_weight is not None else None,
            'totalKg': float(item.total_kg) if item.total_kg is not None else None,
            'sellingPriceUgx': float(item.selling_price_ugx) if item.selling_price_ugx is not None else None,
            'sellingPricePerKgUgx': float(item.selling_price_per_kg_ugx) if item.selling_price_per_kg_ugx is not None else None,
            'openingStock': None if item.opening_stock is None else float(item.opening_stock),
            'openingDate': item.opening_date.isoformat()}


def item_label(item):
    if item is None:
        return ''
    return ' · '.join(value for value in (item.name, item.size, item.brand, item.packing_size, item.customer, item.unit) if value)


def wip_movements():
    wip = SharedEntry.objects.filter(pk='work-in-progress').values_list('content', flat=True).first() or []
    return [
        {'id': f"wip-{move['id']}", 'productId': move['productId'], 'date': move['date'],
         'type': 'IN', 'quantity': float(move['quantity']), 'unit': move['unit'],
         'reference': f"WIP-{move['id']}", 'wipId': row['id'], 'batch': 'work-in-progress',
         'movementPurpose': 'receipt'}
        for row in wip for move in row.get('transfers', [])
    ]


class FinishedStockSnapshot(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        if not request.user.has_perm('erp.add_finishedstockitem'):
            raise PermissionDenied('Finished goods item creation permission is required.')
        serializer = FinishedStockInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        item_id = f"finished-{values.pop('requestId')}"
        quotation_id = values.pop('quotationId', None)
        line_id = values.pop('quotationLineId', None)
        if quotation_id:
            if not request.user.has_perm('quotations.add_quotation'):
                raise PermissionDenied('Quotation editing permission is required.')
            from quotations.models import QuotationDraft
            draft = QuotationDraft.objects.filter(pk=quotation_id).first()
            if draft and (draft.created_by_id != request.user.pk or draft.editor_data.get('deletedAt')):
                raise PermissionDenied('This quotation cannot accept a finished product.')
            values['reference'] = {'quotationSource': {'quotationId': str(quotation_id), 'lineId': str(line_id),
                                                       'createdBy': str(request.user.pk)}}
        item = FinishedStockItem.objects.filter(pk=item_id).first()
        values.setdefault('opening_date', item.opening_date if item else timezone.localdate())
        if item:
            if any(getattr(item, field) != value for field, value in values.items()):
                raise serializers.ValidationError('This creation request was already saved with different details.')
            return Response(item_data(item))
        fields = ('name', 'unit', 'category', 'subgroup', 'customer', 'size', 'brand', 'packing_size')
        def identity(row):
            return [' '.join(row[field].split()).casefold() for field in fields]
        variant = identity(values)
        if any(identity(row) == variant for row in FinishedStockItem.objects.values(*fields).iterator()):
            raise serializers.ValidationError('This finished-goods variant already exists. Select the existing item.')
        key = hashlib.sha256(json.dumps(variant).encode()).hexdigest()
        item, created = FinishedStockItem.objects.get_or_create(identity_key=key, defaults={
            **values, 'id': item_id, 'opening_stock': 0,
        })
        if not created and (item.pk != item_id or any(getattr(item, field) != value for field, value in values.items())):
            raise serializers.ValidationError('This variant already exists. Select the saved item.')
        return Response(item_data(item), status=201 if created else 200)

    def get(self, request):
        if not (request.user.has_perm('erp.view_finishedstockitem') or request.user.has_perm('erp.view_purchaseorder') or request.user.has_perm('erp.view_goodsreceivednote')):
            raise PermissionDenied('Your account does not have permission to view finished-goods stock.')
        lines = PurchaseOrderLine.objects.filter(stock_posted=True).select_related('order', 'stock_item')
        grn_lines = GoodsReceivedLine.objects.filter(quantity_received__gt=0).filter(
            Q(purchase_line__stock_item__isnull=False) | Q(purchase_line__isnull=True, stock_item__isnull=False)
        ).select_related('note', 'purchase_line__stock_item', 'stock_item')
        grn_receipts = [{'id': f'grn-line-{line.pk}', 'productId': line.purchase_line.stock_item_id if line.purchase_line_id else line.stock_item_id,
                         'date': line.note.receipt_date.isoformat(), 'type': 'IN',
                         'quantity': float(line.quantity_received - line.damaged_quantity), 'unit': line.unit_snapshot,
                         'reference': line.note.number, 'remarks': line.remarks, 'customer': line.note.supplier_name,
                         'batch': 'reference-stock', 'movementPurpose': 'receipt',
                         'purchaseOrderId': str(line.note.purchase_order_id) if line.note.purchase_order_id else '', 'goodsReceivedNoteId': str(line.note_id)}
                        for line in grn_lines if line.quantity_received > line.damaged_quantity]
        wip_receipts = wip_movements()
        return Response({'products': [item_data(item) for item in FinishedStockItem.objects.all()],
                         'canCreateItem': request.user.has_perm('erp.add_finishedstockitem'),
                         'receipts': [{'id': f'purchase-line-{line.pk}', 'productId': line.stock_item_id,
                                       'date': line.order.order_date.isoformat(), 'type': 'IN',
                                       'quantity': float(line.quantity), 'unit': line.unit,
                                       'reference': line.order.number, 'remarks': line.order.notes,
                                       'customer': line.order.supplier_name, 'batch': 'reference-stock',
                                       'movementPurpose': 'receipt', 'purchaseOrderId': str(line.order_id)} for line in lines] + grn_receipts + wip_receipts})
