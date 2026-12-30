"""Atomic, audited editor for finished-goods master fields and COP inputs."""
import hashlib
import json
from uuid import uuid4
from django.db import transaction, IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import FinishedStockItem, SharedEntry, EntryRevision, Unit
from .finished_stock import item_data
from .finished_cop import shared, product_settings
from .shared_entries import permitted, role, canonical, validate_content


class ItemFields(serializers.Serializer):
    itemDetails = serializers.CharField(source='name', max_length=250)
    category = serializers.CharField(max_length=20)
    subgroup = serializers.CharField(max_length=200, allow_blank=True)
    customer = serializers.CharField(max_length=200, allow_blank=True)
    size = serializers.CharField(max_length=100, allow_blank=True)
    brand = serializers.CharField(max_length=100, allow_blank=True)
    packingSize = serializers.CharField(source='packing_size', max_length=100, allow_blank=True)
    unit = serializers.CharField(max_length=30)
    openingStock = serializers.DecimalField(source='opening_stock', max_digits=20, decimal_places=6, min_value=0, allow_null=True)
    openingDate = serializers.DateField(source='opening_date')
    totalKg = serializers.DecimalField(source='total_kg', max_digits=20, decimal_places=6, min_value=0,
                                       allow_null=True, required=False)


def can_edit(user):
    return permitted(user, {'admin', 'accounts'}, 'change_sharedentry')


def payload(item, settings, user):
    product = item_data(item)
    return {'product': product, 'settings': settings,
            'token': canonical({'product': product, 'settings': settings}),
            'canEditStock': user.is_superuser or role(user) == 'admin'}


def record(key, content, user):
    entry, created = SharedEntry.objects.select_for_update().get_or_create(key=key, defaults={'content':content, 'version':1, 'updated_by':user})
    if not created:
        entry.content = content
        entry.version += 1
        entry.updated_by = user
        entry.save(update_fields=['content', 'version', 'updated_by', 'updated_at'])
    EntryRevision.objects.create(entry=entry, version=entry.version, command_id=uuid4(), content=content, content_hash=canonical(content), actor=user)


class FinishedStockEditor(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def handle_exception(self, exc):
        if isinstance(exc, IntegrityError):
            return Response({'detail':'Another user saved related stock details. Reopen Edit and retry with the latest values.'}, status=409)
        return super().handle_exception(exc)

    def get(self, request, pk):
        if not can_edit(request.user): raise PermissionDenied('Your account cannot edit finished goods.')
        item = get_object_or_404(FinishedStockItem, pk=pk)
        settings = product_settings(item_data(item), shared('finished-cop-settings', {}))
        return Response(payload(item, settings, request.user))

    @transaction.atomic
    def put(self, request, pk):
        if not can_edit(request.user): raise PermissionDenied('Your account cannot edit finished goods.')
        item = get_object_or_404(FinishedStockItem.objects.select_for_update(), pk=pk)
        settings_entry = SharedEntry.objects.select_for_update().filter(pk='finished-cop-settings').first()
        all_settings = dict(settings_entry.content if settings_entry else {})
        previous = payload(item, product_settings(item_data(item), all_settings), request.user)
        if request.data.get('token') != previous['token']:
            return Response({'detail':'This item changed after the popup opened. Close and reopen Edit to load the latest values.'}, status=409)
        form = ItemFields(data=request.data.get('product'))
        form.is_valid(raise_exception=True)
        values = form.validated_data
        changed = {key for key, value in values.items() if getattr(item,key) != value}
        if changed and not previous['canEditStock']:
            raise PermissionDenied('Only an administrator can change stock master fields and opening balances.')
        if values['category'] not in {'carrier-bags','flat-bags','packing'} | set(FinishedStockItem.objects.values_list('category',flat=True)):
            raise serializers.ValidationError('Select an existing finished-goods category.')
        if values['unit'] != item.unit:
            from .finished_stock import wip_movements
            ledger = shared('inventory-ledger', {'movements':[], 'allocations':[], 'dispatches':[]})
            linked = any(row.get('productId') == pk for rows in ledger.values() if isinstance(rows,list) for row in rows)
            from .models import WorkflowOrder, WorkflowJob
            def mentions(value):
                if isinstance(value,dict): return any(k in {'itemId','productId'} and v == pk or mentions(v) for k,v in value.items())
                return isinstance(value,list) and any(mentions(v) for v in value)
            linked = linked or any(mentions(data) for model in (WorkflowOrder,WorkflowJob) for data in model.objects.values_list('data',flat=True))
            if item.opening_stock or item.purchase_lines.exists() or item.direct_grn_lines.exists() or linked or any(row['productId'] == pk for row in wip_movements()):
                raise serializers.ValidationError('This unit is already used by stock or orders. Create a separate variant to use a different unit.')
            if not Unit.objects.filter(code=values['unit'],is_active=True).exists():
                raise serializers.ValidationError('Select an active unit from Masters.')
        if 'opening_date' in changed:
            movement_dates = [row['date'] for row in shared('inventory-ledger', {'movements':[]})['movements'] if row.get('productId') == pk]
            movement_dates += [line.order.order_date.isoformat() for line in item.purchase_lines.filter(stock_posted=True).select_related('order')]
            from .models import GoodsReceivedLine
            movement_dates += [line.note.receipt_date.isoformat() for line in GoodsReceivedLine.objects.filter(
                Q(purchase_line__stock_item=item) | Q(purchase_line__isnull=True, stock_item=item)).select_related('note')]
            from .finished_stock import wip_movements
            movement_dates += [row['date'] for row in wip_movements() if row['productId'] == pk]
            if values['opening_date'] > timezone.localdate() or any(day < values['opening_date'].isoformat() for day in movement_dates):
                raise serializers.ValidationError('Opening date must be on or before existing movements and cannot be in the future.')
        identity_fields = ('name','unit','category','subgroup','customer','size','brand','packing_size')
        normalize = lambda value: ' '.join(value.split()).casefold()
        identity = [normalize(values[key]) for key in identity_fields]
        if changed.intersection(identity_fields):
            if any([normalize(getattr(other,key)) for key in identity_fields] == identity for other in FinishedStockItem.objects.exclude(pk=pk)):
                raise serializers.ValidationError('Another finished-goods variant already has these details.')
            if item.identity_key:
                item.identity_key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        all_settings[pk] = request.data.get('settings')
        validate_content('finished-cop-settings', all_settings, settings_entry.content if settings_entry else {}, request.user)
        for key,value in values.items(): setattr(item,key,value)
        item.save()
        record('finished-cop-settings', all_settings, request.user)
        result = payload(item,all_settings[pk],request.user)
        record('finished-item-' + hashlib.sha256(pk.encode()).hexdigest()[:32], {'before':previous,'after':result}, request.user)
        return Response(result)
