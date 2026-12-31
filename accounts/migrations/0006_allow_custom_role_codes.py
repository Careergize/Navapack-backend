from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounts', '0005_alter_user_groups_alter_user_user_permissions_and_more')]

    operations = [
        migrations.AlterField(
            model_name='role',
            name='code',
            field=models.CharField(max_length=32, unique=True),
        ),
    ]
