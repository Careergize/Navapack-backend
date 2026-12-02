from django.db import migrations


def grant(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    ct, _ = ContentType.objects.get_or_create(app_label='erp', model='productionmachine')
    perms = {}
    for action in ('view', 'add', 'change'):
        perms[action], _ = Permission.objects.get_or_create(content_type=ct, codename=f'{action}_productionmachine', defaults={'name': f'Can {action} production machine'})
    for role in Role.objects.filter(code__in=['admin', 'store_keeper', 'production_manager', 'production_operator', 'project_manager', 'accounts', 'receptionist']):
        role.permissions.add(perms['view'])
        if role.code in ['admin', 'store_keeper', 'production_manager', 'receptionist']:
            role.permissions.add(perms['add'], perms['change'])


class Migration(migrations.Migration):
    dependencies = [('inventory', '0015_machineproductionentry_machine_record')]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
