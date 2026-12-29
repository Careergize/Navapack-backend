from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounting', '0026_voucher_drafts')]
    operations = [migrations.AddField(
        model_name='account', name='current_override', field=models.BooleanField(default=None, null=True),
    )]
