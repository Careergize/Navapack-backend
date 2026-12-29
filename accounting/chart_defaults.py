"""Standard accounting groups for a newly created book."""

GROUPS = (
    ('asset', 'Assets', None), ('liability', 'Liabilities', None),
    ('equity', 'Equity', None), ('income', 'Income', None), ('expense', 'Expenses', None),
    ('asset', 'Current Assets', 'Assets'), ('asset', 'Bank Accounts', 'Current Assets'),
    ('asset', 'Cash-in-Hand', 'Current Assets'), ('asset', 'Deposits (Asset)', 'Current Assets'),
    ('asset', 'Loans & Advances (Asset)', 'Current Assets'), ('asset', 'Stock-in-Hand', 'Current Assets'),
    ('asset', 'Sundry Debtors', 'Current Assets'), ('asset', 'Fixed Assets', 'Assets'),
    ('asset', 'Investments', 'Assets'), ('asset', 'Misc. Expenses (ASSET)', 'Assets'),
    ('liability', 'Current Liabilities', 'Liabilities'), ('liability', 'Duties & Taxes', 'Current Liabilities'),
    ('liability', 'Provisions', 'Current Liabilities'), ('liability', 'Sundry Creditors', 'Current Liabilities'),
    ('liability', 'Loans (Liability)', 'Liabilities'), ('liability', 'Bank OD A/c', 'Loans (Liability)'),
    ('liability', 'Bank OCC A/c', 'Loans (Liability)'), ('liability', 'Secured Loans', 'Loans (Liability)'),
    ('liability', 'Unsecured Loans', 'Loans (Liability)'), ('liability', 'Suspense A/c', 'Liabilities'),
    ('equity', 'Branch / Divisions', 'Equity'), ('equity', 'Capital Account', 'Equity'),
    ('equity', 'Reserves & Surplus', 'Capital Account'),
    ('expense', 'Direct Expenses', 'Expenses'), ('expense', 'Indirect Expenses', 'Expenses'),
    ('expense', 'Purchase Accounts', 'Expenses'), ('income', 'Sales Accounts', 'Income'),
    ('income', 'Direct Incomes', 'Income'), ('income', 'Indirect Incomes', 'Income'),
)


def seed_chart_groups(reparent_unused=False):
    from .models import AccountGroup
    from .tally_ledgers import PNL_SECTIONS
    saved = {}
    for kind, name, parent_name in GROUPS:
        parent = saved.get(parent_name)
        group, created = AccountGroup.objects.get_or_create(name__iexact=name, defaults={
            'name': name, 'kind': kind, 'parent': parent, 'pnl_section': PNL_SECTIONS.get(name, ''),
        })
        if group.kind != kind:
            continue
        # Existing books are left untouched unless explicitly requested for a sample book.
        if reparent_unused and not created and group.parent_id is None and parent:
            group.parent = parent
            group.save(update_fields=['parent'])
        saved[name] = group
    return saved
