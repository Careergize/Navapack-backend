from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied
from .models import GoodsReceivedNote, GoodsReceivedLine, PurchaseOrder, PurchaseOrderLine
from .views import DraftRecordViewSet
from .finished_stock import item_label
from quotations.from_order import COMPANY
from inventory.models import RawMaterial, RawMovement


class GRNLineSerializer(serializers.ModelSerializer):
    stock_label = serializers.SerializerMethodField()
    description = serializers.CharField(source='purchase_line.description', read_only=True)
    unit = serializers.CharField(source='purchase_line.unit', read_only=True)
    quantity_ordered = serializers.DecimalField(source='purchase_line.quantity', max_digits=14, decimal_places=3, read_only=True)
    quantity_accepted = serializers.SerializerMethodField()

    class Meta:
        model = GoodsReceivedLine
        fields = ('id', 'purchase_line', 'description', 'unit', 'quantity_ordered', 'previously_received',
                  'quantity_received', 'damaged_quantity', 'missing_quantity', 'quantity_accepted', 'remarks', 'stock_label')
        read_only_fields = ('id', 'previously_received')

    def get_quantity_accepted(self, line):
        return str(line.quantity_received - line.damaged_quantity)

    def get_stock_label(self, line):
        if line.purchase_line.raw_material_id:
            return str(line.purchase_line.raw_material)
        return item_label(line.purchase_line.stock_item)

    def validate(self, attrs):
        if attrs.get('damaged_quantity', 0) > attrs['quantity_received']:
            raise serializers.ValidationError('Damaged quantity cannot exceed received quantity.')
        if attrs['quantity_received'] + attrs.get('missing_quantity', 0) <= 0:
            raise serializers.ValidationError('Enter received goods or a missing quantity for this item.')
        attrs.setdefault('damaged_quantity', Decimal(0))
        attrs.setdefault('missing_quantity', Decimal(0))
        attrs.setdefault('remarks', '')
        return attrs


class GRNPrintFields(serializers.Serializer):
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
    po_number = serializers.CharField(source='purchase_order.number', read_only=True)
    print_fields = GRNPrintFields(required=False, write_only=True)
    print_details = serializers.SerializerMethodField()

    def get_print_details(self, note):
        order = note.purchase_order
        result = {
            'company': {key: COMPANY[key] for key in ('legalName', 'address', 'tin', 'email', 'telephone')},
            'supplier_address': order.supplier_address, 'supplier_contact': order.supplier_contact,
            'currency': order.currency, 'reference': order.supplier_reference or order.number,
            'reference_date': order.order_date.isoformat(),
            'consignee_name': COMPANY['legalName'], 'consignee_address': order.delivery_address or COMPANY['address'],
            'consignee_tax_id': COMPANY['tin'], 'consignee_contact': COMPANY['email'],
        }
        result.update(note.print_snapshot)
        rates = result.get('rates', {})
        lines = []
        for row in note.lines.all():
            rate = Decimal(rates.get(str(row.purchase_line_id), str(row.purchase_line.unit_price)))
            amount = (row.quantity_received * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            lines.append({'rate': str(rate), 'amount': str(amount)})
        return {**result, 'lines': lines, 'total': str(sum((Decimal(row['amount']) for row in lines), Decimal('0')))}

    class Meta:
        model = GoodsReceivedNote
        fields = ('id', 'number', 'request_id', 'purchase_order', 'po_number', 'receipt_date',
                  'supplier_name', 'received_by', 'receiver_name', 'authorized_person', 'notes',
                  'lines', 'print_fields', 'print_details', 'created_at', 'updated_at')
        read_only_fields = ('number', 'supplier_name', 'received_by', 'receiver_name', 'created_at', 'updated_at')

    def validate(self, attrs):
        attrs.setdefault('authorized_person', '')
        attrs.setdefault('notes', '')
        if attrs['receipt_date'] > timezone.localdate():
            raise serializers.ValidationError({'receipt_date': 'Receipt date cannot be in the future.'})
        if attrs['receipt_date'] < attrs['purchase_order'].order_date:
            raise serializers.ValidationError({'receipt_date': 'Receipt date cannot precede the PO date.'})
        ids = [row['purchase_line'].pk for row in attrs['lines']]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError({'lines': 'Enter each PO line only once per GRN.'})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        lines = sorted(validated_data.pop('lines'), key=lambda row: row['purchase_line'].pk)
        order = PurchaseOrder.objects.select_for_update().get(pk=validated_data['purchase_order'].pk)
        print_fields = validated_data.pop('print_fields', {})
        if 'reference_date' in print_fields and print_fields['reference_date'] is not None:
            print_fields['reference_date'] = print_fields['reference_date'].isoformat()
        actor = validated_data['received_by']
        raw_ids = {row['purchase_line'].raw_material_id for row in lines if row['purchase_line'].raw_material_id}
        if raw_ids and not actor.has_perm('inventory.add_rawmovement'):
            raise PermissionDenied('Raw Material Stock IN permission is required to receive these PO lines.')
        raw_materials = {material.pk: material for material in RawMaterial.objects.select_for_update().filter(pk__in=raw_ids).order_by('pk')}
        print_snapshot = {
            'company': {key: COMPANY[key] for key in ('legalName', 'address', 'tin', 'email', 'telephone')},
            'supplier_address': order.supplier_address, 'supplier_contact': order.supplier_contact,
            'currency': order.currency, 'reference': order.supplier_reference or order.number,
            'reference_date': order.order_date.isoformat(),
            'consignee_name': COMPANY['legalName'], 'consignee_address': order.delivery_address or COMPANY['address'],
            'consignee_tax_id': COMPANY['tin'], 'consignee_contact': COMPANY['email'],
            **print_fields,
            'entered': print_fields,
            'rates': {str(row['purchase_line'].pk): str(row['purchase_line'].unit_price) for row in lines},
        }
        note, created = GoodsReceivedNote.objects.get_or_create(request_id=validated_data['request_id'], defaults={
            **validated_data, 'print_snapshot': print_snapshot, 'supplier_name': order.supplier_name,
            'receiver_name': (actor.get_full_name() or actor.username)[:200]})
        if not created:
            previous = [{key: getattr(row, key) for key in ('purchase_line', 'quantity_received', 'damaged_quantity', 'missing_quantity', 'remarks')}
                        for row in note.lines.select_related('purchase_line').order_by('purchase_line_id')]
            if any(getattr(note, key) != value for key, value in validated_data.items()) or previous != lines or note.print_snapshot.get('entered', {}) != print_fields:
                error = APIException('This GRN request was already saved with different details. Reload before recording another receipt.')
                error.status_code = 409
                raise error
            return note
        for row in lines:
            line = PurchaseOrderLine.objects.select_for_update().get(pk=row['purchase_line'].pk)
            if line.order_id != order.pk:
                raise serializers.ValidationError({'lines': 'Every item must belong to the selected PO.'})
            if line.stock_posted:
                raise serializers.ValidationError({'lines': 'This PO item was already added to Stock by the purchase. A GRN cannot add it again.'})
            stock = raw_materials[line.raw_material_id] if line.raw_material_id else line.stock_item
            if not stock:
                raise serializers.ValidationError({'lines': 'Use a PO with linked stock items.'})
            if note.receipt_date < stock.opening_date:
                raise serializers.ValidationError({'receipt_date': 'Receipt precedes the stock item opening date.'})
            previous = sum((entry.quantity_received for entry in line.goods_received_lines.all()), Decimal(0))
            remaining = line.quantity - previous
            if row['quantity_received'] + row['missing_quantity'] > remaining:
                raise serializers.ValidationError({'lines': f'{line.description}: received plus missing quantity exceeds the outstanding {remaining} {line.unit}. Reload the PO.'})
            receipt = GoodsReceivedLine.objects.create(note=note, previously_received=previous, **row)
            accepted = receipt.quantity_received - receipt.damaged_quantity
            if line.raw_material_id and accepted > 0:
                RawMovement.objects.create(id=f'grn:{receipt.pk}', material=stock, date=note.receipt_date,
                                           movement_type='IN', quantity=accepted, reference=note.number,
                                           remarks=receipt.remarks, created_by=actor)
        order_lines = list(order.lines.prefetch_related('goods_received_lines'))
        received = [line.quantity if line.stock_posted else sum((entry.quantity_received for entry in line.goods_received_lines.all()), Decimal(0)) for line in order_lines]
        order.status = 'received' if all(quantity >= line.quantity for line, quantity in zip(order_lines, received)) else 'partially_received' if any(received) else 'awaiting_receipt'
        order.save(update_fields=['status', 'updated_at'])
        from accounting.integration import purchase_received
        purchase_received(order, actor, note)
        return note


class GoodsReceivedNoteViewSet(DraftRecordViewSet):
    queryset = GoodsReceivedNote.objects.select_related('purchase_order', 'received_by').prefetch_related('lines__purchase_line__stock_item', 'lines__purchase_line__raw_material').all()
    serializer_class = GRNSerializer

    def perform_create(self, serializer):
        serializer.save(received_by=self.request.user)

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        response.data['can_create'] = request.user.has_perm('erp.add_goodsreceivednote')
        return response
