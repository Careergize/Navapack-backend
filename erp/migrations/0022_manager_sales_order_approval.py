from django.db import migrations


def grant_manager_order_access(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Permission = apps.get_model('auth', 'Permission')
    permissions = Permission.objects.filter(content_type__app_label='erp', codename__in=['view_workfloworder', 'approve_workfloworder'])
    for role in Role.objects.filter(code__in=['project_manager', 'production_manager']):
        role.permissions.add(*permissions)


class Migration(migrations.Migration):
    dependencies = [('erp', '0021_sales_operations')]
    operations = [migrations.RunPython(grant_manager_order_access, migrations.RunPython.noop)]
