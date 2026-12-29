"""Working-capital analysis from posted, company-scoped journal movements."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from .models import Account, JournalLine
from .scope import local_code
from .services import ZERO, money
from .financial_classification import is_current_ledger


def funds_analysis(start, end, current, interval='monthly', fiscal_month=1):
    accounts = {a.pk: a for a in Account.objects.select_related('group')}
    opening = {r['code']: Decimal(r['opening']) for r in current['trialBalance']}
    movements = defaultdict(lambda: defaultdict(lambda: [ZERO, ZERO, set()]))
    def period_start(d):
        if interval == 'daily': return d
        if interval == 'weekly': return d-timedelta(days=d.weekday())
        if interval == 'fortnightly': return d.replace(day=1 if d.day<=15 else 16)
        size={'monthly':1,'quarterly':3,'half-yearly':6,'yearly':12}[interval]
        offset=(d.month-fiscal_month)%size
        index=d.year*12+d.month-1-offset
        return d.replace(year=index//12,month=index%12+1,day=1)
    def next_period(d):
        if interval=='daily': return d+timedelta(days=1)
        if interval=='weekly': return d+timedelta(days=7)
        if interval=='fortnightly' and d.day==1: return d.replace(day=16)
        size={'fortnightly':1,'monthly':1,'quarterly':3,'half-yearly':6,'yearly':12}[interval]
        index=d.year*12+d.month-1+size
        return d.replace(year=index//12,month=index%12+1,day=1)
    for line in JournalLine.objects.filter(document__date__range=(start, end)).select_related('document'):
        month = period_start(line.document.date)
        item = movements[month][line.account_id]
        item[0] += line.debit; item[1] += line.credit; item[2].add(line.document_id)
    def current_account(a): return is_current_ledger(a)
    current_codes = {pk for pk,a in accounts.items() if current_account(a)}
    def working(balances): return sum((balances.get(pk, ZERO) for pk in current_codes), ZERO)
    balances = dict(opening); initial_wc = working(balances); months = []; summary = defaultdict(lambda: [ZERO, set()])
    month = period_start(start)
    while month <= end:
        before = working(balances); profit = ZERO; profit_refs = set(); sources = ZERO; applications = ZERO; refs = set()
        for pk, (debit, credit, ids) in movements[month].items():
            a = accounts[pk]; change = debit-credit; balances[pk] = balances.get(pk, ZERO)+change; refs.update(ids)
            if a.kind in {'income','expense'}:
                profit -= change; profit_refs.update(ids)
            elif pk not in current_codes:
                summary[pk][0] -= change; summary[pk][1].update(ids)
                sources += max(-change, ZERO); applications += max(change, ZERO)
        sources += max(profit, ZERO); applications += max(-profit, ZERO)
        summary[None][0] += profit; summary[None][1].update(profit_refs)
        after = working(balances)
        following=next_period(month)
        months.append({'month': str(month)[:7] if interval=='monthly' else str(month),
                       'start':str(max(month,start)), 'end':str(min(following-timedelta(days=1),end)),
                       'openingWorkingCapital': str(before), 'closingWorkingCapital': str(after),
                       'sources': str(sources), 'applications': str(applications), 'fundsFlow': str(sources-applications),
                       'workingCapitalChange': str(after-before), 'difference': str(after-before-sources+applications), 'voucherIds': sorted(refs)})
        month = following
    rows = []
    for pk,(change, ids) in summary.items():
        rows.append({'code': pk, 'ledger': accounts[pk].name if pk else 'Net profit / loss for period',
                     'source': str(max(change,ZERO)), 'application': str(max(-change,ZERO)), 'voucherIds': sorted(ids)})
    grouped=defaultdict(lambda:[ZERO,set()])
    for pk,(change,ids) in summary.items():
        a=accounts.get(pk)
        name=a.group.name if a and a.group else a.name if a else 'Net profit / loss for period'
        grouped[name][0]+=change;grouped[name][1].update(ids)
    group_rows=[{'ledger':name,'source':str(max(change,ZERO)),'application':str(max(-change,ZERO)),
                 'voucherIds':sorted(ids)} for name,(change,ids) in grouped.items() if change]
    working_refs=defaultdict(set)
    for pk,doc in JournalLine.objects.filter(document__date__lte=end,account_id__in=current_codes).values_list('account_id','document_id'):
        working_refs[pk].add(doc)
    working_rows = [{'code':pk,'ledger':a.name,'kind':a.kind,'opening':str(opening.get(pk,ZERO)),
                     'closing':str(balances.get(pk,ZERO)), 'change':str(balances.get(pk,ZERO)-opening.get(pk,ZERO)),
                     'voucherIds':sorted(working_refs[pk])}
                    for pk,a in accounts.items() if pk in current_codes]
    assets = sum((balances.get(pk,ZERO) for pk,a in accounts.items() if pk in current_codes and a.kind=='asset'),ZERO)
    liabilities = -sum((balances.get(pk,ZERO) for pk,a in accounts.items() if pk in current_codes and a.kind=='liability'),ZERO)
    inventory = sum((balances.get(pk,ZERO) for pk,a in accounts.items() if pk in current_codes and a.kind=='asset' and
                     (local_code(pk)=='1400' or (a.group and a.group.name.lower()=='stock-in-hand'))), ZERO)
    total_liabilities = -sum((balances.get(pk,ZERO) for pk,a in accounts.items() if a.kind=='liability'),ZERO)
    equity = -sum((balances.get(pk,ZERO) for pk,a in accounts.items() if a.kind in {'equity','income','expense'}),ZERO)
    ratio = lambda n,d: str(money(n/d)) if d else None
    ratios = [
        {'ratio':'Quick ratio','value':ratio(assets-inventory,liabilities),'basis':'(Current assets − inventory) / current liabilities'},
        {'ratio':'Liabilities to equity','value':ratio(total_liabilities,equity),'basis':'Total liabilities / equity including retained earnings'},
    ]
    return {'months':months,'summary':rows,'groupSummary':group_rows,'workingCapital':working_rows,'opening':str(initial_wc),
            'closing':str(working(balances)),'ratios':ratios}
