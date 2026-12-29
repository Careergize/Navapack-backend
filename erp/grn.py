from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied
from .models import FinishedStockItem, GoodsReceivedNote, GoodsReceivedLine, PurchaseOrder, PurchaseOrderLine
from .views import DraftRecordViewSet
from .finished_stock import item_label
from quotations.from_order import COMPANY
from inventory.models import RawMaterial, RawMovement


class GRNLineSerializer(serializers.ModelSerializer):
    stock_label = serializers.SerializerMethodField()
    description = serializers.CharField(source='description_snapshot', max_length=300, required=False, allow_blank=True)
    unit = serializers.CharField(source='unit_snapshot', max_length=30, required=False, allow_blank=True)
    quantity_ordered = serializers.DecimalField(source='quantity_ordered_snapshot', max_digits=14, decimal_places=3, required=False, allow_null=True)
    unit_price = serializers.DecimalField(source='unit_price_snapshot', max_digits=14, decimal_places=2, required=False, allow_null=True)
    stock_item = serializers.PrimaryKeyRelatedField(queryset=FinishedStockItem.objects.all(), required=False, allow_null=True)
    raw_material = serializers.PrimaryKeyRelatedField(queryset=RawMaterial.objects.all(), required=False, allow_null=True)
    quantity_accepted = serializers.SerializerMethodField()

    class Meta:
        model = GoodsReceivedLine
        fields = ('id', 'purchase_line', 'stock_item', 'raw_material', 'description', 'unit', 'unit_price', 'quantity_ordered', 'previously_received',
                  'quantity_received', 'damaged_quantity', 'missing_quantity', 'quantity_accepted', 'remarks', 'stock_label')
        read_only_fields = ('id', 'previously_received')

    def get_quantity_accepted(self, line):
        return str(line.quantity_received - line.damaged_quantity)

    def get_stock_label(self, line):
        if line.purchase_line_id and line.purchase_line.raw_material_id:
            return str(line.purchase_line.raw_material)
        if line.purchase_line_id:
            return item_label(line.purchase_line.stock_item)
        return str(line.raw_material) if line.raw_material_id else item_label(line.stock_item)

    def validate(self, attrs):
        if attrs.get('damaged_quantity', 0) > attrs['quantity_received']:
            raise serializers.ValidationError('Damaged quantity cannot exceed received quantity.')
        if attrs['quantity_received'] + attrs.get('missing_quantity', 0) <= 0:
            raise serializers.ValidationError('Enter received goods or a missing quantity for this item.')
        attrs.setdefault('damaged_quantity', Decimal(0))
        attrs.setdefault('missing_quantity', Decimal(0))
        attrs.setdefault('remarks', '')
        purchase_line = attrs.get('purchase_line')
        if purchase_line:
            if attrs.get('stock_item') or attrs.get('raw_material'):
                raise serializers.ValidationError('Choose either a purchase order line or a direct stock item.')
        else:
            stock_item, raw_material = attrs.get('stock_item'), attrs.get('raw_material')
            if bool(stock_item) == bool(raw_material):
                raise serializers.ValidationError('Choose exactly one finished-goods item or raw material for a GRN without a purchase order.')
            if not attrs.get('description_snapshot'):
                attrs['description_snapshot'] = raw_material.name if raw_material else stock_item.name
            if not attrs.get('unit_snapshot'):
                attrs['unit_snapshot'] = raw_material.unit if raw_material else stock_item.unit
            unit = raw_material.unit if raw_material else stock_item.unit
            if attrs['unit_snapshot'] != unit:
                raise serializers.ValidationError({'unit': 'Use the selected stock item unit.'})
            if attrs.get('quantity_ordered_snapshot') is None or attrs['quantity_ordered_snapshot'] <= 0:
                raise serializers.ValidationError({'quantity_ordered': 'Enter the total quantity expected for this direct receipt.'})
            if attrs.get('unit_price_snapshot') is None or attrs['unit_price_snapshot'] < 0:
                raise serializers.ValidationError({'unit_price': 'Enter a non-negative unit price for this direct receipt.'})
            attrs.setdefault('previously_received', Decimal(0))
        return attrs


class GRNPrintFields(serializers.Serializer):
    currency = serializers.CharField(max_length=3, allow_blank=True, required=False)
    reference = serializers.CharField(max_length=250, allow_blank=True, required=False)
    reference_date = serializers.DateField(allow_null=True, required=False)
    other_references = serializers.CharField(max_length=500, allow_blank=True, required=False)
    consignee_name = serializers.CharField(max_length=250, allow_blank=True, required=False)
    consignee_address = serializers.CharField(max_length=1000, allow_blank=True, required=False)
    consignee_tax_id = serializers.CharField(max_length=50, allow_blank=True, required=False)
    consignee_contact = serializers.CharField(max_length=250, allow_blank=True, required=False)


class GRNSerializer(serializers.ModelSerializer):
    request_id = serializers.UUIDField()
    lines = GRNLineSerializer(many=True, allow_empty=False, max_length=100)
    po_number = serializers.SerializerMethodField()
    supplier_name = serializers.CharField(max_length=200, required=False, allow_blank=True)
    print_fields = GRNPrintFields(required=False, write_only=True)
    print_details = serializers.SerializerMethodField()

    def get_print_details(self, note):
        order = note.purchase_order
        snapshot = note.print_snapshot
        result = {
            'company': {key: COMPANY[key] for key in ('legalName', 'address', 'tin', 'email', 'telephone')},
            'supplier_address': order.supplier_address if order else '', 'supplier_contact': order.supplier_contact if order else '',
            'currency': order.currency if order else 'UGX', 'reference': (order.supplier_reference or order.number) if order else '',
            'reference_date': order.order_date.isoformat() if order else None,
            'consignee_name': COMPANY['legalName'], 'consignee_address': (order.delivery_address or COMPANY['address']) if order else COMPANY['address'],
            'consignee_tax_id': COMPANY['tin'], 'consignee_contact': COMPANY['email'],
        }
        result.update(snapshot)
        lines = []
        for row in note.lines.all():
            rate = row.unit_price_snapshot if row.unit_price_snapshot is not None else row.purchase_line.unit_price
            amount = (row.quantity_received * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            lines.append({'rate': str(rate), 'amount': str(amount)})
        return {**result, 'lines': lines, 'total': str(sum((Decimal(row['amount']) for row in lines), Decimal('0')))}

    def get_po_number(self, note):
        return note.purchase_order.number if note.purchase_order_id else ''

    class Meta:
        model = GoodsReceivedNote
        fields = ('id', 'number', 'request_id', 'purchase_order', 'po_number', 'receipt_date',
                  'supplier_name', 'received_by', 'receiver_name', 'authorized_person', 'notes',
                  'lines', 'print_fields', 'print_details', 'created_at', 'updated_at')
        read_only_fields = ('number', 'received_by', 'receiver_name', 'created_at', 'updated_at')

    def validate(self, attrs):
        attrs.setdefault('authorized_person', '')
        attrs.setdefault('notes', '')
        if attrs['receipt_date'] > timezone.localdate():
            raise serializers.ValidationError({'receipt_date': 'Receipt date cannot be in the future.'})
        order = attrs.get('purchase_order')
        if order and attrs['receipt_date'] < order.order_date:
            raise serializers.ValidationError({'receipt_date': 'Receipt date cannot precede the PO date.'})
        if not order and not attrs.get('supplier_name', '').strip():
            raise serializers.ValidationError({'supplier_name': 'Enter a supplier when receiving goods without a purchase order.'})
        ids = [row['purchase_line'].pk for row in attrs['lines'] if row.get('purchase_line')]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError({'lines': 'Enter each PO line only once per GRN.'})
        if order and any(not row.get('purchase_line') for row in attrs['lines']):
            raise serializers.ValidationError({'lines': 'Select a purchase order line for every row.'})
        if not order and any(row.get('purchase_line') for row in attrs['lines']):
            raise serializers.ValidationError({'lines': 'A purchase order line cannot be used without its order.'})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        lines = list(validated_data.pop('lines'))
        order = validated_data.get('purchase_order')
        if order:
            order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        else:
            validated_data['purchase_order'] = None
        print_fields = validated_data.pop('print_fields', {})
        if 'reference_date' in print_fields and print_fields['reference_date'] is not None:
            print_fields['reference_date'] = print_fields['reference_date'].isoformat()
        actor = validated_data['received_by']
        raw_ids = {row['purchase_line'].raw_material_id for row in lines if row.get('purchase_line') and row['purchase_line'].raw_material_id}
        raw_ids.update(row['raw_material'].pk for row in lines if row.get('raw_material'))
        if raw_ids and not actor.has_perm('inventory.add_rawmovement'):
            raise PermissionDenied('Raw Material Stock IN permission is required to receive these PO lines.')
        raw_materials = {material.pk: material for material in RawMaterial.objects.select_for_update().filter(pk__in=raw_ids).order_by('pk')}
        print_snapshot = {
            'company': {key: COMPANY[key] for key in ('legalName', 'address', 'tin', 'email', 'telephone')},
            'supplier_address': order.supplier_address if order else '', 'supplier_contact': order.supplier_contact if order else '',
            'currency': order.currency if order else print_fields.get('currency') or 'UGX',
            'reference': order.supplier_reference or order.number if order else '',
            'reference_date': order.order_date.isoformat() if order else None,
            'consignee_name': COMPANY['legalName'], 'consignee_address': order.delivery_address or COMPANY['address'] if order else COMPANY['address'],
            'consignee_tax_id': COMPANY['tin'], 'consignee_contact': COMPANY['email'],
            **print_fields,
            'entered': print_fields,
        }
        note, created = GoodsReceivedNote.objects.get_or_create(request_id=validated_data['request_id'], defaults={
            **validated_data, 'print_snapshot': print_snapshot, 'supplier_name': order.supplier_name if order else validated_data['supplier_name'].strip(),
            'receiver_name': (actor.get_full_name() or actor.username)[:200]})
        if not created:
            previous = list(note.lines.order_by('id').values('purchase_line_id','stock_item_id','raw_material_id','description_snapshot','unit_snapshot','quantity_ordered_snapshot','unit_price_snapshot','quantity_received','damaged_quantity','missing_quantity','remarks'))
            expected = []
            for row in lines:
                purchase_line = row.get('purchase_line')
                expected.append({'purchase_line_id':row.get('purchase_line').pk if row.get('purchase_line') else None,
                    'stock_item_id':row.get('stock_item').pk if row.get('stock_item') else None,
                    'raw_material_id':row.get('raw_material').pk if row.get('raw_material') else None,
                    'description_snapshot':purchase_line.description if purchase_line else row.get('description_snapshot',''),
                    'unit_snapshot':purchase_line.unit if purchase_line else row.get('unit_snapshot',''),
                    'quantity_ordered_snapshot':purchase_line.quantity if purchase_line else row.get('quantity_ordered_snapshot'),
                    'unit_price_snapshot':purchase_line.unit_price if purchase_line else row.get('unit_price_snapshot'),
                    'quantity_received':row['quantity_received'],'damaged_quantity':row['damaged_quantity'],
                    'missing_quantity':row['missing_quantity'],'remarks':row['remarks']})
            if any(getattr(note, key) != value for key, value in validated_data.items() if key not in {'lines'}) or previous != expected or note.print_snapshot.get('entered', {}) != print_fields:
                error = APIException('This GRN request was already saved with different details. Reload before recording another receipt.')
                error.status_code = 409
                raise error
            return note
        for row in lines:
            purchase_line = row.get('purchase_line')
            if purchase_line:
                line = PurchaseOrderLine.objects.select_for_update().get(pk=purchase_line.pk)
                if line.order_id != order.pk:
                    raise serializers.ValidationError({'lines': 'Every item must belong to the selected PO.'})
                if line.stock_posted:
                    raise serializers.ValidationError({'lines': 'This PO item was already added to Stock by the purchase. A GRN cannot add it again.'})
                stock = raw_materials[line.raw_material_id] if line.raw_material_id else line.stock_item
                description, unit, ordered, price = line.description, line.unit, line.quantity, line.unit_price
                previous = sum((entry.quantity_received for entry in line.goods_received_lines.all()), Decimal(0))
                remaining = line.quantity - previous
            else:
                line = None
                stock = raw_materials[row['raw_material'].pk] if row.get('raw_material') else row.get('stock_item')
                description, unit = row['description_snapshot'], row['unit_snapshot']
                ordered, price = row['quantity_ordered_snapshot'], row['unit_price_snapshot']
                previous, remaining = Decimal(0), row['quantity_ordered_snapshot']
            if not stock:
                raise serializers.ValidationError({'lines': 'Use a PO with linked stock items.'})
            if note.receipt_date < stock.opening_date:
                raise serializers.ValidationError({'receipt_date': 'Receipt precedes the stock item opening date.'})
            if row['quantity_received'] + row['missing_quantity'] > remaining:
                raise serializers.ValidationError({'lines': f'{description}: received plus missing quantity exceeds the outstanding {remaining} {unit}. Reload the PO.'})
            receipt_data = {key:value for key,value in row.items() if key in {'purchase_line','stock_item','raw_material','quantity_received','damaged_quantity','missing_quantity','remarks'}}
            receipt = GoodsReceivedLine.objects.create(note=note, previously_received=previous,
                description_snapshot=description, unit_snapshot=unit, quantity_ordered_snapshot=ordered,
                unit_price_snapshot=price, **receipt_data)
            accepted = receipt.quantity_received - receipt.damaged_quantity
            raw = line.raw_material_id if line else row.get('raw_material').pk if row.get('raw_material') else None
            if raw and accepted > 0:
                RawMovement.objects.create(id=f'grn:{receipt.pk}', material=stock, date=note.receipt_date,
                                           movement_type='IN', quantity=accepted, reference=note.number,
                                           remarks=receipt.remarks, created_by=actor)
        if order:
            order_lines = list(order.lines.prefetch_related('goods_received_lines'))
            received = [line.quantity if line.stock_posted else sum((entry.quantity_received for entry in line.goods_received_lines.all()), Decimal(0)) for line in order_lines]
            order.status = 'received' if all(quantity >= line.quantity for line, quantity in zip(order_lines, received)) else 'partially_received' if any(received) else 'awaiting_receipt'
            order.save(update_fields=['status', 'updated_at'])
        from accounting.integration import purchase_received
        purchase_received(order, actor, note)
        return note


class GoodsReceivedNoteViewSet(DraftRecordViewSet):
    queryset = GoodsReceivedNote.objects.select_related('purchase_order', 'received_by').prefetch_related('lines__purchase_line__stock_item', 'lines__purchase_line__raw_material', 'lines__stock_item', 'lines__raw_material').all()
    serializer_class = GRNSerializer

    def perform_create(self, serializer):
        serializer.save(received_by=self.request.user)

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        response.data['can_create'] = request.user.has_perm('erp.add_goodsreceivednote')
        return response
