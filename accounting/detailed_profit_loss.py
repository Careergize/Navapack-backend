"""Read-only P&L from posted journals; supporting inventory is never re-expensed."""
from collections import defaultdict
from decimal import Decimal
from .api import AccountingAPIView
from .models import AccountGroup, Book, Document, JournalLine, Party, PostingEvent, ValueMovement
from .services import ZERO, day, money, require
from rest_framework.response import Response

SECTIONS = [('sales','Sales accounts'),('cost_of_sales','Cost of goods sold'),('direct_expense','Direct expenses'),
            ('other_income','Indirect income'),('indirect_expense','Indirect expenses'),
            ('unclassified_income','Unclassified income'),('unclassified_expense','Unclassified expenses')]


def section_for(account, sales_accounts=None):
    from .scope import local_code
    code=local_code(account.code)
    allowed = {'sales','other_income'} if account.kind == 'income' else {'cost_of_sales','direct_expense','indirect_expense'}
    if account.pnl_section in allowed: return account.pnl_section
    from .tally_ledgers import PNL_SECTIONS
    group = account.group; seen = set()
    while group and group.pk not in seen:
        seen.add(group.pk)
        section = group.pnl_section or PNL_SECTIONS.get(group.name, '')
        if section in allowed: return section
        group = group.parent
    if code == '4100' or (account.kind == 'income' and account.pk in (sales_accounts or set())): return 'sales'
    if code == '5100' and account.kind == 'expense': return 'cost_of_sales'
    if code == '4200' and account.kind == 'income': return 'other_income'
    return 'unclassified_'+account.kind


def report_group(account, section):
    """Use the nearest standard Tally group, retaining the full path separately."""
    from .tally_ledgers import PNL_SECTIONS
    group=account.group;seen=set()
    while group and group.pk not in seen:
        seen.add(group.pk)
        if PNL_SECTIONS.get(group.name)==section:
            return group.name
        group=group.parent
    return {'sales':'Sales Accounts','cost_of_sales':'Cost of Goods Sold','direct_expense':'Direct Expenses',
            'other_income':'Indirect Incomes','indirect_expense':'Indirect Expenses',
            'unclassified_income':'Unclassified Income','unclassified_expense':'Unclassified Expenses'}.get(section,'Unclassified')


def attributed_customer(line):
    # An assignment's untagged expense credit must remain unassigned, even
    # though its document has a party. This matches the existing profit report.
    party = line.party if line.party_id else line.document.party if line.account.kind == 'income' else None
    return party if party and party.kind == 'customer' else None


def group_path(account, groups):
    names=[]; seen=set(); key=account.group_id
    while key in groups and key not in seen:
        seen.add(key); group=groups[key]; names.insert(0,group.name); key=group.parent_id
    return ' / '.join(names) or 'Ungrouped'


def detailed_profit_loss(start, end, customer=None):
    start,end=day(start),day(end);require(start<=end,'Start date must be on or before end date.')
    book=Book.objects.first();require(book is not None,'Configure accounting first.')
    selected=None
    if customer not in (None,''):
        require(str(customer).isdigit(),'Select a customer ledger by ID.')
        selected=Party.objects.filter(pk=customer,kind='customer').first()
        require(selected is not None,'Select an existing customer ledger.')
    from erp.models import SharedEntry
    snapshot=SharedEntry.objects.filter(pk='invoices').first()
    payment_types={i['id']:(i.get('dispatchPayment') or {}).get('kind') for i in (snapshot.content if snapshot else [])}
    groups={g.pk:g for g in AccountGroup.objects.all()}
    from .models import DocumentLine
    sales_accounts=set(DocumentLine.objects.filter(document__kind='invoice',document__date__lte=end,category__isnull=False).values_list('category_id',flat=True))
    accounts={}; totals=defaultdict(lambda:ZERO); split=defaultdict(lambda:ZERO); particulars={}
    unassigned_income=ZERO;unassigned_expense=ZERO
    lines=JournalLine.objects.filter(document__date__range=(start,end),account__kind__in=['income','expense']).select_related(
        'account','party','document__party','document__reversal_of','document__cost_category','document__voucher_type').order_by('document__date','document_id','pk')
    for line in lines:
        party=attributed_customer(line)
        amount=line.credit-line.debit if line.account.kind=='income' else line.debit-line.credit
        if party is None:
            if line.account.kind=='income':unassigned_income+=amount
            else:unassigned_expense+=amount
        if selected and (party is None or party.pk!=selected.pk):continue
        section=section_for(line.account,sales_accounts);totals[section]+=amount
        row=accounts.setdefault(line.account_id,{'code':line.account_id,'name':line.account.name,'alias':line.account.alias,'section':section,
            'group':group_path(line.account,groups),'reportGroup':report_group(line.account,section),
            'amount':ZERO,'entries':[]})
        row['amount']+=amount
        original=line.document.reversal_of if line.document.reversal_of_id else line.document
        source=original.source or ''
        payment=original.trade_payment or (payment_types.get(source[len('invoice:'):]) if source.startswith('invoice:') else None)
        payment=payment if payment in {'cash','credit'} else 'unclassified'
        if section=='sales':split[payment]+=amount
        if line.document_id not in particulars:
            particulars[line.document_id]=list(line.document.journal.select_related('account','party').all())
        contra=[j for j in particulars[line.document_id] if j.account_id!=line.account_id]
        names=list(dict.fromkeys(j.party.name if j.party_id else j.account.name for j in contra))
        row['entries'].append({'line':line.pk,'document':line.document_id,'number':line.document.number,'date':str(line.document.date),
            'kind':line.document.kind,'voucherType':line.document.voucher_type.name if line.document.voucher_type else line.document.kind,
            'category':line.document.cost_category.name if line.document.cost_category else 'Uncategorised',
            'customer':party.name if party else 'Company / unassigned','customerId':party.pk if party else None,
            'particulars':', '.join(names),'debit':str(line.debit),'credit':str(line.credit),'amount':str(amount),'currency':line.document.currency,
            'fx':str(line.document.fx),'paymentType':payment if section=='sales' else ''})
    sections=[]
    for key,label in SECTIONS:
        ledger_rows=[]
        for row in sorted(accounts.values(),key=lambda r:(r['group'],r['code'])):
            if row['section']==key:ledger_rows.append({**row,'amount':str(row['amount'])})
        group_totals=defaultdict(lambda:ZERO)
        for row in ledger_rows:group_totals[row['group']]+=Decimal(row['amount'])
        sections.append({'key':key,'label':label,'total':str(totals[key]),'accounts':ledger_rows,'groups':[{'name':name,'total':str(value)} for name,value in group_totals.items()]})
    gross=totals['sales']-totals['cost_of_sales']-totals['direct_expense']
    income=totals['sales']+totals['other_income']+totals['unclassified_income']
    expenses=totals['cost_of_sales']+totals['direct_expense']+totals['indirect_expense']+totals['unclassified_expense']
    warnings=[]
    if totals['unclassified_income'] or totals['unclassified_expense']:
        warnings.append('Unclassified ledgers affect net profit but are excluded from gross profit. Classify them in Masters → Ledgers for a meaningful gross margin.')
    pending=[]
    for event in PostingEvent.objects.filter(document__isnull=True,cancelled=False):
        when=event.payload.get('date')
        if not when or str(start)<=when<=str(end):
            pending.append({'source':event.source,'error':event.error})
    if pending:warnings.append(f'{len(pending)} company operational event(s) await posting for this period; these statements exclude their missing entries.')
    stock=None;purchases=None
    if selected:
        warnings.append('Customer P&L includes only attributed income and costs. Unassigned company costs are not allocated automatically. Company opening/closing stock and purchases are not treated as customer-owned amounts.')
    else:
        stock=stock_schedule(start,end)
        purchases=purchase_schedule(start,end)
    return {'company':book.company,'currency':book.currency,'start':str(start),'end':str(end),
        'customer':{'id':selected.pk,'name':selected.name} if selected else None,'sections':sections,
        'salesBreakdown':[{'kind':key,'label':label,'amount':str(split[key])} for key,label in [('cash','Cash sales'),('credit','Credit sales'),('unclassified','Sales without recorded cash/credit type')]],
        'totals':{'income':str(income),'expenses':str(expenses),'grossProfit':str(gross),'netProfit':str(income-expenses),'tradingTotal':str(totals['cost_of_sales']+totals['direct_expense']+max(gross,ZERO)),'operatingTotal':str(totals['indirect_expense']+totals['unclassified_expense']+max(-gross,ZERO)+max(income-expenses,ZERO))},
        'companyUnassigned':{'income':str(unassigned_income),'expenses':str(unassigned_expense)},
        'stock':stock,'purchases':purchases,'warnings':warnings,'pendingEvents':pending,
        'basis':'Posted journals in reporting currency, inclusive of dated reversals and customer cost assignments. Perpetual inventory: cost of goods sold is already expensed; stock and purchase schedules are supporting information only.'}


def stock_schedule(start,end):
    from erp.models import FinishedStockItem
    from inventory.models import RawMaterial
    from .stock_models import StockEntry, StockProduct
    from .scope import scoped_key
    opening_ids={str(pk) for pk in StockEntry.objects.filter(kind='opening',date__lte=start).values_list('pk',flat=True)}
    names={'finished:'+str(p.pk):p.name for p in FinishedStockItem.objects.all()}
    names.update({'raw:'+str(p.pk):p.name for p in RawMaterial.objects.all()})
    products={}
    for p in StockProduct.objects.select_related('group','unit'):
        products[scoped_key('inventory:'+str(p.pk))]=p
        if p.source_reference:
            products[scoped_key(p.source_reference)]=p
    rows={}
    for m in ValueMovement.objects.filter(document__date__lte=end).select_related('stock','document__reversal_of').order_by('document__date','pk'):
        product=products.get(m.stock_id)
        row=rows.setdefault(m.stock_id,{'item':m.stock_id,'name':product.name if product else names.get(m.stock_id,m.stock_id),'unit':m.stock.unit,
            'productId':product.pk if product else None,'groupId':product.group_id if product else None,
            'groupName':product.group.name if product and product.group else 'Ungrouped',
            'openingQuantity':ZERO,'openingValue':ZERO,'receipts':ZERO,'issues':ZERO,'closingQuantity':ZERO,'closingValue':ZERO})
        row['closingQuantity']+=m.quantity;row['closingValue']+=m.value
        source=(m.document.reversal_of if m.document.reversal_of_id else m.document).source or ''
        is_opening=source.startswith('stock-entry:') and source.split(':',1)[1] in opening_ids
        if m.document.date<start or (m.document.date==start and is_opening):
            row['openingQuantity']+=m.quantity;row['openingValue']+=m.value
        else:
            kind=m.document.reversal_of.kind if m.document.reversal_of_id else m.document.kind
            if kind=='stock-receipt':row['receipts']+=m.value
            else:row['issues']-=m.value
    keys=['openingQuantity','openingValue','receipts','issues','closingQuantity','closingValue']
    result=[{**r,**{k:str(r[k]) for k in keys}} for r in sorted(rows.values(),key=lambda r:r['item'])]
    return {'rows':result,**{k:str(sum((r[k] for r in rows.values()),ZERO)) for k in ['openingValue','receipts','issues','closingValue']}}


def purchase_schedule(start,end):
    rows=[];total=ZERO
    for doc in Document.objects.filter(date__range=(start,end)).select_related('party','reversal_of__party').prefetch_related('items','reversal_of__items'):
        original=doc.reversal_of if doc.reversal_of_id else doc
        if original.kind!='bill':continue
        sign=-1 if doc.reversal_of_id else 1
        amount=money(sum((i.net for i in original.items.all()),ZERO)*original.fx*sign);total+=amount
        rows.append({'document':doc.pk,'number':doc.number,'date':str(doc.date),'supplier':original.party.name if original.party else 'Unassigned',
            'amount':str(amount),'currency':original.currency,'fx':str(original.fx)})
    return {'total':str(total),'rows':sorted(rows,key=lambda r:(r['date'],r['document']))}


class DetailedProfitLoss(AccountingAPIView):
    def get(self,request):
        return Response(detailed_profit_loss(request.query_params.get('start'),request.query_params.get('end'),request.query_params.get('customer')))
