from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounting', '0024_account_bank_account_name_and_more')]

    operations = [
        migrations.AddField(
            model_name='document',
            name='voucher_details',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
