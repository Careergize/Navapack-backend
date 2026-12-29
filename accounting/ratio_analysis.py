"""Principal groups and ratios for the accounting analysis screen."""
from collections import defaultdict
from decimal import Decimal

from .models import Account, Allocation, JournalLine
from .scope import local_code
from .services import ZERO, money
from .financial_classification import is_current_ledger


def ratio_analysis(start, end, current):
    accounts = {a.pk: a for a in Account.objects.select_related('group')}
    balances = {r['code']: r for r in current['trialBalance']}
    refs = defaultdict(set)
    period_refs = defaultdict(set)
    for code, doc, when in JournalLine.objects.filter(document__date__lte=end).values_list('account_id','document_id','document__date'):
        refs[code].add(doc)
        if when >= start: period_refs[code].add(doc)
    def group_name(a):
        group = a.group
        seen = set()
        while group and group.pk not in seen:
            seen.add(group.pk)
            name = group.name.lower().strip()
            if name in {'cash-in-hand','bank accounts','bank od a/c','sundry debtors','sundry creditors',
                        'stock-in-hand','sales accounts','purchase accounts','secured loans','unsecured loans','loans (liability)'}:
                return name
            group = group.parent
        return ''
    buckets = defaultdict(lambda: [ZERO, set()])
    def add(key, amount, ids):
        buckets[key][0] += amount; buckets[key][1].update(ids)
    for code,a in accounts.items():
        r = balances[code]; closing = Decimal(r['balance']); movement = Decimal(r['debit'])-Decimal(r['credit'])
        group = group_name(a); local = local_code(code)
        if is_current_ledger(a): add('current', closing, refs[code])
        if a.cash: add('cash' if group == 'cash-in-hand' or (not group and local == '1100') else 'bank', closing, refs[code])
        if group == 'bank od a/c': add('overdraft', -closing, refs[code])
        if group == 'sundry debtors' or (a.control and local == '1300'): add('debtors', closing, refs[code])
        if group == 'sundry creditors' or (a.control and local == '2100'): add('creditors', -closing, refs[code])
        if group == 'stock-in-hand' or local == '1400': add('stock', closing, refs[code])
        if group == 'sales accounts' or a.pnl_section == 'sales' or local == '4100': add('sales', -movement, period_refs[code])
        if group == 'purchase accounts': add('purchases', movement, period_refs[code])
        if group in {'secured loans','unsecured loans','loans (liability)'}: add('loans', -closing, refs[code])
        if a.kind == 'equity': add('capital', -closing, refs[code])
        if a.kind in {'income','expense'}: add('profit', -movement, period_refs[code])
        if a.kind == 'income' and (a.pnl_section == 'sales' or local == '4100' or group == 'sales accounts'): pass
        elif a.pnl_section in {'cost_of_sales','direct_expense'} or local == '5100': add('direct', movement, period_refs[code])
    current_codes = {c for c,a in accounts.items() if is_current_ledger(a)}
    current_balance = buckets['current'][0]
    # Keep asset and liability components separate even when both have a debit balance.
    assets = sum((Decimal(balances[c]['balance']) for c in current_codes if accounts[c].kind=='asset'), ZERO)
    liabilities = -sum((Decimal(balances[c]['balance']) for c in current_codes if accounts[c].kind=='liability'), ZERO)
    current_refs = buckets['current'][1]
    sales, profit, stock = (buckets[k][0] for k in ('sales','profit','stock'))
    gross = sales-buckets['direct'][0]
    capital = buckets['capital'][0]+Decimal(current['balanceSheet']['retainedEarnings'])
    def ratio(name,n,d,unit,basis,keys):
        ids=set().union(*(buckets[k][1] for k in keys))
        return {'name':name,'value':str(money(n/d)) if d else None,'unit':unit,'basis':basis,'voucherIds':sorted(ids)}
    groups=[{'name':'Working Capital','value':str(current_balance),'unit':'balance','basis':'Current Assets − Current Liabilities','voucherIds':sorted(current_refs)}]
    for name,key,sign in [('Cash-in-Hand','cash',1),('Bank Accounts','bank',1),('Bank OD A/c','overdraft',1),
                          ('Sundry Debtors','debtors',1),('Sundry Creditors','creditors',-1),('Sales Accounts','sales',-1),
                          ('Purchase Accounts','purchases',1),('Stock-in-Hand','stock',1),('Nett Profit','profit',-1)]:
        value, ids=buckets[key]
        groups.append({'name':name,'value':str(value*sign),'unit':'balance','basis':'','voucherIds':sorted(ids)})
    groups += [ratio('Wkg. Capital Turnover',sales,current_balance,'number','Sales Accounts / Working Capital',['sales','current']),
               ratio('Inventory Turnover',sales,stock,'number','Sales Accounts / Closing Stock',['sales','stock'])]
    weighted_days = ZERO; settled = ZERO; settlement_ids = set()
    for allocation in Allocation.objects.filter(bill__kind='invoice', payment__kind='receipt').select_related(
            'bill__reversal','payment__reversal','recorded_document__reversal'):
        payment, bill = allocation.payment, allocation.bill
        when = allocation.date or payment.date
        recorded = allocation.recorded_document or payment
        if not start <= when <= end or when < bill.date: continue
        if any(hasattr(doc, 'reversal') and doc.reversal.date <= end for doc in (payment, bill, recorded)): continue
        value = allocation.amount * bill.fx
        weighted_days += value * (when-bill.date).days; settled += value
        settlement_ids.update((payment.pk,bill.pk,recorded.pk))
    ratios=[ratio('Current Ratio',assets,liabilities,'ratio','Current Assets : Current Liabilities',['current']),
            ratio('Quick Ratio',assets-stock,liabilities,'ratio','(Current Assets − Stock-in-Hand) : Current Liabilities',['current','stock']),
            ratio('Debt/Equity Ratio',buckets['loans'][0],capital,'ratio','Loans (Liability) : Capital Account + accumulated profit',['loans','capital','profit']),
            ratio('Gross Profit %',gross*100,sales,'percent','(Sales − cost of sales and direct expenses) / Sales × 100',['sales','direct']),
            ratio('Nett Profit %',profit*100,sales,'percent','Nett Profit / Sales × 100',['profit','sales']),
            ratio('Operating Cost %',(sales-profit)*100,sales,'percent','(Sales − Nett Profit) / Sales × 100',['profit','sales']),
            {'name':'Recv. Turnover in days','value':str(money(weighted_days/settled)) if settled else None,
             'unit':'days','basis':'Amount-weighted days from invoice to receipt allocation','voucherIds':sorted(settlement_ids)},
            ratio('Return on Investment %',profit*100,capital,'percent','Nett Profit / (Capital Account + accumulated profit) × 100',['profit','capital']),
            ratio('Return on Wkg. Capital %',profit*100,current_balance,'percent','Nett Profit / Working Capital × 100',['profit','current'])]
    return {'groups':groups,'ratios':ratios,'currency':current['currency'],
            'currentConfigured':bool(current_codes)}
