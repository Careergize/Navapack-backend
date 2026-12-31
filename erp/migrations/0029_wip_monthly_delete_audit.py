from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('erp', '0028_wip_monthly_costing')]
    operations = [
        migrations.AddField(model_name='wipmonthlysnapshot', name='deleted_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='wipmonthlysnapshot', name='deleted_by',
                            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                    related_name='+', to='accounts.user')),
    ]
