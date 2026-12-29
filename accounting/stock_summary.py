"""Period stock balances from posted inventory evidence."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from calendar import monthrange
from .api import AccountingAPIView
from .models import Book
from .stock_models import StockEntry, StockMaster, StockProduct
from .services import day, require, ZERO
from .views import access
from rest_framework.response import Response


def empty_balance():
    return {'quantity': ZERO, 'value': ZERO}


def snapshot_balance(snapshot):
    return {'quantity': sum((Decimal(r['quantity']) for r in snapshot), ZERO),
            'value': sum((Decimal(r['value']) for r in snapshot), ZERO)}


def period_balance(entries, start, end):
    opening = empty_balance()
    inward, outward = empty_balance(), empty_balance()
    profit = ZERO
    gross_outward = consumption = sales = ZERO
    closing = empty_balance()
    for e in entries:
        if e.date > end:
            break
        closing = snapshot_balance(e.snapshot)
        if e.date < start or (e.kind == 'opening' and e.date == start):
            opening = closing.copy()
            continue
        kind = e.kind
        if kind in {'opening', 'receipt', 'journal-in', 'sales-return', 'additional-cost'} or (kind == 'physical' and e.quantity > 0):
            inward['quantity'] += abs(e.quantity)
            inward['value'] += abs(e.value)
        elif kind in {'delivery', 'purchase-return', 'journal-out'} or (kind == 'physical' and e.quantity < 0):
            outward['quantity'] += abs(e.quantity)
            outward['value'] += abs(e.value)
            gross_outward += e.revenue if kind == 'delivery' else abs(e.value)
        if kind == 'delivery':
            profit += e.revenue - e.value
            sales += e.revenue
            consumption += e.value
        elif kind == 'sales-return':
            profit += e.revenue + e.value
            sales += e.revenue
            consumption -= e.value
    return {'opening': opening, 'inward': inward, 'outward': outward, 'closing': closing, 'profit': profit,
            'grossOutward': gross_outward, 'consumption': consumption, 'sales': sales}


def total_balances(rows):
    result = {key: empty_balance() for key in ('opening', 'inward', 'outward', 'closing')}
    result['profit'] = ZERO
    result.update(grossOutward=ZERO, consumption=ZERO, sales=ZERO)
    units = {r['unit'] for r in rows if any(r[k]['quantity'] for k in ('opening', 'inward', 'outward', 'closing'))}
    for r in rows:
        for k in ('opening', 'inward', 'outward', 'closing'):
            result[k]['quantity'] += r[k]['quantity']
            result[k]['value'] += r[k]['value']
        result['profit'] += r['profit']
        for k in ('grossOutward', 'consumption', 'sales'):
            result[k] += r[k]
    result['unit'] = next(iter(units)) if len(units) == 1 else ''
    if len(units) != 1:
        for k in ('opening', 'inward', 'outward', 'closing'):
            result[k]['quantity'] = None
    return result


def serialize_balances(row):
    result = dict(row)
    for k in ('opening', 'inward', 'outward', 'closing'):
        b = row[k]
        q, v = b['quantity'], b['value']
        result[k] = {'quantity': str(q) if q is not None else None, 'value': str(v),
                     'rate': str(v / q) if q else None}
    result['profit'] = str(row['profit'])
    for k in ('grossOutward', 'consumption', 'sales'):
        result[k] = str(row[k])
    return result


def intervals(start, end, frequency):
    current = start
    while current <= end:
        if frequency == 'daily':
            last = current
        elif frequency in {'weekly', 'fortnightly'}:
            days = (7 if frequency == 'weekly' else 14) - 1
            last = min(end, current + timedelta(days=days))
        else:
            months = {'monthly': 1, 'quarterly': 3, 'half-yearly': 6}[frequency]
            index = current.year * 12 + current.month - 1
            final = (index // months + 1) * months - 1
            year, month = divmod(final, 12)
            last = min(end, current.replace(year=year, month=month+1, day=monthrange(year, month+1)[1]))
        yield current, last
        current = last + timedelta(days=1)


class StockSummary(AccountingAPIView):
    def get(self, request):
        access(request.user)
        book = Book.objects.get()
        start = day(request.query_params.get('start', str(book.start_date)))
        end = day(request.query_params.get('end', str(start)))
        require(start <= end, 'The report start date must precede the end date.')
        frequency = request.query_params.get('interval', '')
        item = request.query_params.get('item')
        if item:
            require(item.isdigit() and StockProduct.objects.filter(pk=int(item)).exists(), 'Select an existing stock item.')
        require(frequency in {'', 'daily', 'weekly', 'fortnightly', 'monthly', 'quarterly', 'half-yearly'}, 'Choose a valid report view.')
        require(not frequency or (end-start).days <= (366 if frequency == 'daily' else 3660), 'Choose a shorter period for this view.')
        entries = defaultdict(list)
        for e in StockEntry.objects.filter(date__lte=end).order_by('date', 'pk'):
            entries[e.product_id].append(e)
        groups = list(StockMaster.objects.filter(kind='group').values('id', 'name', 'alias', 'parent_id'))
        categories = list(StockMaster.objects.filter(kind='category').values('id', 'name', 'alias', 'parent_id'))
        filters = {}
        for param, masters in (('group', groups), ('category', categories)):
            selected = request.query_params.get(param)
            if not selected: continue
            if param == 'group' and selected == 'ungrouped':
                filters['groupId'] = {None}
                continue
            require(selected.isdigit() and any(g['id'] == int(selected) for g in masters), 'Select an existing stock group or category.')
            ids = {int(selected)}
            while request.query_params.get('direct') != '1':
                expanded = ids | {g['id'] for g in masters if g['parent_id'] in ids}
                if expanded == ids: break
                ids = expanded
            filters[param+'Id'] = ids
        products = []
        raw = []
        for p in StockProduct.objects.select_related('unit', 'group', 'category').order_by('name', 'pk'):
            if item and p.pk != int(item): continue
            if 'groupId' in filters and p.group_id not in filters['groupId']: continue
            if 'categoryId' in filters and p.category_id not in filters['categoryId']: continue
            row = {'id': p.pk, 'name': p.name, 'alias': p.alias, 'groupId': p.group_id,
                   'categoryId': p.category_id, 'unit': p.unit.name,
                   **period_balance(entries[p.pk], start, end)}
            row['hasBalance'] = any(row[k]['quantity'] or row[k]['value'] for k in ('opening', 'inward', 'outward', 'closing'))
            raw.append(row)
            products.append(serialize_balances(row))
        periods = []
        if frequency:
            for first, last in intervals(start, end, frequency):
                balances = [{**r, **period_balance(entries[r['id']], first, last)} for r in raw]
                periods.append({'start': str(first), 'end': str(last), **serialize_balances(total_balances(balances))})
        def grouped(masters, field):
            result = []
            for master in masters:
                descendants = {master['id']}
                while True:
                    expanded = descendants | {m['id'] for m in masters if m['parent_id'] in descendants}
                    if expanded == descendants: break
                    descendants = expanded
                members = [r for r in raw if r[field] in descendants]
                result.append({**master, **serialize_balances(total_balances(members)),
                               'hasBalance': any(r['hasBalance'] for r in members)})
            return result
        vouchers = []
        if item and request.query_params.get('vouchers') == '1':
            for e in entries[int(item)]:
                if e.date < start or e.kind == 'opening': continue
                inward, outward = empty_balance(), empty_balance()
                if e.kind in {'receipt', 'journal-in', 'sales-return', 'additional-cost'} or (e.kind == 'physical' and e.quantity > 0):
                    inward = {'quantity': abs(e.quantity), 'value': abs(e.value)}
                elif e.kind in {'delivery', 'purchase-return', 'journal-out'} or (e.kind == 'physical' and e.quantity < 0):
                    outward = {'quantity': abs(e.quantity), 'value': abs(e.value)}
                closing = snapshot_balance(e.snapshot)
                vouchers.append({'id': e.pk, 'date': str(e.date), 'number': e.number, 'kind': e.kind,
                                 'particulars': e.notes or e.get_kind_display(),
                                 'document': e.voucher_id or e.document_id,
                                 'inward': {k: str(v) for k, v in inward.items()},
                                 'outward': {k: str(v) for k, v in outward.items()},
                                 'closing': {k: str(v) for k, v in closing.items()}})
        return Response({'company': book.company, 'currency': book.currency, 'fiscalMonth': book.fiscal_month, 'vouchers': vouchers, 'start': str(start), 'end': str(end),
                         'products': products, 'groups': grouped(groups, 'groupId'), 'categories': grouped(categories, 'categoryId'),
                         'total': serialize_balances(total_balances(raw)), 'periods': periods})
