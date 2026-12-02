import uuid
from django.db import models


class MachineProductionEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    date = models.DateField(db_index=True)
    machine = models.CharField(max_length=150)
    machine_record = models.ForeignKey('erp.ProductionMachine', on_delete=models.PROTECT, null=True, related_name='production_entries')
    process = models.CharField(max_length=150)
    shift = models.CharField(max_length=50)
    start_time = models.TimeField()
    end_time = models.TimeField()
    overnight = models.BooleanField(default=False)
    idle_minutes = models.PositiveIntegerField(default=0)
    item = models.CharField(max_length=250)
    cutting_size = models.CharField(max_length=100, blank=True)
    pieces_per_packet = models.PositiveIntegerField(null=True, blank=True)
    roll_number = models.CharField(max_length=100, blank=True)
    roll_weight_kg = models.DecimalField(max_digits=12, decimal_places=3)
    temperature_c = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    cartons = models.PositiveIntegerField(default=0)
    output_weights_kg = models.JSONField(default=list)
    waste_kg = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    operator = models.CharField(max_length=250)
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey('accounts.User', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-created_at']
        constraints = [
            models.CheckConstraint(condition=models.Q(roll_weight_kg__gt=0), name='machine_roll_positive'),
            models.CheckConstraint(condition=models.Q(waste_kg__gte=0), name='machine_waste_nonnegative'),
        ]
