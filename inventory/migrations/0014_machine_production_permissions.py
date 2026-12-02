from django.db import migrations


def grant(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    ct, _ = ContentType.objects.get_or_create(app_label='inventory', model='machineproductionentry')
    perms = {}
    for action in ('view', 'add'):
        perms[action], _ = Permission.objects.get_or_create(content_type=ct, codename=f'{action}_machineproductionentry', defaults={'name': f'Can {action} machine production entry'})
    for role in Role.objects.filter(code__in=['admin', 'store_keeper', 'production_manager', 'production_operator', 'project_manager', 'accounts']):
        role.permissions.add(perms['view'])
        if role.code in ['admin', 'store_keeper', 'production_manager', 'production_operator']:
            role.permissions.add(perms['add'])


class Migration(migrations.Migration):
    dependencies = [('inventory', '0013_machineproductionentry')]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
