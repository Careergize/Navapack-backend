from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounting','0022_document_entry_mode_document_external_date_and_more')]
    operations = [
        migrations.AddField(model_name='book',name='feature_settings',field=models.JSONField(default=dict,blank=True)),
        migrations.AddField(model_name='book',name='feature_version',field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name='accountgroup',name='alias',field=models.CharField(max_length=150,blank=True)),
        migrations.AddField(model_name='accountgroup',name='pnl_section',field=models.CharField(max_length=24,blank=True)),
        migrations.AddField(model_name='account',name='alias',field=models.CharField(max_length=150,blank=True)),
        migrations.AddField(model_name='party',name='alias',field=models.CharField(max_length=150,blank=True)),
    ]
