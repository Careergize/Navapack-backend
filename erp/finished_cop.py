"""Finished-goods COP report based on the user's cop worksheet, not ledger valuation."""
import json
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import SharedEntry
from .finished_stock import FinishedStockSnapshot


@lru_cache(maxsize=1)
def reference_settings():
    # Exact, unique variant matches only; quantities and the example FX are never imported.
    return json.loads(Path(__file__).with_name('finished_cop_reference.json').read_text(encoding='utf-8'))


def product_settings(product, overrides):
    defaults = {key: product[field] for key, field in (
        ('averageWeight', 'averageWeight'), ('unitPrice', 'sellingPriceUgx'),
    ) if product[field] is not None}
    return {**defaults, **overrides.get(product['id'], reference_settings().get(product['id'], {}))}


def shared(key, default):
    entry = SharedEntry.objects.filter(pk=key).first()
    return entry.content if entry else default


def usd_rate(rates, as_of):
    eligible = [r for r in rates if r.get('currency') == 'USD' and r.get('targetCurrency', 'UGX') == 'UGX'
                and r.get('date', '') <= as_of and Decimal(str(r.get('rate', 0))).is_finite()
                and Decimal(str(r.get('rate', 0))) > 0]
    return max(enumerate(eligible), key=lambda pair: (pair[1]['date'], pair[0]))[1] if eligible else None


def calculate_cop(quantity, unit, settings, rate):
    def dec(value):
        return None if value is None else Decimal(str(value))
    def output(value):
        return None if value is None else str(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP))
    qty, weight, price = dec(quantity), dec(settings.get('averageWeight')), dec(settings.get('unitPrice'))
    if unit.lower() == 'kg':
        weight = Decimal(1)
    elif weight is not None and weight <= 0:
        # Zero weight in the source sheet is an unrecorded conversion, not a weightless carton.
        weight = None
    vat = settings.get('vatApplicable', True)
    led_applies = settings.get('ledApplicable', False)
    margin_percent = dec(settings.get('marginPercent'))
    without_vat = price / Decimal('1.18') if price is not None and vat else price
    total_kg = qty * weight if qty is not None and weight is not None else None
    price_kg = price / weight if price is not None and weight is not None and weight > 0 else None
    led = Decimal(0) if not led_applies else (
        max(without_vat * Decimal('.025'), Decimal(70) * weight / 1000 * Decimal(str(rate['rate'])))
        if without_vat is not None and weight is not None and rate else None)
    margin = without_vat * margin_percent / 100 if without_vat is not None and margin_percent is not None else None
    cop = without_vat - led - margin if without_vat is not None and led is not None and margin is not None else None
    missing = []
    if price is None: missing.append('Selling price')
    if weight is None: missing.append('Average weight')
    if margin_percent is None: missing.append('Margin %')
    if led_applies and not rate: missing.append('USD rate in Masters')
    if qty is None: missing.append('Opening stock')
    return {'quantity': output(qty), 'averageWeight': output(weight), 'totalKG': output(total_kg),
            'unitPrice': output(price), 'pricePerKG': output(price_kg), 'withoutVAT': output(without_vat),
            'led': output(led), 'margin': output(margin), 'cop': output(cop),
            'totalCOP': output(cop * qty if cop is not None and qty is not None else None), 'missing': missing}


class FinishedCOP(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        as_of = request.query_params.get('date', timezone.localdate().isoformat())
        try:
            if date.fromisoformat(as_of).isoformat() != as_of: raise ValueError()
        except (ValueError, TypeError):
            raise serializers.ValidationError('Use a valid report date.')
        # Reuse stock permissions and the canonical purchase/GRN receipt sources.
        snapshot = FinishedStockSnapshot().get(request).data
        ledger = shared('inventory-ledger', {'movements': []})
        movements = [m for m in ledger['movements'] if not m.get('purchaseOrderId')] + snapshot['receipts']
        deltas = {}
        for movement in movements:
            if movement['date'] <= as_of:
                key = (movement['productId'], movement['unit'])
                deltas[key] = deltas.get(key, Decimal(0)) + Decimal(str(movement['quantity'])) * (1 if movement['type'] == 'IN' else -1)
        overrides = shared('finished-cop-settings', {})
        rate = usd_rate(shared('exchange-rates', []), as_of)
        rows = []
        for product in snapshot['products']:
            quantity = None if product['openingStock'] is None or product['openingDate'] > as_of else Decimal(str(product['openingStock'])) + deltas.get((product['id'], product['unit']), Decimal(0))
            settings = product_settings(product, overrides)
            rows.append({'productId': product['id'], 'settings': settings, **calculate_cop(quantity, product['unit'], settings, rate)})
        return Response({'date': as_of, 'currency': 'UGX', 'usdRate': rate, 'rows': rows})
