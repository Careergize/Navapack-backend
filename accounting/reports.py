from collections import defaultdict
from decimal import Decimal
from django.db.models import Sum
from .models import Book, Account, Party, Document, JournalLine, StockValue, ValueMovement, CostAssignment, AccountGroup, VoucherDraft, VoucherType, Currency, VoucherSubmission
from .scope import scoped_key
from .services import day, require, ZERO, outstanding


def group_monthly(start, end, group_id=None):
    from datetime import timedelta
    book = Book.objects.first()
    require(book is not None, 'Configure accounting first.')
    groups = {g.pk:g for g in AccountGroup.objects.all()}
    require(group_id is None or group_id in groups, 'Select a valid group.')
    # Older books may have standard groups at the root. Match the hierarchy
    # used by the report without changing the stored masters.
    from .chart_defaults import GROUPS
    from .scope import local_code
    standard = {name: parent for _, name, parent in GROUPS}
    by_name = {g.name: g.pk for g in groups.values()}
    parents = {g.pk: g.parent_id or by_name.get(standard.get(g.name)) for g in groups.values()}
    controls = {'1100':'Cash-in-Hand','1200':'Bank Accounts','1300':'Sundry Debtors',
                '1400':'Stock-in-Hand','1500':'Current Assets','1600':'Stock-in-Hand',
                '2100':'Sundry Creditors','2200':'Duties & Taxes','2300':'Current Liabilities'}
    def included(pk):
        if group_id is None: return True
        seen = set()
        while pk in groups and pk not in seen:
            if pk == group_id: return True
            seen.add(pk); pk = parents.get(pk)
        return False
    def effective_group(account):
        group = groups.get(account.group_id)
        if group and group.name in {'Assets', 'Liabilities'}:
            return by_name.get(controls.get(local_code(account.pk)), account.group_id)
        return account.group_id
    accounts = [a for a in Account.objects.all() if included(effective_group(a))]
    codes = {a.pk for a in accounts}
    opening = sum((a.opening_balance for a in accounts), ZERO) if start >= book.start_date else ZERO
    if start >= book.start_date:
        for p in Party.objects.all():
            if scoped_key('1300' if p.kind=='customer' else '2100') in codes: opening += p.opening_balance
    lines = JournalLine.objects.filter(account_id__in=codes,document__date__lte=end).select_related('document')
    monthly = defaultdict(lambda: [ZERO,ZERO,{}])
    for line in lines:
        when = line.document.date
        if when < start:
            opening += line.debit-line.credit
            continue
        key = when.replace(day=1)
        values = monthly[key]; values[0] += line.debit; values[1] += line.credit
        entry = values[2].setdefault(line.document_id, {'number':line.document.number,'date':str(when),'debit':ZERO,'credit':ZERO})
        entry['debit'] += line.debit; entry['credit'] += line.credit
    rows=[]; current=start.replace(day=1); balance=opening
    while current <= end:
        debit, credit, entries = monthly[current]
        balance += debit-credit
        rows.append({'month':str(current)[:7],'debit':str(debit),'credit':str(credit),'balance':str(balance),
                     'entries':[{**v,'debit':str(v['debit']),'credit':str(v['credit'])} for v in entries.values()]})
        current = (current.replace(day=28)+timedelta(days=4)).replace(day=1)
    return {'opening':str(opening),'months':rows}


def voucher_statistics(start, end):
    from .stock_models import StockMaster, StockProduct, StockOrder, StockEntry
    from .masters import BASE_VOUCHERS
    types = list(VoucherType.objects.order_by('name'))
    type_ids = {t.pk for t in types}
    default_types = {t.base_kind:t.pk for t in types if BASE_VOUCHERS.get(t.base_kind)==t.name}
    def type_key(kind, type_id=None):
        pk = int(type_id) if str(type_id or '').isdigit() else default_types.get(kind)
        return ('type',pk) if pk in type_ids else ('kind',kind)
    counts = {('type', t.pk): [] for t in types}
    for kind in BASE_VOUCHERS:
        if kind not in default_types: counts[('kind',kind)] = []
    def add(kind, type_id, date, number, status='posted'):
        counts.setdefault(type_key(kind,type_id),[]).append({'date':str(date),'number':number,'status':status})
    for row in Document.objects.filter(date__range=(start,end)).values('kind','voucher_type_id','date','number'):
        add(row['kind'],row['voucher_type_id'],row['date'],row['number'])
    for draft in VoucherDraft.objects.filter(date__range=(start,end),status__in=['optional','post-dated','cancelled']):
        add(draft.kind,draft.payload.get('voucherType'),draft.date,draft.payload.get('number') or 'Draft '+str(draft.pk),draft.status)
    # Stock-only vouchers and orders do not create accounting documents. Their submission
    # records retain the voucher number and kind, including multi-line submissions.
    stock_kinds = {'stock-journal','physical','delivery','receipt-note','sale-order','purchase-order'}
    stock_dates = dict(StockEntry.objects.filter(date__range=(start,end),voucher__isnull=True).values_list('pk','date'))
    orders = {pk:(date,cancelled) for pk,date,cancelled in StockOrder.objects.filter(date__range=(start,end)).values_list('pk','date','cancelled')}
    for submission in VoucherSubmission.objects.filter(result__kind__in=stock_kinds).only('result').iterator():
        result = submission.result
        kind = result.get('kind')
        if kind not in stock_kinds: continue
        ids = result.get('stockEntries') or []
        order_ids = result.get('orders') or []
        if ids:
            dates = [stock_dates[pk] for pk in ids if pk in stock_dates]
            status = 'posted'
        elif order_ids:
            dates = [orders[pk][0] for pk in order_ids if pk in orders]
            status = 'cancelled' if all(orders.get(pk,(None,False))[1] for pk in order_ids) else 'posted'
        else: continue
        if dates: add(kind,result.get('voucherType'),dates[0],result.get('number',''),status)
    def row_data(pk,kind,name,entries):
        return {'id':pk,'kind':kind,'name':name,'count':sum(e['status']!='cancelled' for e in entries),
                'cancelled':sum(e['status']=='cancelled' for e in entries),'entries':entries}
    rows = [row_data(t.pk,t.base_kind,t.name,counts[('type',t.pk)]) for t in types]
    rows += [row_data(None,kind,BASE_VOUCHERS.get(kind,kind),v) for (tag,kind),v in counts.items() if tag=='kind']
    rows.sort(key=lambda r:r['name'].lower())
    masters = [('Groups',AccountGroup.objects.count()),('Ledgers',Account.objects.count()+Party.objects.count()),
               ('Stock Groups',StockMaster.objects.filter(kind='group').count()),('Stock Items',StockProduct.objects.count()),
               ('Voucher Types',len(types)),('Units',StockMaster.objects.filter(kind='unit').count()),('Currencies',Currency.objects.count())]
    return {'vouchers':rows,'masters':[{'name':name,'count':count} for name,count in masters]}


def receipts_and_payments(documents, cash_accounts):
    """Cash movement by counterpart ledger, excluding internal transfers."""
    receipts, payments = {}, {}
    opening = sum((Decimal(a['opening']) for a in cash_accounts), ZERO)
    closing = sum((Decimal(a['closing']) for a in cash_accounts), ZERO)
    for document in documents:
        lines = list(document.journal.all())
        cash = sum((line.debit-line.credit for line in lines if line.account.cash), ZERO)
        if document.kind == 'opening':
            opening += cash
            continue
        if not cash:
            continue
        counterparts = [line for line in lines if not line.account.cash and line.debit != line.credit]
        opposite = all((line.credit-line.debit)*cash > 0 for line in counterparts)
        if not counterparts or not opposite or sum((line.credit-line.debit for line in counterparts), ZERO) != cash:
            rows = [('Mixed cash entries', None, None, None, cash)]
        else:
            rows = []
            for line in counterparts:
                party = line.party if line.account.control and line.party_id else None
                group = (party.group.name if party and party.group else
                         ('Sundry Debtors' if party.kind == 'customer' else 'Sundry Creditors') if party else
                         line.account.group.name if line.account.group else 'Ungrouped')
                rows.append((group, None if party else line.account_id, party.pk if party else None,
                             party.name if party else line.account.name, line.credit-line.debit))
        for group, code, party_id, name, amount in rows:
            side = receipts if amount > 0 else payments
            key = (group, code, party_id)
            row = side.setdefault(key, {'group':group,'account':code,'party':party_id,'name':name or group,'amount':ZERO,'entries':[]})
            row['amount'] += abs(amount)
            row['entries'].append({'document':document.pk,'number':document.number,'date':str(document.date),
                                   'amount':str(abs(amount))})
    def serialize(side):
        return [{**row,'amount':str(row['amount'])} for row in sorted(side.values(),key=lambda r:(r['group'],r['name']))]
    return {'opening':str(opening),'closing':str(closing),'receipts':serialize(receipts),'payments':serialize(payments)}


def document_data(d, as_of=None):
    payment_account = d.journal.select_related('account').filter(**({'debit__gt':0} if d.kind=='payment' else {'credit__gt':0})).first() if d.kind in {'payment','receipt'} and not d.party_id else None
    dated_allocations = [a for a in d.allocations.select_related('bill', 'item_line')
                         if not as_of or (a.date or d.date) <= as_of]
    allocations = [{'bill': a.bill_id, 'billNumber': a.bill.number, 'itemLine': a.item_line_id,
                    'amount': str(a.amount), 'items': [a.item_line.description] if a.item_line else list(a.bill.items.values_list('description', flat=True))}
                   for a in dated_allocations]
    return {'id': d.pk, 'kind': d.kind, 'number': d.number, 'date': str(d.date), 'party': d.party_id,
        'partyName': d.party.name if d.party else payment_account.account.name if payment_account else '',
        'ledgerAccount': payment_account.account_id if payment_account else None,
        'currency': d.currency, 'fx': str(d.fx), 'total': str(d.total), 'cashClass':d.cash_class,
        'outstanding': str(outstanding(d, as_of)) if d.kind in {'invoice','bill'} else None,
        'unallocated': str(d.total - sum((a.amount for a in dated_allocations), ZERO)) if (d.kind=='receipt' and d.party and d.party.kind=='customer') or (d.kind=='payment' and d.party and d.party.kind=='supplier') else None,
        'reversed': hasattr(d, 'reversal') and (not as_of or d.reversal.date <= as_of), 'reversalOf': d.reversal_of_id, 'notes': d.notes, 'source': d.source,
        'actor': d.actor_id, 'createdAt': d.created_at.isoformat(), 'allocations': allocations,
        'voucherDetails': d.voucher_details,
        'entryMode':d.entry_mode,'supplierInvoiceNumber':d.external_number,'supplierInvoiceDate':str(d.external_date) if d.external_date else None,'salesperson':d.salesperson,'dueDate':str(d.due_date) if d.due_date else None,'annualInterestRate':str(d.annual_interest_rate),'costCentre':d.cost_centre_id,'adjustmentOf':d.adjustment_of_id,
        'salePayment':d.trade_payment if d.kind=='invoice' else None,'purchaseMethod':d.purchase_method,'receiptMode':d.receipt_mode,
        'voucherType':d.voucher_type_id, 'voucherTypeName':d.voucher_type.name if d.voucher_type else '',
        'costCategory':d.cost_category_id, 'costCategoryName':d.cost_category.name if d.cost_category else '',
        'journal': [{'id': j.pk, 'account': j.account_id, 'accountName': j.account.name, 'cash': j.account.cash,
                     'party': j.party_id, 'partyName': j.party.name if j.party else '',
                     'debit': str(j.debit), 'credit': str(j.credit)}
                    for j in d.journal.select_related('account', 'party')],
        'costSource': ({'line': d.cost_assignment.source_line_id,
                        'document': d.cost_assignment.source_line.document.number}
                       if hasattr(d, 'cost_assignment') else None),
        'items': [{'id': i.pk, 'taxComponents':i.tax_components,'originalLine':i.original_line_id, 'item': i.item, 'description': i.description, 'quantity': str(i.quantity), 'unit': i.unit, 'originalPrice':str(i.original_price or i.price),'discountRate':str(i.discount_rate),'price': str(i.price), 'net': str(i.net), 'tax': str(i.tax)} for i in d.items.all()]}


def report(start, end, party=None, account_code=None):
    start, end = day(start), day(end)
    require(start <= end, 'Start date must be on or before end date.')
    book = Book.objects.first()
    require(book is not None, 'Configure accounting first.')
    all_lines = JournalLine.objects.select_related('document__party', 'document__reversal', 'document__cost_category', 'document__voucher_type', 'account', 'party').filter(document__date__lte=end).order_by('document__date', 'document_id', 'id')
    balances = defaultdict(lambda: [ZERO, ZERO, ZERO])
    customer = defaultdict(lambda: [ZERO, ZERO, ZERO])
    profitability = defaultdict(lambda: [ZERO, ZERO, ZERO])
    profit_details = []
    unassigned_income = ZERO; unassigned_cost = ZERO
    category_totals = defaultdict(lambda: [ZERO, ZERO])
    category_names = {}
    ledger = []; running = ZERO; opening = ZERO
    for l in all_lines:
        signed = l.debit - l.credit
        if l.document.date >= start and l.account.kind in {'income', 'expense'}:
            category = l.document.cost_category
            category_names[l.document.cost_category_id] = category.name if category else 'Uncategorised'
            category_totals[l.document.cost_category_id][0 if l.account.kind=='income' else 1] += -signed if l.account.kind=='income' else signed
            # Older sales journals did not tag income lines; their document party
            # is still canonical evidence. Expense reclassification credits must
            # remain unassigned even though the command itself has a customer.
            p = l.party if l.party_id else l.document.party if l.account.kind == 'income' else None
            if p and p.kind == 'customer':
                v = profitability[p.pk]
                if l.account.kind == 'income': v[0] -= signed
                elif l.account_id == scoped_key('5100'): v[1] += signed
                else: v[2] += signed
                profit_details.append({'customerId': p.pk, 'customer': p.name, 'date': str(l.document.date),
                    'document': l.document_id, 'number': l.document.number, 'account': l.account_id,
                    'category': l.account.name, 'income': str(-signed if l.account.kind == 'income' else ZERO),
                    'cost': str(signed if l.account.kind == 'expense' else ZERO)})
            elif l.account.kind == 'income': unassigned_income -= signed
            else: unassigned_cost += signed
        b = balances[l.account_id]
        if l.document.date < start:
            b[0] += signed
        else:
            b[1] += l.debit; b[2] += l.credit
        if l.party_id and l.account_id in {scoped_key('1300'),scoped_key('2100')}:
            p = customer[l.party_id]
            if l.document.date < start: p[0] += signed
            else: p[1] += l.debit; p[2] += l.credit
        if (party and str(l.party_id) == str(party) and l.account_id in {scoped_key('1300'),scoped_key('2100')}) or (account_code and l.account_id == account_code):
            running += signed
            if l.document.date < start:
                opening += signed
            else:
                ledger.append({'date': str(l.document.date), 'document': l.document_id, 'number': l.document.number,
                    'voucherType':l.document.voucher_type.name if l.document.voucher_type else l.document.kind,
                    'costCategory':l.document.cost_category.name if l.document.cost_category else 'Uncategorised',
                    'kind': l.document.kind, 'party': l.party.name if l.party else '', 'debit': str(l.debit), 'credit': str(l.credit),
                    'balance': str(running), 'currency': l.document.currency, 'foreignAmount': str(l.foreign_amount)})
    if start >= book.start_date:
        for a in Account.objects.all():
            balances[a.pk][0] += a.opening_balance
        for p in Party.objects.all():
            control_code = scoped_key('1300' if p.kind == 'customer' else '2100')
            balances[control_code][0] += p.opening_balance
            customer[p.pk][0] += p.opening_balance
        if party:
            opening_party = Party.objects.filter(pk=party).first()
            if opening_party:
                opening += opening_party.opening_balance
                running += opening_party.opening_balance
        elif account_code:
            opening_account = Account.objects.filter(pk=account_code).first()
            if opening_account:
                opening += opening_account.opening_balance
                running += opening_account.opening_balance
    trial = []; income = ZERO; expenses = ZERO
    sheet = defaultdict(lambda: ZERO)
    for a in Account.objects.select_related('group').order_by('code'):
        b = balances[a.pk]; close = b[0]+b[1]-b[2]
        trial.append({'code': a.pk, 'name': a.name, 'kind': a.kind, 'groupId':a.group_id, 'group':a.group.name if a.group else 'Ungrouped', 'opening': str(b[0]), 'debit': str(b[1]), 'credit': str(b[2]), 'balance': str(close), 'closingDebit': str(max(close, ZERO)), 'closingCredit': str(max(-close, ZERO))})
        if a.kind == 'income': income += b[2]-b[1]
        if a.kind == 'expense': expenses += b[1]-b[2]
        sheet[a.kind] += close
    cash_flow = defaultdict(lambda: ZERO); cash_details=defaultdict(lambda:[ZERO,ZERO]); cash_accounts = []
    for a in Account.objects.filter(cash=True):
        b = balances[a.pk]
        cash_accounts.append({'code': a.pk, 'name': a.name, 'opening': str(b[0]), 'inflows': str(b[1]), 'outflows': str(b[2]), 'closing': str(b[0]+b[1]-b[2])})
    for d in Document.objects.filter(date__range=(start,end)):
        if d.kind == 'transfer' or (d.kind == 'reverse' and d.reversal_of and d.reversal_of.kind == 'transfer'): continue
        n = sum((j.debit-j.credit for j in d.journal.filter(account__cash=True)), ZERO)
        # Opening journals are reconciliation balances, not period cash generation.
        if d.kind != 'opening':
            cash_flow[d.cash_class] += n
            cash_details[d.cash_class][0] += max(n,ZERO); cash_details[d.cash_class][1] += max(-n,ZERO)
    parties = {p.pk:p for p in Party.objects.select_related('group')}
    party_totals = [{'id': pk, 'name': parties[pk].name, 'kind': parties[pk].kind, 'groupId':parties[pk].group_id,
                    'group':parties[pk].group.name if parties[pk].group else 'Ungrouped', 'opening': str(v[0]), 'debit': str(v[1]), 'credit': str(v[2]), 'balance': str(v[0]+v[1]-v[2])} for pk,v in customer.items()]
    docs = Document.objects.filter(date__range=(start,end)).select_related('party','reversal_of').prefetch_related('items','allocations__bill__items','allocations__item_line','settlements__payment','journal').order_by('-date','-id')
    cash_documents=Document.objects.filter(date__range=(start,end)).prefetch_related('journal__account__group','journal__party__group')
    receipts_payments=receipts_and_payments(cash_documents,cash_accounts)
    # Financial sales/purchases and expense rows include reversals as signed rows.
    transaction_rows = []
    for d in docs:
        original = d.reversal_of if d.kind == 'reverse' else d
        if original.kind not in {'invoice','bill','expense'}: continue
        sign = -1 if d.kind == 'reverse' else 1
        for i in original.items.all():
            transaction_rows.append({'date': str(d.date), 'document': d.pk, 'number': d.number, 'kind': original.kind,
                'voucherType':original.voucher_type.name if original.voucher_type else original.kind,
                'costCategory':original.cost_category.name if original.cost_category else 'Uncategorised',
                'party': original.party.name if original.party else '', 'item': i.item, 'description': i.description,
                'quantity': str(i.quantity*sign), 'unit': i.unit, 'originalPrice':str(i.original_price or i.price),'discountRate':str(i.discount_rate),'price': str(i.price), 'net': str(i.net*sign), 'tax': str(i.tax*sign),
                'currency': original.currency, 'baseNet': str(i.net*original.fx*sign), 'category': i.category.name if i.category else ''})
    inventory=[]
    for s in StockValue.objects.all():
        moves=ValueMovement.objects.filter(stock=s,document__date__lte=end)
        totals=moves.aggregate(qty=Sum('quantity'),value=Sum('value'))
        if totals['qty'] is not None:
            inventory.append({'item':s.item,'unit':s.unit,'quantity':str(totals['qty']),'value':str(totals['value']),'asOf':str(end)})
    profit_rows = [{'customerId': p.pk, 'customer': p.name, 'income': str(profitability[p.pk][0]),
                   'costOfSales': str(profitability[p.pk][1]), 'otherCosts': str(profitability[p.pk][2]),
                   'netProfit': str(profitability[p.pk][0]-profitability[p.pk][1]-profitability[p.pk][2])}
                  for p in Party.objects.filter(kind='customer').order_by('name', 'pk')]
    assignable = []
    for line in JournalLine.objects.filter(account__kind='expense', debit__gt=0, party__isnull=True,
            document__date__lte=end).exclude(document__kind__in=['assign-cost','reverse']).select_related('document','account').prefetch_related('cost_assignments__document'):
        if hasattr(line.document,'reversal') and line.document.reversal.date <= end: continue
        used = sum((a.amount for a in line.cost_assignments.all() if a.document.date <= end and
                    (not hasattr(a.document,'reversal') or a.document.reversal.date > end)), ZERO)
        if line.debit > used:
            assignable.append({'line':line.pk,'document':line.document.number,'date':str(line.document.date),
                               'account':line.account.name,'remaining':str(line.debit-used)})
    from .commitments import order_commitments
    groups = {g.pk:g for g in AccountGroup.objects.all()}
    group_totals = defaultdict(lambda: [ZERO,ZERO,ZERO,0])
    ungrouped_totals = defaultdict(lambda: [ZERO,ZERO,ZERO,0])
    for row in trial:
        group_id = row['groupId']; visited = set()
        if group_id is None:
            values = ungrouped_totals[row['kind']]
            values[0] += Decimal(row['opening']); values[1] += Decimal(row['debit']); values[2] += Decimal(row['credit']); values[3] += 1
        while group_id in groups and group_id not in visited:
            visited.add(group_id); values = group_totals[group_id]
            values[0] += Decimal(row['opening']); values[1] += Decimal(row['debit']); values[2] += Decimal(row['credit']); values[3] += 1
            group_id = groups[group_id].parent_id
    party_group_totals = defaultdict(lambda: [ZERO,ZERO,ZERO,0])
    ungrouped_parties = defaultdict(lambda: [ZERO,ZERO,ZERO,0])
    for row in party_totals:
        group_id = row['groupId']; visited = set()
        if group_id is None:
            values = ungrouped_parties['asset' if row['kind']=='customer' else 'liability']
            values[0] += Decimal(row['opening']); values[1] += Decimal(row['debit']); values[2] += Decimal(row['credit']); values[3] += 1
        while group_id in groups and group_id not in visited:
            visited.add(group_id); values = party_group_totals[group_id]
            values[0] += Decimal(row['opening']); values[1] += Decimal(row['debit']); values[2] += Decimal(row['credit']); values[3] += 1
            group_id = groups[group_id].parent_id
    return {'start': str(start), 'end': str(end), 'currency': book.currency,
        'partyGroupSummary':[{'id':g.pk,'name':g.name,'kind':g.kind,'parent':groups[g.parent_id].name if g.parent_id else '',
                         'opening':str(party_group_totals[g.pk][0]),'debit':str(party_group_totals[g.pk][1]),'credit':str(party_group_totals[g.pk][2]),
                         'balance':str(party_group_totals[g.pk][0]+party_group_totals[g.pk][1]-party_group_totals[g.pk][2]),'partyCount':party_group_totals[g.pk][3]}
                        for g in sorted(groups.values(),key=lambda g:g.name) if g.kind in {'asset','liability'}]+
                        [{'id':None,'name':'Ungrouped','kind':kind,'parent':'','opening':str(v[0]),'debit':str(v[1]),'credit':str(v[2]),'balance':str(v[0]+v[1]-v[2]),'partyCount':v[3]} for kind,v in ungrouped_parties.items()],
        'groupSummary':[{'id':g.pk,'name':g.name,'kind':g.kind,'parent':groups[g.parent_id].name if g.parent_id else '',
                         'opening':str(group_totals[g.pk][0]),'debit':str(group_totals[g.pk][1]),'credit':str(group_totals[g.pk][2]),
                         'balance':str(group_totals[g.pk][0]+group_totals[g.pk][1]-group_totals[g.pk][2]),'ledgerCount':group_totals[g.pk][3]}
                        for g in sorted(groups.values(),key=lambda g:g.name)]+
                        [{'id':None,'name':'Ungrouped','kind':kind,'parent':'','opening':str(v[0]),'debit':str(v[1]),'credit':str(v[2]),'balance':str(v[0]+v[1]-v[2]),'ledgerCount':v[3]} for kind,v in ungrouped_totals.items()],
        'costCategorySummary':[{'id':pk,'name':category_names[pk],'income':str(v[0]),'expenses':str(v[1]),'netProfit':str(v[0]-v[1])}
                               for pk,v in category_totals.items()],
        'customerProfit': {'rows':profit_rows,'details':profit_details,'unassignedIncome':str(unassigned_income),
                          'unassignedCosts':str(unassigned_cost),'unassignedNet':str(unassigned_income-unassigned_cost),
                          'companyNetProfit':str(income-expenses)},
        'assignableCosts': assignable, 'orderCommitments':order_commitments(end),
        'profitLoss': {'income': str(income), 'expenses': str(expenses), 'netProfit': str(income-expenses),
            'accounts': [r for r in trial if r['kind'] in {'income','expense'}]},
        'balanceSheet': {'assets': str(sheet['asset']), 'liabilities': str(-sheet['liability']), 'equity': str(-sheet['equity']),
            'retainedEarnings': str(-sheet['income']-sheet['expense']),
            'difference': str(sum(sheet.values(),ZERO)), 'accounts': [r for r in trial if r['kind'] in {'asset','liability','equity'}]},
        'trialBalance': trial, 'trialDifference': str(sum((Decimal(r['balance']) for r in trial),ZERO)),
        'cashFlow': dict((k,str(v)) for k,v in cash_flow.items()), 'cashBank': cash_accounts,
        'cashFlowDetails':[{'category':k,'inflows':str(v[0]),'outflows':str(v[1]),'net':str(v[0]-v[1])} for k,v in cash_details.items()],
        'receiptsAndPayments':receipts_payments,
        'partyBalances': party_totals, 'ledger': ledger, 'ledgerOpening': str(opening), 'ledgerClosing': str(running),
        'transactions': transaction_rows, 'documents': [document_data(d,end) for d in docs],
        'voucherDrafts':[{'id':d.pk,'kind':d.kind,'date':str(d.date),'status':d.status,
                          'formState':d.payload} for d in VoucherDraft.objects.filter(
                              date__range=(start,end),status__in=['optional','post-dated','cancelled']).order_by('date','pk')],
        'inventory': inventory}
