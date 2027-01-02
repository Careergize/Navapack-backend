from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('inventory', '0027_rawmovement_costing_snapshot')]

    operations = [
        migrations.AddField(
            model_name='procurementplan',
            name='order_status',
            field=models.CharField(
                choices=[('automatic', 'Automatic'), ('ordered', 'Ordered'), ('arrived', 'Arrived')],
                default='automatic', max_length=12,
            ),
        ),
        migrations.AddField(
            model_name='procurementplan',
            name='ordered_on',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='procurementplan',
            name='arrived_on',
            field=models.DateField(blank=True, null=True),
        ),
    ]
