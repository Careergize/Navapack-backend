from decimal import Decimal, localcontext
import hashlib
import json
import uuid
from io import BytesIO
from xml.sax.saxutils import escape
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import APIException
from rest_framework.decorators import action
from .models import FinishedStockItem, PurchaseOrder, PurchaseOrderLine
from .views import DraftRecordViewSet
from .finished_stock import item_label
from inventory.models import RawMaterial


class NewStockSerializer(serializers.Serializer):
    category = serializers.ChoiceField(choices=['carrier-bags', 'flat-bags', 'packing'])
    subgroup = serializers.CharField(max_length=200, allow_blank=True, default='')
    customer = serializers.CharField(max_length=200, allow_blank=True, default='')
    size = serializers.CharField(max_length=100, allow_blank=True, default='')
    brand = serializers.CharField(max_length=100, allow_blank=True, default='')
    packing_size = serializers.CharField(max_length=100, allow_blank=True, default='')


class PurchaseLineSerializer(serializers.ModelSerializer):
    stock_label = serializers.SerializerMethodField()
    quantity_received = serializers.SerializerMethodField()
    quantity_remaining = serializers.SerializerMethodField()
    stock_mode = serializers.ChoiceField(choices=['existing', 'manual', 'raw'])
    raw_material = serializers.PrimaryKeyRelatedField(queryset=RawMaterial.objects.all(), required=False, allow_null=True, default=None)
    stock_item = serializers.PrimaryKeyRelatedField(queryset=FinishedStockItem.objects.all(), required=False, allow_null=True, default=None)
    new_item = NewStockSerializer(source='stock_details', required=False, write_only=True)

    class Meta:
        model = PurchaseOrderLine
        fields = ('id', 'description', 'unit', 'quantity', 'unit_price', 'stock_mode', 'stock_item', 'raw_material', 'new_item', 'stock_posted', 'quantity_received', 'quantity_remaining', 'stock_label')
        read_only_fields = ('id', 'stock_posted')

    def get_quantity_received(self, line):
        return str(line.quantity if line.stock_posted else sum((row.quantity_received for row in line.goods_received_lines.all()), Decimal(0)))

    def get_stock_label(self, line):
        if line.raw_material_id:
            return str(line.raw_material)
        return item_label(line.stock_item)

    def get_quantity_remaining(self, line):
        return str(max(Decimal(0), line.quantity - Decimal(self.get_quantity_received(line))))

    def validate(self, attrs):
        item = attrs.get('stock_item')
        raw = attrs.get('raw_material')
        if attrs['stock_mode'] == 'raw':
            if not raw or item or 'stock_details' in attrs or attrs['unit'] != raw.unit:
                raise serializers.ValidationError('Choose an exact raw material and use its stock unit.')
            attrs.update(description=raw.name, stock_details={})
            return attrs
        if raw:
            raise serializers.ValidationError('Raw material must use the raw stock mode.')
        if attrs['stock_mode'] == 'existing':
            if item is None:
                raise serializers.ValidationError({'stock_item': 'Choose a finished-goods stock item.'})
            if attrs['unit'] != item.unit:
                raise serializers.ValidationError({'unit': 'Use the exact unit of the selected stock item.'})
            if attrs.get('stock_details'):
                raise serializers.ValidationError('Use manual details only for a new stock item.')
            attrs['description'] = item.name
            attrs['stock_details'] = {}
        else:
            if item is not None or 'stock_details' not in attrs:
                raise serializers.ValidationError('Manual entry requires new item details and no existing stock item.')
            if len(attrs['description']) > 250:
                raise serializers.ValidationError({'description': 'Stock item names cannot exceed 250 characters.'})
        return attrs


class PurchaseSerializer(serializers.ModelSerializer):
    receipt_method = serializers.ChoiceField(choices=['immediate', 'grn'], default='grn')
    can_receive = serializers.SerializerMethodField()
    request_id = serializers.UUIDField()
    lines = PurchaseLineSerializer(many=True, allow_empty=False, max_length=100)
    total = serializers.SerializerMethodField()
    total_ugx = serializers.SerializerMethodField()
    exchange_rate_to_ugx = serializers.DecimalField(max_digits=24, decimal_places=10, min_value=Decimal('0.0000000001'), required=False, allow_null=True)

    class Meta:
        model = PurchaseOrder
        fields = ('id', 'number', 'request_id', 'supplier_name', 'supplier_reference',
                  'supplier_contact', 'supplier_address', 'order_date', 'delivery_date',
                  'delivery_address', 'currency', 'payment_terms', 'notes', 'status',
                  'lines', 'total', 'total_ugx', 'exchange_rate_to_ugx', 'created_by', 'created_at', 'updated_at', 'receipt_method', 'can_receive')
        read_only_fields = ('number', 'status', 'created_by', 'created_at', 'updated_at')

    def validate_currency(self, value):
        value = value.upper()
        if len(value) != 3 or not value.isascii() or not value.isalpha():
            raise serializers.ValidationError('Enter a three-letter currency code, such as INR or USD.')
        return value

    def validate(self, attrs):
        if attrs['currency'] == 'UGX':
            attrs['exchange_rate_to_ugx'] = Decimal(1)
        if attrs.get('delivery_date') and attrs['delivery_date'] < attrs['order_date']:
            raise serializers.ValidationError({'delivery_date': 'Must be on or after order date.'})
        if attrs['receipt_method'] == 'immediate' and attrs['order_date'] > timezone.localdate():
            raise serializers.ValidationError({'order_date': 'Purchase date cannot be in the future because saving adds stock immediately.'})
        for line in attrs['lines']:
            if line.get('raw_material') and attrs['receipt_method'] != 'grn':
                raise serializers.ValidationError({'receipt_method': 'Receive raw materials through a GRN.'})
            item = line.get('stock_item')
            if attrs['receipt_method'] == 'immediate' and item and attrs['order_date'] < item.opening_date:
                raise serializers.ValidationError({'order_date': 'Purchase date precedes the selected stock item opening date.'})
        return attrs

    def get_total(self, order):
        with localcontext() as context:
            context.prec = 50
            return str(sum((line.quantity * line.unit_price for line in order.lines.all()), Decimal('0')).quantize(Decimal('0.01')))

    def get_total_ugx(self, order):
        rate = order.exchange_rate_to_ugx if order.currency != 'UGX' else Decimal(1)
        if rate is None:
            return None
        with localcontext() as context:
            context.prec = 64
            total = sum((line.quantity * line.unit_price for line in order.lines.all()), Decimal(0))
            return str((total * rate).quantize(Decimal('0.01')))

    def get_can_receive(self, order):
        return any((line.stock_item_id or line.raw_material_id) and not line.stock_posted and Decimal(PurchaseLineSerializer().get_quantity_remaining(line)) > 0 for line in order.lines.all())

    @transaction.atomic
    def create(self, validated_data):
        lines = validated_data.pop('lines')
        order, created = PurchaseOrder.objects.get_or_create(
            request_id=validated_data['request_id'], defaults=validated_data)
        if not created:
            existing = [{**{k: getattr(line, k) for k in ('description', 'unit', 'quantity', 'unit_price', 'stock_mode', 'stock_details', 'raw_material')},
                         'stock_item': line.stock_item if line.stock_mode == 'existing' else None}
                        for line in order.lines.select_related('stock_item')]
            if any(getattr(order, k) != v for k, v in validated_data.items()) or existing != lines:
                error = APIException('This save request was already used with different purchase order details. Reload before creating another order.')
                error.status_code = 409
                raise error
            return order
        # Stock entry is part of the same database transaction as the purchase.
        # The immutable purchase line itself is the receipt, so replay cannot post twice.
        ids = sorted({line['stock_item'].pk for line in lines if line['stock_item']})
        list(FinishedStockItem.objects.select_for_update().filter(pk__in=ids).order_by('pk'))
        for line in lines:
            if line['stock_mode'] == 'manual':
                values = {'name': line['description'], 'unit': line['unit'], **line['stock_details']}
                keys = ('name', 'unit', 'category', 'subgroup', 'customer', 'size', 'brand', 'packing_size')
                normalize = lambda value: ' '.join(value.split()).casefold()
                identity = [normalize(values[key]) for key in keys]
                # Retain all source variants. Ambiguous matches require explicit selection.
                if any([normalize(getattr(item, key)) for key in keys] == identity for item in FinishedStockItem.objects.all()):
                    raise serializers.ValidationError({'lines': 'This finished-goods variant already exists. Choose it using From stock.'})
                key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
                item, new = FinishedStockItem.objects.get_or_create(identity_key=key, defaults={
                    'id': 'purchase-' + uuid.uuid4().hex, 'opening_stock': 0,
                    'opening_date': order.order_date, **values})
                if not new:
                    raise serializers.ValidationError({'lines': 'This stock variant was just added by another purchase. Choose it using From stock.'})
                line['stock_item'] = item
            PurchaseOrderLine.objects.create(order=order, stock_posted=order.receipt_method == 'immediate', **line)
        order.status = 'received' if order.receipt_method == 'immediate' else 'awaiting_receipt'
        order.save(update_fields=['status', 'updated_at'])
        if order.receipt_method == 'immediate':
            from accounting.integration import purchase_received
            purchase_received(order, order.created_by)
        return order


class PurchaseOrderViewSet(DraftRecordViewSet):
    queryset = PurchaseOrder.objects.select_related('created_by').prefetch_related('lines__goods_received_lines', 'lines__stock_item', 'lines__raw_material').all()
    serializer_class = PurchaseSerializer

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def list(self, request, *args, **kwargs):
        from accounting.sales_orders import sync_accounting_purchase_orders
        sync_accounting_purchase_orders(request.user)
        response = super().list(request, *args, **kwargs)
        response.data['can_create'] = request.user.has_perm('erp.add_purchaseorder')
        return response

    @action(detail=True, methods=['get'], url_path='pdf')
    def pdf(self, request, pk=None):
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle
        order = self.get_object()
        data = self.get_serializer(order).data
        styles = getSampleStyleSheet()
        normal = styles['BodyText']
        def cell(value):
            return Paragraph(escape(str(value or '—')), normal)
        story = [Paragraph('Purchase Order ' + escape(data['number']), styles['Title']),
                 Paragraph('Order date: ' + escape(data['order_date']) + '    Currency: ' + escape(data['currency']), normal),
                 Spacer(1, 12)]
        for label, value in [('Supplier', data['supplier_name']), ('Reference', data['supplier_reference']),
                             ('Contact', data['supplier_contact']), ('Supplier address', data['supplier_address']),
                             ('Delivery address', data['delivery_address']), ('Expected delivery', data['delivery_date']),
                             ('Payment terms', data['payment_terms']), ('Notes', data['notes'])]:
            if value:
                story.append(Paragraph('<b>' + label + ':</b> ' + escape(str(value)).replace('\n', '<br/>'), normal))
        story.append(Spacer(1, 14))
        rows = [[cell(value) for value in ['Item', 'Quantity', 'Unit', 'Unit price', 'Amount']]]
        for line in data['lines']:
            amount = Decimal(str(line['quantity'])) * Decimal(str(line['unit_price']))
            rows.append([cell(line['description']), cell(line['quantity']), cell(line['unit']),
                         cell(line['unit_price']), cell(f'{amount:.2f}')])
        table = LongTable(rows, colWidths=[215, 65, 45, 75, 85], repeatRows=1)
        table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8eef5')),
                                   ('GRID', (0, 0), (-1, -1), .35, colors.HexColor('#ccd5df')),
                                   ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
        story.append(table)
        story.append(Spacer(1, 12))
        story.append(Paragraph('<b>Total before tax: ' + escape(data['currency']) + ' ' + escape(str(data['total'])) + '</b>', normal))
        output = BytesIO()
        SimpleDocTemplate(output, pagesize=A4, leftMargin=45, rightMargin=45, topMargin=45, bottomMargin=45).build(story)
        response = HttpResponse(output.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = 'attachment; filename="purchase-order-' + str(order.pk) + '.pdf"'
        return response
