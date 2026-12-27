from decimal import Decimal
from django.utils import timezone
from rest_framework import serializers, permissions
from rest_framework.response import Response
from rest_framework.views import APIView
from .machine_models import MachineProductionEntry, DailyRollSequence
from erp.models import ProductionMachine, ProductionProcess
from erp.production_workflow import allowed
from erp.machine_departments import saved_departments, department_for_machine, validate_machine_department
from .views import require


class MachineEntrySerializer(serializers.ModelSerializer):
    id = serializers.UUIDField()
    shift = serializers.ChoiceField(choices=['Day', 'Night'], allow_blank=True, required=False, default='')
    waste_kg = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal('0'), required=True)
    date = serializers.DateField(required=False)
    machine = serializers.CharField(read_only=True)
    department = serializers.CharField(read_only=True)
    department_master_id = serializers.CharField(max_length=150, required=False, allow_blank=True)
    machine_record = serializers.PrimaryKeyRelatedField(queryset=ProductionMachine.objects.all(), required=False, allow_null=True, default=None)
    remarks = serializers.CharField(max_length=5000, allow_blank=True, required=False)
    output_weights_kg = serializers.ListField(child=serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal('0.001')), max_length=500, allow_empty=True, required=False, default=list)
    elapsed_minutes = serializers.SerializerMethodField()
    running_minutes = serializers.SerializerMethodField()
    output_kg = serializers.SerializerMethodField()
    waste_percent = serializers.SerializerMethodField()

    class Meta:
        model = MachineProductionEntry
        exclude = ['created_by']
        read_only_fields = ['created_at', 'roll_number', 'roll_sequence']
        # Date defaults during validation; roll sequence uniqueness is enforced by
        # the allocator and database, not by DRF's required-together validator.
        validators = []

    def get_elapsed_minutes(self, obj):
        if obj.start_time is None or obj.end_time is None:
            return None
        return (obj.end_time.hour * 60 + obj.end_time.minute - obj.start_time.hour * 60 - obj.start_time.minute) + (1440 if obj.overnight else 0)

    def get_running_minutes(self, obj):
        elapsed = self.get_elapsed_minutes(obj)
        return elapsed - obj.idle_minutes if elapsed is not None and obj.idle_minutes is not None else None

    def get_output_kg(self, obj):
        if not obj.output_weights_kg:
            return None
        return str(sum((Decimal(str(w)) for w in obj.output_weights_kg), Decimal(0)))

    def get_waste_percent(self, obj):
        if not obj.output_weights_kg:
            return None
        total = Decimal(self.get_output_kg(obj)) + obj.waste_kg
        return str(round(obj.waste_kg / total * 100, 2)) if total else '0'

    def validate(self, attrs):
        machine = attrs.get('machine_record')
        if machine and not machine.data.get('active', True) and not MachineProductionEntry.objects.filter(pk=attrs['id'], machine_record=machine).exists():
            raise serializers.ValidationError({'machine_record': 'Select an active machine.'})
        # Keep the historical label even if the machine is later renamed.
        previous = MachineProductionEntry.objects.filter(pk=attrs['id']).first()
        attrs['machine'] = (previous.machine if previous and previous.machine_record_id == machine.pk else machine.name) if machine else ''
        department = department_for_machine(machine.data) if machine else {'department': '', 'departmentId': ''}
        if not machine and attrs.get('department_master_id'):
            matches = [row for row in saved_departments() if str(row['id']) == attrs['department_master_id']]
            if not matches:
                raise serializers.ValidationError({'department_master_id': 'Select an existing department.'})
            department = {'department': str(matches[0]['name']).strip(), 'departmentId': str(matches[0]['id'])}
        attrs['department'] = previous.department if previous else department['department']
        attrs['department_master_id'] = previous.department_master_id if previous else department['departmentId']
        attrs.setdefault('date', previous.date if previous else timezone.localdate())
        if not previous and machine and attrs.get('process') and machine.data.get('processIds'):
            names = ProductionProcess.objects.filter(pk__in=machine.data['processIds']).values_list('name', flat=True)
            if attrs['process'] not in names:
                raise serializers.ValidationError({'process': 'Select a supported process for this machine.'})
        if attrs['date'] > timezone.localdate():
            raise serializers.ValidationError({'date': 'Future production dates are not allowed.'})
        start, end = attrs.get('start_time'), attrs.get('end_time')
        if start is not None and end is not None:
            elapsed = end.hour * 60 + end.minute - start.hour * 60 - start.minute + (1440 if attrs.get('overnight', False) else 0)
            if not 0 < elapsed <= 1440:
                raise serializers.ValidationError('Use a valid duration up to 24 hours; select overnight when the shift crosses midnight.')
            if attrs.get('idle_minutes') is not None and attrs['idle_minutes'] > elapsed:
                raise serializers.ValidationError({'idle_minutes': 'Idle time cannot exceed shift duration.'})
        if attrs.get('roll_weight_kg') is not None and attrs['roll_weight_kg'] <= 0:
            raise serializers.ValidationError({'roll_weight_kg': 'Roll weight must be positive when provided.'})
        if attrs.get('pieces_per_packet') is not None and attrs['pieces_per_packet'] < 1:
            raise serializers.ValidationError({'pieces_per_packet': 'Enter a positive whole number.'})
        # JSON stores exact decimal strings, not binary floating point values.
        attrs['output_weights_kg'] = [str(w) for w in attrs['output_weights_kg']]
        return attrs


class MachineProductionEntries(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        require(request.user, 'view_machineproductionentry')
        entries = MachineProductionEntry.objects.all()
        dates = {}
        for key in ('date_from', 'date_to'):
            if request.query_params.get(key):
                value = serializers.DateField().run_validation(request.query_params[key])
                dates[key] = value
                entries = entries.filter(**{'date__gte' if key == 'date_from' else 'date__lte': value})
        if dates.get('date_from') and dates.get('date_to') and dates['date_from'] > dates['date_to']:
            raise serializers.ValidationError({'date_to': 'End date must be on or after the start date.'})
        if request.query_params.get('machine'):
            entries = entries.filter(machine__icontains=request.query_params['machine'])
        if request.query_params.get('machine_record'):
            machine_id = serializers.IntegerField(min_value=1).run_validation(request.query_params['machine_record'])
            entries = entries.filter(machine_record_id=machine_id)
        from erp.models import FinishedStockItem
        from erp.finished_stock import item_label
        return Response({'stockItems': [{'id': str(item.pk), 'label': item_label(item)[:250]} for item in FinishedStockItem.objects.all()],
                         'entries': MachineEntrySerializer(entries, many=True).data,
                         'canPost': request.user.has_perm('inventory.add_machineproductionentry')})

    def post(self, request):
        require(request.user, 'add_machineproductionentry')
        serializer = MachineEntrySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        from django.db import transaction
        with transaction.atomic():
            production_date = serializer.validated_data['date']
            # A persistent counter serializes concurrent saves, including a day's first roll.
            DailyRollSequence.objects.get_or_create(date=production_date)
            counter = DailyRollSequence.objects.select_for_update().get(date=production_date)
            previous = MachineProductionEntry.objects.filter(pk=serializer.validated_data['id']).first()
            if previous:
                if any(getattr(previous, key) != value for key, value in serializer.validated_data.items()):
                    return Response({'detail': 'Request ID already belongs to a different production record.'}, status=409)
                return Response(MachineEntrySerializer(previous).data)
            while True:
                counter.last_number += 1
                roll_number = f'ROLL-{production_date:%Y%m%d}-{counter.last_number:04d}'
                if not MachineProductionEntry.objects.filter(roll_number=roll_number).exists():
                    break
            counter.save(update_fields=['last_number'])
            entry, created = MachineProductionEntry.objects.get_or_create(pk=serializer.validated_data['id'], defaults={
                **serializer.validated_data, 'created_by': request.user,
                'roll_number': roll_number, 'roll_sequence': counter.last_number})
            if not created:
                # Another request date may have used the same UUID while this counter was locked.
                transaction.set_rollback(True)
                if any(getattr(entry, key) != value for key, value in serializer.validated_data.items()):
                    return Response({'detail': 'Request ID already belongs to a different production record.'}, status=409)
                return Response(MachineEntrySerializer(entry).data)
        return Response(MachineEntrySerializer(entry).data, status=201)


class InventoryMachineSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    department = serializers.CharField(max_length=150, required=False)
    departmentId = serializers.CharField(max_length=150, required=False)
    type = serializers.CharField(max_length=100, allow_blank=True, default='')
    processIds = serializers.ListField(child=serializers.CharField(max_length=30), allow_empty=True, default=list)
    active = serializers.BooleanField(default=True)
    notes = serializers.CharField(max_length=5000, allow_blank=True, required=False)

    def validate(self, attrs):
        if not self.partial or 'department' in attrs or 'departmentId' in attrs:
            attrs.update(validate_machine_department(attrs))
        return attrs

    def validate_processIds(self, values):
        ids = [str(serializers.IntegerField(min_value=1).run_validation(v)) for v in values]
        if ProductionProcess.objects.filter(pk__in=ids).count() != len(set(ids)):
            raise serializers.ValidationError('Select saved production processes.')
        return list(dict.fromkeys(ids))

    def validate_name(self, value):
        existing = ProductionMachine.objects.filter(name__iexact=value)
        if self.context.get('machine'):
            existing = existing.exclude(pk=self.context['machine'].pk)
        if existing.exists():
            raise serializers.ValidationError('A machine with this name / number already exists.')
        return value


def machine_data(row, departments=None):
    data = {key: value for key, value in row.data.items() if key not in {'manufacturer', 'model_number', 'serial_number', 'location'}}
    return {**data, **department_for_machine(data, departments), 'id': str(row.pk), 'name': row.name, 'active': row.data.get('active', True)}


class InventoryMachines(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_productionmachine')
        departments = saved_departments()
        return Response({'departments': [{'id': str(row['id']), 'name': str(row['name']).strip()} for row in departments],
                         'machines': [machine_data(row, departments) for row in ProductionMachine.objects.all()],
                         'processes': [{**row.data, 'id': str(row.pk), 'name': row.name} for row in ProductionProcess.objects.all()],
                         'canAdd': request.user.has_perm('erp.add_productionmachine'),
                         'canEdit': request.user.has_perm('erp.change_productionmachine'),
                         'canDelete': request.user.has_perm('erp.delete_productionmachine'),
                         'canAddProcess': request.user.has_perm('erp.add_productionprocess'),
                         'canEditProcess': request.user.has_perm('erp.change_productionprocess')})

    def post(self, request):
        allowed(request.user, 'add_productionmachine')
        serializer = InventoryMachineSerializer(data=request.data)
        from django.db import transaction, IntegrityError
        try:
            with transaction.atomic():
                from erp.models import SharedEntry
                SharedEntry.objects.select_for_update().filter(pk='master-departments').first()
                serializer.is_valid(raise_exception=True)
                machine = ProductionMachine.objects.create(name=serializer.validated_data['name'], data=serializer.validated_data)
        except IntegrityError:
            return Response({'detail': 'Machine name already exists. Reload the register.'}, status=409)
        return Response(machine_data(machine), status=201)


class InventoryMachineDetail(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request, machine_id):
        allowed(request.user, 'delete_productionmachine')
        from django.shortcuts import get_object_or_404
        from django.db import transaction
        from django.db.models.deletion import ProtectedError
        try:
            with transaction.atomic():
                machine = get_object_or_404(ProductionMachine.objects.select_for_update(), pk=machine_id)
                machine.delete()
        except ProtectedError:
            return Response({'detail': 'This machine has production or maintenance history. Mark it inactive to retire it.'}, status=409)
        return Response(status=204)

    def patch(self, request, machine_id):
        allowed(request.user, 'change_productionmachine')
        from django.shortcuts import get_object_or_404
        from django.db import transaction, IntegrityError
        try:
            with transaction.atomic():
                from erp.models import SharedEntry
                SharedEntry.objects.select_for_update().filter(pk='master-departments').first()
                machine = get_object_or_404(ProductionMachine.objects.select_for_update(), pk=machine_id)
                serializer = InventoryMachineSerializer(data=request.data, partial=True, context={'machine': machine})
                serializer.is_valid(raise_exception=True)
                if serializer.validated_data.get('active') and machine.maintenancejob_set.filter(completed_at=None).exists():
                    return Response({'detail': 'Complete the open maintenance sheet before activating this machine.'}, status=409)
                machine.data = {**machine.data, **serializer.validated_data}
                machine.name = serializer.validated_data.get('name', machine.name)
                machine.save(update_fields=['name', 'data', 'updated_at'])
        except IntegrityError:
            return Response({'detail': 'Machine name already exists. Reload the register.'}, status=409)
        return Response(machine_data(machine))
