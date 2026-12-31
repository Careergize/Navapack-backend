from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('erp', '0027_wip_monthly_snapshot')]
    operations = [
        migrations.AddField(model_name='wipmonthlysnapshot', name='costing', field=models.JSONField(default=dict)),
    ]
