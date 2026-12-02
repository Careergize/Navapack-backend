from decimal import Decimal
from django.utils import timezone
from rest_framework import serializers, permissions
from rest_framework.response import Response
from rest_framework.views import APIView
from .machine_models import MachineProductionEntry
from .views import require


class MachineEntrySerializer(serializers.ModelSerializer):
    id = serializers.UUIDField()
    remarks = serializers.CharField(max_length=5000, allow_blank=True, required=False)
    output_weights_kg = serializers.ListField(child=serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal('0.001')), max_length=500, allow_empty=False)
    elapsed_minutes = serializers.SerializerMethodField()
    running_minutes = serializers.SerializerMethodField()
    output_kg = serializers.SerializerMethodField()
    waste_percent = serializers.SerializerMethodField()

    class Meta:
        model = MachineProductionEntry
        exclude = ['created_by']
        read_only_fields = ['created_at']

    def get_elapsed_minutes(self, obj):
        return (obj.end_time.hour * 60 + obj.end_time.minute - obj.start_time.hour * 60 - obj.start_time.minute) + (1440 if obj.overnight else 0)

    def get_running_minutes(self, obj):
        return self.get_elapsed_minutes(obj) - obj.idle_minutes

    def get_output_kg(self, obj):
        return str(sum((Decimal(str(w)) for w in obj.output_weights_kg), Decimal(0)))

    def get_waste_percent(self, obj):
        total = Decimal(self.get_output_kg(obj)) + obj.waste_kg
        return str(round(obj.waste_kg / total * 100, 2)) if total else '0'

    def validate(self, attrs):
        if attrs['date'] > timezone.localdate():
            raise serializers.ValidationError({'date': 'Future production dates are not allowed.'})
        start, end = attrs['start_time'], attrs['end_time']
        elapsed = end.hour * 60 + end.minute - start.hour * 60 - start.minute + (1440 if attrs.get('overnight', False) else 0)
        if not 0 < elapsed <= 1440:
            raise serializers.ValidationError('Use a valid duration up to 24 hours; select overnight when the shift crosses midnight.')
        if attrs.get('idle_minutes', 0) > elapsed:
            raise serializers.ValidationError({'idle_minutes': 'Idle time cannot exceed shift duration.'})
        if attrs['roll_weight_kg'] <= 0 or attrs.get('waste_kg', 0) < 0:
            raise serializers.ValidationError('Roll weight must be positive and waste cannot be negative.')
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
        for key in ('date_from', 'date_to'):
            if request.query_params.get(key):
                value = serializers.DateField().run_validation(request.query_params[key])
                entries = entries.filter(**{'date__gte' if key == 'date_from' else 'date__lte': value})
        if request.query_params.get('machine'):
            entries = entries.filter(machine__icontains=request.query_params['machine'])
        return Response({'entries': MachineEntrySerializer(entries, many=True).data,
                         'canPost': request.user.has_perm('inventory.add_machineproductionentry')})

    def post(self, request):
        require(request.user, 'add_machineproductionentry')
        serializer = MachineEntrySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        from django.db import transaction
        with transaction.atomic():
            entry, created = MachineProductionEntry.objects.get_or_create(
                pk=serializer.validated_data['id'],
                defaults={**serializer.validated_data, 'created_by': request.user})
            if not created and any(getattr(entry, key) != value for key, value in serializer.validated_data.items()):
                return Response({'detail': 'Request ID already belongs to a different production record.'}, status=409)
        return Response(MachineEntrySerializer(entry).data, status=201 if created else 200)
