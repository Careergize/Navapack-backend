from .scope import local_code


def is_current_ledger(account):
    if account.kind not in {'asset','liability'}: return False
    if account.current_override is not None: return account.current_override
    if account.is_current or account.cash or account.control: return True
    if local_code(account.pk) in {'1400','1500','2300'}: return True
    group = account.group
    seen = set()
    while group and group.pk not in seen:
        seen.add(group.pk)
        if group.name.strip().lower() in {'current assets','current liabilities','cash-in-hand','bank accounts',
                'stock-in-hand','sundry debtors','sundry creditors','duties & taxes','provisions',
                'deposits (asset)','loans & advances (asset)'}:
            return True
        group = group.parent
    return False
