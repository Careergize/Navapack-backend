from django.db import migrations


def grant(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    ct, _ = ContentType.objects.get_or_create(app_label='erp', model='productionprocess')
    for action in ('add', 'change'):
        permission, _ = Permission.objects.get_or_create(content_type=ct, codename=f'{action}_productionprocess', defaults={'name': f'Can {action} production process'})
        for role in Role.objects.filter(code__in=['admin', 'store_keeper', 'production_manager', 'receptionist']):
            role.permissions.add(permission)


class Migration(migrations.Migration):
    dependencies = [('inventory', '0019_dailyrollsequence_and_more')]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
