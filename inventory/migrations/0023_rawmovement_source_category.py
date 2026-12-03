from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('inventory', '0022_remove_spareopeningdecision_spare_open_independent_review_and_more')]
    operations = [migrations.AddField(
        model_name='rawmovement', name='source_category',
        field=models.CharField(blank=True, null=True, max_length=8, choices=[('LOCAL', 'Local'), ('IMPORTED', 'Imported')]),
    )]
