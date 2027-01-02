from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('inventory', '0028_procurement_order_status')]

    operations = [
        migrations.AddField(model_name='procurementdelivery', name='purchase_quantity', field=models.DecimalField(max_digits=20, decimal_places=6, null=True, blank=True)),
        migrations.AddField(model_name='procurementdelivery', name='purchase_unit', field=models.CharField(max_length=30, blank=True)),
        migrations.AddField(model_name='procurementdelivery', name='reference', field=models.CharField(max_length=150, blank=True)),
    ]
