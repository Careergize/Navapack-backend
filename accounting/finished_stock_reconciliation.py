"""Read-only comparison of operational stock and the primary accounting book."""
from collections import Counter, defaultdict
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from erp.models import FinishedStockItem
from erp.operational_records import external_movements, shared

from .api import AccountingAPIView
from .models import Book, PostingEvent, StockValue, ValueMovement
from .scope import company_id


class FinishedStockReconciliation(AccountingAPIView):
    def get(self, request):
        if company_id() != 1:
            raise ValidationError('Operational Finished Goods reconcile against the primary accounting book.')
        today = timezone.localdate().isoformat()
        book = Book.objects.first()
        ledger = shared('inventory-ledger', {'movements': [], 'allocations': []})
        movements = [row for row in ledger['movements'] if not (row.get('purchaseOrderId') or row.get('goodsReceivedNoteId'))]
        deltas = defaultdict(Decimal)
        for movement in movements + external_movements():
            if movement['date'] <= today:
                qty = Decimal(str(movement['quantity']))
                key = (str(movement['productId']), movement['unit'])
                deltas[key] += qty if movement['type'] == 'IN' else -qty
        reserved = defaultdict(Decimal)
        for allocation in ledger['allocations']:
            if not allocation.get('released'):
                reserved[str(allocation['productId'])] += Decimal(str(allocation['quantity'])) - Decimal(str(allocation['dispatched']))
        valued = {row.item: row for row in StockValue.objects.filter(item__startswith='finished:')}
        future_quantities = dict(ValueMovement.objects.filter(
            stock_id__in=valued, document__date__gt=today,
        ).values('stock_id').annotate(total=Sum('quantity')).values_list('stock_id', 'total'))
        pending = Counter()
        dispatch_products = {row['id']: str(row['productId']) for row in ledger.get('dispatches', [])}
        for source, payload in PostingEvent.objects.filter(document__isnull=True, cancelled=False).values_list('source', 'payload'):
            event_date = payload.get('date')
            if isinstance(event_date, str) and event_date > today:
                continue
            item = payload.get('item', '')
            if source.startswith('dispatch-return:') and (product_id := dispatch_products.get(source.removeprefix('dispatch-return:'))):
                item = f'finished:{product_id}'
            if isinstance(item, str) and item.startswith('finished:'):
                pending[item] += 1
        result = []
        for product in FinishedStockItem.objects.all().order_by('name', 'pk'):
            item = f'finished:{product.pk}'
            stock = valued.pop(item, None)
            physical = product.opening_stock
            if physical is not None:
                physical = physical + deltas[(product.pk, product.unit)] if product.opening_date.isoformat() <= today else None
            held = reserved[product.pk]
            same_unit = stock is not None and stock.unit.strip().casefold() == product.unit.strip().casefold()
            posted = stock.quantity - future_quantities.get(item, Decimal(0)) if stock else None
            difference = physical - posted if same_unit and physical is not None else None
            issues = []
            if physical is None:
                issues.append('Unknown physical opening')
            if pending[item]:
                issues.append('Pending accounting postings')
            if not book:
                issues.append('Accounting book unavailable')
            elif stock is None and physical != 0:
                issues.append('No posted valuation')
            elif stock is not None and not same_unit:
                issues.append('Unit mismatch')
            elif difference:
                issues.append('Quantity mismatch')
            result.append({
                'id': product.pk, 'product': product.name, 'unit': product.unit, 'physical': physical,
                'reserved': held, 'available': physical - held if physical is not None else None,
                'posted': posted, 'postedUnit': stock.unit if stock else None, 'difference': difference,
                'pending': pending[item], 'issues': issues,
            })
        for item, stock in valued.items():
            result.append({'id': item.removeprefix('finished:'), 'product': 'Unmapped accounting item',
                           'unit': stock.unit, 'physical': None, 'reserved': None, 'available': None,
                           'posted': stock.quantity - future_quantities.get(item, Decimal(0)), 'postedUnit': stock.unit, 'difference': None,
                           'pending': pending[item], 'issues': ['Missing Finished Goods variant']})
        quantities = ('physical', 'reserved', 'available', 'posted', 'difference')
        for row in result:
            for field in quantities:
                if row[field] is not None:
                    row[field] = format(row[field].normalize(), 'f')
        return Response({'date': today, 'rows': result})
