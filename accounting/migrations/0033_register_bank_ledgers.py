from django.db import migrations


def register_ledgers(apps, schema_editor):
    Account=apps.get_model('accounting','Account')
    Profile=apps.get_model('accounting','BankProfile')
    db=schema_editor.connection.alias
    for account in Account._base_manager.using(db).filter(cash=True,company__isnull=False).select_related('group'):
        group=account.group.name.lower() if account.group_id else ''
        kind='cash' if 'cash' in group or account.name.strip().lower()=='cash' else 'bank'
        Profile._base_manager.using(db).get_or_create(ledger_id=account.pk,defaults={'company_id':account.company_id,'kind':kind,
            'bank_name':account.bank_name,'branch':account.bank_branch,'account_number':account.bank_account_number[:60],
            'routing_code':account.bank_routing_code[:40],'country':account.country[:60]})


class Migration(migrations.Migration):
    dependencies=[('accounting','0032_company_creation_details')]
    operations=[migrations.RunPython(register_ledgers,migrations.RunPython.noop)]
