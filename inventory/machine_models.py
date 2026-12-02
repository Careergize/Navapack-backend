import uuid
from django.db import models
from django.utils import timezone


class DailyRollSequence(models.Model):
    date = models.DateField(primary_key=True)
    last_number = models.PositiveIntegerField(default=0)


class MachineProductionEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    date = models.DateField(db_index=True, default=timezone.localdate, blank=True)
    machine = models.CharField(max_length=150, blank=True)
    department = models.CharField(max_length=150, blank=True)
    department_master_id = models.CharField(max_length=150, blank=True)
    machine_record = models.ForeignKey('erp.ProductionMachine', on_delete=models.PROTECT, null=True, related_name='production_entries')
    process = models.CharField(max_length=150, blank=True)
    shift = models.CharField(max_length=50, blank=True)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    overnight = models.BooleanField(default=False)
    idle_minutes = models.PositiveIntegerField(null=True, blank=True)
    item = models.CharField(max_length=250, blank=True)
    cutting_size = models.CharField(max_length=100, blank=True)
    pieces_per_packet = models.PositiveIntegerField(null=True, blank=True)
    roll_number = models.CharField(max_length=100, blank=True)
    roll_sequence = models.PositiveIntegerField(null=True, blank=True, editable=False)
    roll_weight_kg = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    temperature_c = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    cartons = models.PositiveIntegerField(null=True, blank=True)
    output_weights_kg = models.JSONField(default=list)
    waste_kg = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    operator = models.CharField(max_length=250, blank=True)
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey('accounts.User', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-created_at']
        constraints = [
            models.UniqueConstraint(fields=['date', 'roll_sequence'], name='machine_daily_roll_sequence_unique'),
            models.CheckConstraint(condition=models.Q(roll_weight_kg__gt=0), name='machine_roll_positive'),
            models.CheckConstraint(condition=models.Q(waste_kg__gte=0), name='machine_waste_nonnegative'),
        ]
