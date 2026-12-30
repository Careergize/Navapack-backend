from django.db import migrations, models


def allow_quotation_editors_to_create_finished_products(apps, schema_editor):
    role = apps.get_model('accounts', 'Role')
    permission = apps.get_model('auth', 'Permission')
    content_type = apps.get_model('contenttypes', 'ContentType')
    item_type, _ = content_type.objects.get_or_create(app_label='erp', model='finishedstockitem')
    create_item, _ = permission.objects.get_or_create(
        content_type=item_type,
        codename='add_finishedstockitem',
        defaults={'name': 'Can add finished stock item'},
    )
    for editor in role.objects.filter(
        code__in=('admin', 'receptionist', 'accounts'),
        permissions__content_type__app_label='quotations',
        permissions__codename='add_quotation',
    ):
        editor.permissions.add(create_item)


class Migration(migrations.Migration):
    dependencies = [
        ('erp', '0025_goodsreceivedline_description_snapshot_and_more'),
        ('quotations', '0006_order_quotation_permissions'),
    ]

    operations = [
        migrations.AddField(
            model_name='finishedstockitem',
            name=name,
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=20, null=True),
        )
        for name in ('average_weight', 'total_kg', 'selling_price_ugx', 'selling_price_per_kg_ugx')
    ] + [migrations.RunPython(allow_quotation_editors_to_create_finished_products, migrations.RunPython.noop)]
