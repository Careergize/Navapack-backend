"""Monthly WIP valuations. Each group/month is an independent snapshot."""
from decimal import Decimal, localcontext

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied, NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import WipMonthlySnapshot
from .shared_entries import permitted


def amount(value):
    return serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0')).run_validation(value)


class SnapshotInput(serializers.Serializer):
    asOf = serializers.DateField()
    group = serializers.ChoiceField(choices=['Virgin', 'Reprocessed'])
    unit = serializers.CharField(max_length=30)
    version = serializers.IntegerField(min_value=0)
    details = serializers.ListField(child=serializers.DictField(), max_length=1000, allow_empty=False)
    rates = serializers.DictField()
    costing = serializers.DictField(required=False)

    def validate(self, attrs):
        rates = attrs['rates']
        if not rates or len(rates) > 100 or any(not key.strip() or len(key) > 100 for key in rates):
            raise serializers.ValidationError({'rates': 'Enter valid category names and rates.'})
        normalized_rates = {}
        for key, value in rates.items():
            normalized_rates[key] = None if value in ('', None) else str(amount(value))
        costing = attrs.get('costing', {})
        if not set(costing) <= set(rates):
            raise serializers.ValidationError({'costing': 'Costing categories must match quantity categories.'})
        fields = {'sellingPrice', 'vatPercent', 'ledPercent', 'marginPercent', 'lessBMOH', 'printing', 'extruder'}
        clean_costing = {}
        for category, values in costing.items():
            if not isinstance(values, dict) or not set(values) <= fields:
                raise serializers.ValidationError({'costing': 'Enter valid costing fields.'})
            clean_costing[category] = {key: None if value in ('', None) else str(amount(value))
                                       for key, value in values.items()}
        if 'costing' in attrs:
            attrs['costing'] = clean_costing
        details = []
        used = set()
        for row in attrs['details']:
            size, customer = row.get('size', ''), row.get('customer', '')
            if not isinstance(size, str) or not isinstance(customer, str) or len(size) > 200 or len(customer) > 200:
                raise serializers.ValidationError('Size and customer must be text up to 200 characters.')
            quantities = row.get('quantities', {})
            if not isinstance(quantities, dict) or not set(quantities) <= set(rates):
                raise serializers.ValidationError('Every quantity must have a matching category.')
            clean = {}
            for key, value in quantities.items():
                if value in ('', None):
                    continue
                number = amount(value)
                if number and normalized_rates[key] is None:
                    raise serializers.ValidationError({'rates': f'Enter COP for {key}.'})
                clean[key] = str(number)
                used.add(key)
            details.append({'size': size.strip(), 'customer': customer.strip(), 'quantities': clean})
        attrs['details'], attrs['rates'] = details, normalized_rates
        return attrs


def snapshot_data(row):
    with localcontext() as ctx:
        ctx.prec = 50
        summary = []
        for category, rate in row.rates.items():
            qty = sum((Decimal(detail['quantities'].get(category, '0')) for detail in row.details), Decimal(0))
            total = qty * Decimal(rate) if rate is not None else (Decimal(0) if not qty else None)
            summary.append({'category': category, 'quantity': str(qty), 'cop': rate,
                            'total': str(total) if total is not None else None})
        total_qty = sum((Decimal(line['quantity']) for line in summary), Decimal(0))
        total_value = sum((Decimal(line['total']) for line in summary if line['total'] is not None), Decimal(0))
        cost_summary = []
        for line in summary:
            values = row.costing.get(line['category'])
            if not values or values.get('sellingPrice') is None:
                continue
            def number(key):
                return Decimal(values.get(key) or '0')
            after_vat = number('sellingPrice') / (1 + number('vatPercent') / 100)
            after_led = after_vat / (1 + number('ledPercent') / 100)
            margin = after_led / (1 + number('marginPercent') / 100)
            cop_wip = margin + number('extruder') - number('lessBMOH') - number('printing')
            cost_summary.append({'category': line['category'], 'afterVat': str(after_vat),
                'afterLed': str(after_led), 'marginPrice': str(margin), 'copWip': str(cop_wip),
                'total': str(cop_wip * Decimal(line['quantity']))})
    return {'id': row.pk, 'month': row.month.isoformat()[:7], 'asOf': row.as_of.isoformat(),
            'group': row.material_group, 'unit': row.unit, 'version': row.version,
            'details': row.details, 'rates': row.rates, 'summary': summary,
            'costing': row.costing, 'costSummary': cost_summary,
            'deletedAt': row.deleted_at.isoformat() if row.deleted_at else None,
            'totalQuantity': str(total_qty), 'totalValue': str(total_value),
            'updatedAt': row.updated_at.isoformat()}


class WipMonthly(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def check_access(self, request, write=False):
        capability = 'change_sharedentry' if write else 'view_sharedentry'
        if not permitted(request.user, {'admin'}, capability):
            raise PermissionDenied('Monthly WIP access is required.')

    def get(self, request, pk=None):
        self.check_access(request)
        if pk is not None:
            row = WipMonthlySnapshot.objects.filter(pk=pk, deleted_at__isnull=True).first()
            if not row:
                raise NotFound()
            return Response(snapshot_data(row))
        deleted = request.query_params.get('deleted') == 'true'
        return Response([snapshot_data(row) for row in WipMonthlySnapshot.objects.filter(deleted_at__isnull=not deleted)])

    def post(self, request):
        return self.save_snapshot(request)

    def put(self, request, pk):
        return self.save_snapshot(request, pk)

    @transaction.atomic
    def save_snapshot(self, request, pk=None):
        self.check_access(request, write=True)
        serializer = SnapshotInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        month = data['asOf'].replace(day=1)
        if pk is None:
            if data['version'] != 0:
                return Response({'detail': 'Reload the monthly snapshots before saving.'}, status=409)
            if WipMonthlySnapshot.objects.filter(month=month, material_group=data['group']).exists():
                return Response({'detail': 'This month and group already exist. Open the saved entry or restore it from Deleted entries.'}, status=409)
            try:
                with transaction.atomic():
                    row = WipMonthlySnapshot.objects.create(month=month, material_group=data['group'],
                        as_of=data['asOf'], unit=data['unit'], details=data['details'], rates=data['rates'],
                        costing=data.get('costing', {}), updated_by=request.user)
            except IntegrityError:
                return Response({'detail': 'This month and group already exist. Reload before saving.'}, status=409)
        else:
            row = WipMonthlySnapshot.objects.select_for_update().filter(pk=pk, deleted_at__isnull=True).first()
            if not row:
                raise NotFound()
            if row.version != data['version']:
                return Response({'detail': 'This snapshot changed. Reload before editing.'}, status=409)
            if row.month != month or row.material_group != data['group']:
                raise serializers.ValidationError('The saved month and group cannot be changed.')
            row.as_of, row.unit, row.details, row.rates = data['asOf'], data['unit'], data['details'], data['rates']
            row.costing = data.get('costing', row.costing)
            row.version += 1
            row.updated_by = request.user
            row.save()
        return Response(snapshot_data(row), status=201 if pk is None else 200)

    @transaction.atomic
    def delete(self, request, pk):
        self.check_access(request, write=True)
        version = serializers.IntegerField(min_value=1).run_validation(request.query_params.get('version'))
        row = WipMonthlySnapshot.objects.select_for_update().filter(pk=pk, deleted_at__isnull=True).first()
        if not row:
            raise NotFound()
        if row.version != version:
            return Response({'detail': 'This WIP entry changed. Reload before deleting.'}, status=409)
        row.deleted_at, row.deleted_by = timezone.now(), request.user
        row.version += 1
        row.updated_by = request.user
        row.save()
        return Response(snapshot_data(row))


class WipMonthlyRestore(WipMonthly):
    http_method_names = ['post', 'options']

    @transaction.atomic
    def post(self, request, pk):
        self.check_access(request, write=True)
        version = serializers.IntegerField(min_value=1).run_validation(request.data.get('version'))
        row = WipMonthlySnapshot.objects.select_for_update().filter(pk=pk, deleted_at__isnull=False).first()
        if not row:
            raise NotFound()
        if row.version != version:
            return Response({'detail': 'This WIP entry changed. Reload before restoring.'}, status=409)
        row.deleted_at, row.deleted_by = None, None
        row.version += 1
        row.updated_by = request.user
        row.save()
        return Response(snapshot_data(row))


class WipMonthlyCapabilities(WipMonthly):
    http_method_names = ['get', 'head', 'options']

    def get(self, request):
        self.check_access(request)
        return Response({'costing': True, 'deletion': True})
