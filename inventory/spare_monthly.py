"""Date-based spare balances and explicit effective-date unit prices."""
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal, localcontext
from io import BytesIO
from django.utils import timezone
from django.http import HttpResponse
from rest_framework import serializers
from .catalog_models import SpareUnitPrice


def closing_amount(price, quantity):
    with localcontext() as context:
        context.prec = 64
        return str((price * quantity).quantize(Decimal('0.01')))


def record_price(item, data, actor):
    from .catalogue_service import serialized, audit
    class Input(serializers.Serializer):
        request_id = serializers.UUIDField()
        date = serializers.DateField()
        price = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=0)
    @serialized
    def save():
        form = Input(data=data)
        form.is_valid(raise_exception=True)
        value = form.validated_data
        if value['date'] > timezone.localdate():
            raise serializers.ValidationError({'date': 'Future unit price dates are not allowed.'})
        existing = SpareUnitPrice.objects.filter(request_id=value['request_id']).first()
        if existing:
            if existing.item_id != item.pk or existing.created_by_id != actor.pk or existing.date != value['date'] or existing.price != value['price']:
                raise serializers.ValidationError('Price request ID already used with different details.')
            return existing, False
        price = SpareUnitPrice.objects.create(item=item, created_by=actor, **value)
        audit(item, actor, 'Dated Unit Price Recorded', None, {'date': price.date.isoformat(), 'price': str(price.price)}, str(price.pk))
        return price, True
    return save()


def monthly_ledger(items, month):
    try:
        start = date.fromisoformat(month + '-01')
        if start.strftime('%Y-%m') != month:
            raise ValueError()
    except (ValueError, TypeError):
        raise serializers.ValidationError({'month': 'Use YYYY-MM.'})
    end = start.replace(day=monthrange(start.year, start.month)[1])
    rows, transactions = [], []
    for item in items:
        movements = list(item.movements.all())
        undated = any(m.date is None for m in movements)
        relevant = [m for m in movements if m.date is not None and m.date <= end]
        opening = next((m for m in relevant if m.is_opening), None)
        known = opening is not None and not undated
        before = [m for m in relevant if not m.is_opening and m.date < start]
        during = [m for m in relevant if not m.is_opening and m.date >= start]
        opening_qty = opening.quantity + sum((m.quantity if m.movement_type == 'IN' else -m.quantity for m in before), Decimal(0)) if known else None
        received = sum((m.quantity for m in during if m.movement_type == 'IN'), Decimal(0))
        issued = sum((m.quantity for m in during if m.movement_type == 'OUT'), Decimal(0))
        closing = opening_qty + received - issued if known else None
        # Prices are dated facts; do not apply today's editable master price to old months.
        prices = [(p.date, p.created_at, p.price, 'Dated unit price') for p in item.unit_prices.all() if p.date <= end]
        prices += [(m.date, m.created_at, m.unit_cost, 'Stock IN') for m in relevant if m.movement_type == 'IN' and m.unit_cost is not None]
        latest = max(prices, key=lambda p: (p[0], p[1])) if prices else None
        price = latest[2] if latest else None
        row = {'id': str(item.pk), 'code': item.code, 'name': item.name, 'category': item.category, 'unit': item.unit,
               'opening_date': opening.date.isoformat() if opening else None,
               'opening_quantity': None if opening_qty is None else str(opening_qty), 'stock_in': str(received), 'stock_out': str(issued),
               'closing_quantity': None if closing is None else str(closing), 'unit_price': None if price is None else str(price),
               'price_date': latest[0].isoformat() if latest else None, 'price_source': latest[3] if latest else None,
               'total_amount': closing_amount(price, closing) if price is not None and closing is not None else None,
               'status': 'Undated historical movements' if undated else 'Opening not established for this month' if not known else 'Price missing' if price is None else 'Complete'}
        rows.append(row)
        for movement in sorted(movements, key=lambda m: (m.date or date.min, m.created_at, str(m.pk))):
            if movement.date is None or start <= movement.date <= end:
                transactions.append({'id': str(movement.pk), 'item_code': item.code, 'item_name': item.name,
                    'date': movement.date.isoformat() if movement.date else None, 'recorded_at': movement.created_at.isoformat(),
                    'type': 'Opening' if movement.is_opening else movement.movement_type, 'quantity': str(movement.quantity),
                    'unit': movement.unit, 'unit_price': str(movement.unit_cost) if movement.unit_cost is not None else None,
                    'reference': movement.transaction_reference or movement.reference, 'remarks': movement.remarks})
    return {'month': month, 'date_from': start.isoformat(), 'date_to': end.isoformat(), 'rows': rows, 'transactions': transactions,
            'total_known_amount': str(sum((Decimal(r['total_amount']) for r in rows if r['total_amount'] is not None), Decimal(0))),
            'incomplete_items': sum(r['status'] != 'Complete' for r in rows),
            'price_policy': 'Latest dated unit price or priced receipt on/before month end. Amount = unit price × closing quantity.'}


def export_ledger(report):
    # Reuse the deployed ERP's Excel dependency, with typed dates/numbers and literal text.
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Monthly spares'
    sheet.append(['Monthly spares ledger', report['month']])
    sheet.append(['Closing = Opening + IN − OUT. Next month opening carries forward automatically.'])
    sheet.append([report['price_policy']])
    sheet.append(['Known closing amount', Decimal(report['total_known_amount']), 'Incomplete items', report['incomplete_items'], 'Unknown balances/prices stay blank.'])
    sheet.append(['Code', 'Spare item', 'Category', 'Unit', 'Opening date', 'Opening quantity', 'IN', 'OUT', 'Closing quantity', 'Price per unit', 'Price date', 'Total amount', 'Status'])
    for row in report['rows']:
        sheet.append([row['code'], row['name'], row['category'], row['unit'], date.fromisoformat(row['opening_date']) if row['opening_date'] else None,
            *[Decimal(row[k]) if row[k] is not None else None for k in ('opening_quantity', 'stock_in', 'stock_out', 'closing_quantity', 'unit_price')],
            date.fromisoformat(row['price_date']) if row['price_date'] else None,
            Decimal(row['total_amount']) if row['total_amount'] is not None else None, row['status']])
    detail = workbook.create_sheet('Dated transactions')
    detail.append(['Spares transactions', report['month']])
    detail.append(['Undated legacy rows are included and flagged; recorded timestamp does not replace their missing business date.'])
    detail.append(['Code', 'Spare item', 'Date', 'Type', 'Quantity', 'Unit', 'Unit price', 'Reference', 'Recorded at', 'Remarks'])
    for row in report['transactions']:
        detail.append([row['item_code'], row['item_name'], date.fromisoformat(row['date']) if row['date'] else None, row['type'], Decimal(row['quantity']), row['unit'], Decimal(row['unit_price']) if row['unit_price'] is not None else None, row['reference'], datetime.fromisoformat(row['recorded_at']).strftime('%d/%m/%Y %H:%M:%S %z'), row['remarks']])
    for ws, header, numeric, dates in [(sheet, 5, [6, 7, 8, 9, 10, 12], [5, 11]), (detail, 3, [5, 7], [3])]:
        ws.freeze_panes = f'C{header + 1}'
        ws.auto_filter.ref = f'A{header}:{get_column_letter(ws.max_column)}{ws.max_row}'
        ws.sheet_view.showGridLines = False
        for column in range(1, ws.max_column + 1):
            ws.column_dimensions[get_column_letter(column)].width = 23 if column > 1 else 20
        ws.column_dimensions['B'].width = 36
        for cells in ws:
            for cell in cells:
                cell.font = Font(name='Calibri', size=11)
                cell.alignment = Alignment(vertical='top', wrap_text=True)
                if isinstance(cell.value, str):
                    cell.data_type = 's'  # Treat client names/remarks as text, never Excel formulas.
                if cell.row > header and cell.column in numeric:
                    cell.number_format = '#,##0.00####'
                if cell.row > header and ((ws == sheet and cell.column in [10, 12]) or (ws == detail and cell.column == 7)):
                    cell.number_format = '#,##0.00'
                if cell.row > header and cell.column in dates:
                    cell.number_format = 'dd/mm/yyyy'
        for cell in ws[header]:
            cell.fill = PatternFill('solid', fgColor='E2E8F0')
            cell.font = Font(name='Calibri', bold=True, size=11)
        ws.row_dimensions[header].height = 32
        ws.print_title_rows = f'1:{header}'
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.orientation = 'landscape'
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
    sheet['B4'].number_format = '#,##0.00'
    data = BytesIO()
    workbook.save(data)
    response = HttpResponse(data.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="spares-{report["month"]}.xlsx"'
    return response
