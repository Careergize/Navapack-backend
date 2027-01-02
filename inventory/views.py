from decimal import Decimal, localcontext
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import RawMaterial, RawMovement, ProcurementPlan, ProcurementDelivery, ProcurementPlanRevision


def require(user, permission):
    if not user.is_active or not user.has_perm('inventory.' + permission):
        raise PermissionDenied('Your account does not have permission for this inventory action.')


def material_data(m):
    return {'id': m.pk, 'name': m.name, 'family': m.family, 'category': m.category, 'unit': m.unit,
            'openingStock': None if m.opening_stock is None else float(m.opening_stock), 'openingDate': m.opening_date.isoformat(),
            **({'minLevel': float(m.min_level)} if m.min_level is not None else {})}


def movement_data(m):
    return {'id': m.pk, 'materialId': m.material_id, 'materialName': m.material.name, 'category': m.material.category,
            'unit': m.material.unit, 'date': m.date.isoformat(), 'movementType': m.movement_type, 'quantity': float(m.quantity),
            'reference': m.reference, 'remarks': m.remarks, 'sourceCategory': m.source_category, 'bagCount': m.bag_count,
            'kgPerBag': str(m.kg_per_bag) if m.kg_per_bag is not None else None,
            'costingId': m.costing_snapshot['row']['id'] if m.costing_snapshot else None}


def plan_data(p):
    return {'id': 'planner-' + p.material_id, 'materialId': p.material_id, 'name': p.material.name, 'unit': p.material.unit,
            'stock': None if p.stock_in_store is None else float(p.stock_in_store), 'asOfDate': p.as_of_date.isoformat(),
            'currentStock': None if p.stock_in_store is None else float(p.remaining_stock()),
            'monthly': float(p.monthly), 'days': p.days, 'lead': p.lead, 'comment': p.comment,
            'orderStatus': p.order_status, 'orderedOn': p.ordered_on.isoformat() if p.ordered_on else None,
            'arrivedOn': p.arrived_on.isoformat() if p.arrived_on else None,
            'deliveries': [{'id': str(d.pk), 'supplier': d.supplier, 'date': d.expected_date.isoformat(), 'quantity': float(d.quantity),
                            'purchaseQuantity': float(d.purchase_quantity if d.purchase_quantity is not None else d.quantity),
                            'purchaseUnit': d.purchase_unit or p.material.unit, 'reference': d.reference}
                           for d in p.expected_deliveries.all()], 'version': p.version}


class InventorySnapshot(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        require(request.user, 'view_rawmaterial')
        require(request.user, 'view_rawmovement')
        return Response({'materials': [material_data(m) for m in RawMaterial.objects.all()],
                         'movements': [movement_data(m) for m in RawMovement.objects.select_related('material')],
                         'plans': [plan_data(p) for p in ProcurementPlan.objects.select_related('material').prefetch_related('expected_deliveries')] if request.user.has_perm('inventory.view_procurementplan') else [],
                         'canPost': request.user.has_perm('inventory.add_rawmovement'),
                         'canCreateMaterial': request.user.has_perm('inventory.add_rawmaterial'),
                         'canPlan': request.user.has_perm('inventory.change_procurementplan')})

    def post(self, request):
        require(request.user, 'add_rawmaterial')
        serializer = RawMaterialInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        key = f"raw-{values.pop('requestId')}"
        with transaction.atomic():
            previous = RawMaterial.objects.filter(pk=key).first()
            if previous:
                if any(getattr(previous, field) != value for field, value in values.items()):
                    raise serializers.ValidationError('This creation request was already saved with different details.')
                return Response(material_data(previous))
            if RawMaterial.objects.filter(name__iexact=values['name'], family__iexact=values['family'],
                                          category=values['category'], unit__iexact=values['unit']).exists():
                raise serializers.ValidationError('This raw material already exists. Select it by name and family.')
            material, created = RawMaterial.objects.get_or_create(pk=key, defaults={**values, 'opening_stock': Decimal(0)})
            if not created and any(getattr(material, field) != value for field, value in values.items()):
                raise serializers.ValidationError('This creation request was already saved with different details.')
            return Response(material_data(material), status=201 if created else 200)


class RawMaterialInput(serializers.Serializer):
    requestId = serializers.UUIDField()
    name = serializers.CharField(max_length=250)
    family = serializers.CharField(max_length=200)
    category = serializers.ChoiceField(choices=RawMaterial._meta.get_field('category').choices)
    unit = serializers.CharField(max_length=30)
    opening_date = serializers.DateField()

    def validate_opening_date(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError('Opening date cannot be in the future.')
        return value


class ProcurementSnapshot(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        require(request.user, 'view_procurementplan')
        materials = RawMaterial.objects.annotate(
            total_in=Sum('movements__quantity', filter=Q(movements__movement_type='IN')),
            total_out=Sum('movements__quantity', filter=Q(movements__movement_type='OUT')))
        choices = [{**material_data(m), 'currentStock': None if m.opening_stock is None else float(
            m.opening_stock + (m.total_in or 0) - (m.total_out or 0))} for m in materials]
        return Response({'materials': choices,
                         'plans': [plan_data(p) for p in ProcurementPlan.objects.select_related('material').prefetch_related('expected_deliveries')],
                         'canPlan': request.user.has_perm('inventory.change_procurementplan')})


class MovementInput(serializers.Serializer):
    bagCount = serializers.IntegerField(min_value=1, max_value=2147483647, required=False, allow_null=True)
    kgPerBag = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'), required=False, allow_null=True)
    sourceCategory = serializers.ChoiceField(choices=['LOCAL', 'IMPORTED'], required=False, allow_null=True)
    costingId = serializers.CharField(max_length=100, required=False)
    id = serializers.UUIDField()
    materialId = serializers.CharField(max_length=100)
    unit = serializers.CharField(max_length=30)
    date = serializers.DateField()
    movementType = serializers.ChoiceField(choices=['IN', 'OUT'])
    quantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'))
    reference = serializers.CharField(max_length=250, allow_blank=True, default='')
    remarks = serializers.CharField(max_length=5000, allow_blank=True, default='')


class RawMovementCreate(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        require(request.user, 'add_rawmovement')
        s = MovementInput(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        with transaction.atomic():
            # Serialize all issues/receipts for this exact grade, including first writes.
            material = get_object_or_404(RawMaterial.objects.select_for_update(), pk=v['materialId'])
            if v['unit'] != material.unit or v['date'] < material.opening_date or v['date'] > timezone.localdate():
                raise serializers.ValidationError('Use the exact material unit and a date between its opening date and today.')
            fields = {'material_id': material.pk, 'date': v['date'], 'movement_type': v['movementType'],
                      'quantity': v['quantity'], 'reference': v['reference'], 'remarks': v['remarks'],
                      'source_category': v.get('sourceCategory'), 'bag_count': v.get('bagCount'), 'kg_per_bag': v.get('kgPerBag')}
            bags, weight = fields['bag_count'], fields['kg_per_bag']
            if bags is not None or weight is not None:
                if bags is None or weight is None or material.unit.strip().lower() != 'kg':
                    raise serializers.ValidationError('Bag movements require a kg material, bag count and kg per bag.')
                with localcontext() as context:
                    context.prec = 64
                    total = bags * weight
                if total > Decimal('99999999999999.999999') or v['quantity'] != total:
                    raise serializers.ValidationError('Movement quantity must equal bags multiplied by kg per bag.')
            if v['movementType'] != 'IN' and v.get('sourceCategory'):
                raise serializers.ValidationError({'sourceCategory': 'Source category applies only to Stock IN.'})
            previous = RawMovement.objects.filter(pk=str(v['id'])).first()
            if previous:
                saved_costing_id = previous.costing_snapshot['row']['id'] if previous.costing_snapshot else None
                if saved_costing_id != v.get('costingId') or any(getattr(previous, k) != value for k, value in fields.items()):
                    return Response({'detail': 'This request ID was already used for another entry.'}, status=409)
                return Response(movement_data(previous))
            if v['movementType'] == 'OUT':
                if material.opening_stock is None:
                    raise serializers.ValidationError('Opening stock is unknown; confirm the opening balance before issuing material.')
                totals = {row['movement_type']: row['total'] for row in material.movements.values('movement_type').annotate(total=Sum('quantity'))}
                available = material.opening_stock + totals.get('IN', 0) - totals.get('OUT', 0)
                if v['quantity'] > available:
                    raise serializers.ValidationError('Consumption exceeds the remaining stock. Reload the store before retrying.')
            if costing_id := v.get('costingId'):
                from erp.models import SharedEntry
                from erp.shared_entries import SCOPES, permitted
                keys = {'IMPORTED': ('import-prices', 'import-price-settings'), 'LOCAL': ('rm-prices', 'rm-price-settings')}
                if v['movementType'] != 'IN' or fields['source_category'] not in keys:
                    raise serializers.ValidationError('Choose a matching costing source for Stock IN.')
                key, defaults_key = keys[fields['source_category']]
                if not permitted(request.user, SCOPES[key][0]):
                    raise PermissionDenied('Your account cannot use these costing records.')
                records = SharedEntry.objects.in_bulk([key, defaults_key])
                materials = records[key].content if key in records else []
                row = next((row for row in materials if row['id'] == costing_id), None)
                if row is None:
                    raise serializers.ValidationError('This costing record is unavailable for the selected source.')
                fields['costing_snapshot'] = {
                    'row': row,
                    'legacySettings': records[defaults_key].content if defaults_key in records else None,
                }
            movement = RawMovement.objects.create(id=str(v['id']), created_by=request.user, **fields)
            return Response(movement_data(movement), status=201)


class DeliveryInput(serializers.Serializer):
    id = serializers.UUIDField()
    supplier = serializers.CharField(max_length=250)
    date = serializers.DateField()
    quantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'))
    purchaseQuantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'), required=False)
    purchaseUnit = serializers.CharField(max_length=30, required=False)
    reference = serializers.CharField(max_length=150, allow_blank=True, required=False, default='')


class PlanInput(serializers.Serializer):
    expected_version = serializers.IntegerField(min_value=0)
    stock = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=0, allow_null=True, required=False)
    asOfDate = serializers.DateField(required=False)
    monthly = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=0)
    days = serializers.IntegerField(min_value=1, max_value=31)
    lead = serializers.IntegerField(min_value=0, max_value=3650)
    orderStatus = serializers.ChoiceField(choices=ProcurementPlan.OrderStatus.choices, required=False)
    orderedOn = serializers.DateField(required=False, allow_null=True)
    arrivedOn = serializers.DateField(required=False, allow_null=True)
    comment = serializers.CharField(max_length=5000, allow_blank=True)
    deliveries = DeliveryInput(many=True, max_length=100)

    def validate_asOfDate(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError('Stock date cannot be in the future.')
        return value

    def validate_deliveries(self, rows):
        if len({r['id'] for r in rows}) != len(rows):
            raise serializers.ValidationError('Delivery IDs must be unique.')
        return rows


class ProcurementPlanSave(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def put(self, request, material_id):
        require(request.user, 'change_procurementplan')
        s = PlanInput(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        with transaction.atomic():
            material = get_object_or_404(RawMaterial.objects.select_for_update(), pk=material_id)
            plan = ProcurementPlan.objects.filter(material=material).first()
            deliveries = []
            for delivery in v['deliveries']:
                purchase_unit = delivery.get('purchaseUnit', material.unit)
                purchase_quantity = delivery.get('purchaseQuantity', delivery['quantity'])
                factor = Decimal(1000) if material.unit.lower() == 'kg' and purchase_unit == 'MT' else Decimal(1)
                if purchase_unit not in ([material.unit, 'MT'] if material.unit.lower() == 'kg' else [material.unit]):
                    raise serializers.ValidationError({'deliveries': 'Purchase unit must match the material unit or use MT for a kg material.'})
                if (purchase_quantity * factor).quantize(Decimal('0.000001')) != delivery['quantity']:
                    raise serializers.ValidationError({'deliveries': 'Purchase quantity and unit must match the planned quantity in the material stock unit.'})
                deliveries.append({'id': str(delivery['id']), 'supplier': delivery['supplier'],
                                   'date': delivery['date'].isoformat(), 'quantity': float(delivery['quantity']),
                                   'purchaseQuantity': float(purchase_quantity), 'purchaseUnit': purchase_unit,
                                   'reference': delivery['reference']})
            deliveries.sort(key=lambda d: (d['date'], d['id']))
            fields = {k: v[k] for k in ['monthly', 'days', 'lead', 'comment']}
            fields['stock_in_store'] = v.get('stock', plan.stock_in_store if plan else None)
            fields['as_of_date'] = v.get('asOfDate', plan.as_of_date if plan else timezone.localdate())
            fields['order_status'] = v.get('orderStatus', plan.order_status if plan else ProcurementPlan.OrderStatus.AUTOMATIC)
            fields['ordered_on'] = v.get('orderedOn', plan.ordered_on if plan else None)
            fields['arrived_on'] = v.get('arrivedOn', plan.arrived_on if plan else None)
            status, ordered, arrived = fields['order_status'], fields['ordered_on'], fields['arrived_on']
            if status == 'automatic' and (ordered or arrived):
                raise serializers.ValidationError('Automatic status cannot have order or arrival dates.')
            if status == 'ordered' and (not ordered or arrived):
                raise serializers.ValidationError('Ordered status requires an order date and no arrival date.')
            if status == 'arrived' and not arrived:
                raise serializers.ValidationError('Arrived status requires an arrival date.')
            if any(d and d > timezone.localdate() for d in (ordered, arrived)) or (ordered and arrived and arrived < ordered):
                raise serializers.ValidationError('Order and arrival dates must be valid past or current dates, with arrival on or after the order.')
            # Identical retry succeeds even if its expected version is now stale.
            if plan and all(getattr(plan, k) == value for k, value in fields.items()) and plan_data(plan)['deliveries'] == deliveries:
                return Response(plan_data(plan))
            if v['expected_version'] != (plan.version if plan else 0):
                return Response({'detail': 'Another session changed this plan. Reload before saving.'}, status=409)
            delivery_ids = [d['id'] for d in v['deliveries']]
            if ProcurementDelivery.objects.filter(pk__in=delivery_ids).exclude(plan_id=material.pk).exists():
                return Response({'detail': 'A delivery belongs to another material plan. Add a new delivery instead.'}, status=409)
            if plan:
                for k, value in fields.items():
                    setattr(plan, k, value)
                plan.version += 1
                plan.updated_by = request.user
                plan.save()
            else:
                plan = ProcurementPlan.objects.create(material=material, updated_by=request.user, **fields)
            plan.expected_deliveries.exclude(pk__in=delivery_ids).delete()
            for delivery in v['deliveries']:
                row, created = ProcurementDelivery.objects.get_or_create(pk=delivery['id'], defaults={
                    'plan': plan, 'supplier': delivery['supplier'], 'expected_date': delivery['date'], 'quantity': delivery['quantity'],
                    'purchase_quantity': delivery.get('purchaseQuantity', delivery['quantity']),
                    'purchase_unit': delivery.get('purchaseUnit', material.unit), 'reference': delivery['reference'],
                    'created_by': request.user, 'updated_by': request.user})
                if not created:
                    row.supplier = delivery['supplier']
                    row.expected_date = delivery['date']
                    row.quantity = delivery['quantity']
                    row.purchase_quantity = delivery.get('purchaseQuantity', delivery['quantity'])
                    row.purchase_unit = delivery.get('purchaseUnit', material.unit)
                    row.reference = delivery['reference']
                    row.updated_by = request.user
                    row.save(update_fields=['supplier', 'expected_date', 'quantity', 'purchase_quantity', 'purchase_unit', 'reference', 'updated_by', 'updated_at'])
            ProcurementPlanRevision.objects.create(plan=plan, version=plan.version, snapshot=plan_data(plan), changed_by=request.user)
            return Response(plan_data(plan))
