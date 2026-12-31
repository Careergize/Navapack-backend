from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('erp', '0026_finished_stock_item_commercial_details'),
                    ('accounts', '0006_allow_custom_role_codes')]

    operations = [
        migrations.CreateModel(
            name='WipMonthlySnapshot',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('month', models.DateField()),
                ('as_of', models.DateField()),
                ('unit', models.CharField(default='kg', max_length=30)),
                ('material_group', models.CharField(choices=[('Virgin', 'Virgin'), ('Reprocessed', 'Reprocessed')], max_length=20)),
                ('details', models.JSONField(default=list)),
                ('rates', models.JSONField(default=dict)),
                ('version', models.PositiveBigIntegerField(default=1)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('updated_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='accounts.user')),
            ],
            options={'ordering': ['-month', 'material_group']},
        ),
        migrations.AddConstraint(model_name='wipmonthlysnapshot',
            constraint=models.UniqueConstraint(fields=('month', 'material_group'), name='wip_month_group_unique')),
    ]
