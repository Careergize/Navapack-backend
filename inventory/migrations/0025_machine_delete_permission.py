from django.db import migrations


def grant(apps, schema_editor):
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Permission = apps.get_model('auth', 'Permission')
    Role = apps.get_model('accounts', 'Role')
    ct, _ = ContentType.objects.get_or_create(app_label='erp', model='productionmachine')
    permission, _ = Permission.objects.get_or_create(
        content_type=ct, codename='delete_productionmachine',
        defaults={'name': 'Can delete production machine'},
    )
    for role in Role.objects.filter(code__in=['admin', 'store_keeper', 'production_manager', 'receptionist']):
        role.permissions.add(permission)


class Migration(migrations.Migration):
    dependencies = [('inventory', '0024_rawmovement_bag_receipt')]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
