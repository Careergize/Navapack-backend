from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('inventory', '0023_rawmovement_source_category')]
    operations = [
        migrations.AddField(model_name='rawmovement', name='bag_count', field=models.PositiveIntegerField(blank=True, null=True)),
        migrations.AddField(model_name='rawmovement', name='kg_per_bag', field=models.DecimalField(blank=True, null=True, max_digits=20, decimal_places=6)),
    ]
