from django.db import migrations


def align_standard_groups(apps, schema_editor):
    alias = schema_editor.connection.alias
    Group = apps.get_model('accounting', 'AccountGroup')
    Account = apps.get_model('accounting', 'Account')
    groups = Group.objects.using(alias)
    accounts = Account.objects.using(alias)
    parents = {
        'Current Assets': 'Assets', 'Fixed Assets': 'Assets', 'Investments': 'Assets',
        'Misc. Expenses (ASSET)': 'Assets', 'Bank Accounts': 'Current Assets',
        'Cash-in-Hand': 'Current Assets', 'Deposits (Asset)': 'Current Assets',
        'Loans & Advances (Asset)': 'Current Assets', 'Stock-in-Hand': 'Current Assets',
        'Sundry Debtors': 'Current Assets', 'Finished Goods': 'Stock-in-Hand',
        'Current Liabilities': 'Liabilities', 'Loans (Liability)': 'Liabilities',
        'Duties & Taxes': 'Current Liabilities', 'Provisions': 'Current Liabilities',
        'Sundry Creditors': 'Current Liabilities', 'Bank OD A/c': 'Loans (Liability)',
        'Bank OCC A/c': 'Loans (Liability)', 'Secured Loans': 'Loans (Liability)',
        'Unsecured Loans': 'Loans (Liability)', 'Capital Account': 'Equity',
        'Branch / Divisions': 'Equity', 'Reserves & Surplus': 'Capital Account',
    }
    controls = {'1100': 'Cash-in-Hand', '1200': 'Bank Accounts', '1300': 'Sundry Debtors',
                '1400': 'Stock-in-Hand', '1500': 'Current Assets', '1600': 'Stock-in-Hand',
                '2100': 'Sundry Creditors', '2200': 'Duties & Taxes', '2300': 'Current Liabilities'}
    for company in groups.values_list('company_id', flat=True).distinct():
        book_groups = groups.filter(company_id=company)
        named = {g.name: g for g in book_groups}
        for name, parent_name in parents.items():
            child, parent = named.get(name), named.get(parent_name)
            if child and parent and child.kind == parent.kind and child.parent_id is None:
                book_groups.filter(pk=child.pk, parent_id__isnull=True).update(parent_id=parent.pk)
        for account in accounts.filter(company_id=company).select_related('group'):
            group = account.group
            code = str(account.pk).split(':')[-1]
            target = named.get(controls.get(code))
            if group and group.name in {'Assets', 'Liabilities'} and target and account.kind == target.kind:
                accounts.filter(pk=account.pk, company_id=company).update(group_id=target.pk)


class Migration(migrations.Migration):
    dependencies = [('accounting', '0030_stock_item_duty_rate')]
    operations = [migrations.RunPython(align_standard_groups, migrations.RunPython.noop)]
