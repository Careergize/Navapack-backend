"""Raw inventory exports; quantities retain their original units and unknown balances."""
import csv
import json
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from xml.sax.saxutils import escape
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.views import APIView
from .models import RawMaterial
from .views import require


def report_data(params):
    view = params.get('view', 'levels')
    if view not in ('levels', 'movements', 'report', 'daily'):
        raise serializers.ValidationError('Invalid raw material view.')
    direction = params.get('movement_type', 'all')
    if direction not in ('all', 'IN', 'OUT'):
        raise serializers.ValidationError('Invalid movement type.')
    try:
        ids = json.loads(params.get('material_ids', '[]'))
        if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids):
            raise ValueError()
    except (ValueError, TypeError):
        raise serializers.ValidationError('Invalid material selection.')
    start = end = None
    if view == 'report':
        try:
            month = params.get('month', '')
            start = date.fromisoformat(month + '-01')
            if start.strftime('%Y-%m') != month:
                raise ValueError()
            end = start.replace(day=monthrange(start.year, start.month)[1])
        except (ValueError, TypeError):
            raise serializers.ValidationError('Use YYYY-MM for the reporting month.')
    if view == 'daily':
        try:
            start = date.fromisoformat(params.get('from', ''))
            end = date.fromisoformat(params.get('to', ''))
            day_count = (end - start).days + 1
            if not 1 <= day_count <= 366:
                raise ValueError()
        except (TypeError, ValueError):
            raise serializers.ValidationError('Choose a valid date range of up to 366 days.')
    items = RawMaterial.objects.filter(pk__in=ids).prefetch_related('movements').order_by('name', 'id')
    if view == 'movements':
        headers = ['Date', 'Material / Grade', 'Category', 'Source category', 'Type', 'Quantity', 'Unit', 'Reference', 'Remarks', 'Bags', 'kg per bag']
        records = [(m, item) for item in items for m in item.movements.all() if direction == 'all' or m.movement_type == direction]
        if 'movement_ids' in params:
            selected = params['movement_ids']
            if not isinstance(selected, list) or any(not isinstance(value, str) for value in selected):
                raise serializers.ValidationError('Invalid movement selection.')
            selected = set(selected)
            records = [(m, item) for m, item in records if m.pk in selected]
        records.sort(key=lambda pair: (pair[0].date, pair[0].pk), reverse=True)
        rows = [[m.date, item.name, item.get_category_display(), m.get_source_category_display() if m.source_category else 'Not recorded', m.movement_type, m.quantity, item.unit, m.reference, m.remarks, m.bag_count, m.kg_per_bag] for m, item in records]
    elif view == 'daily':
        days = [start + timedelta(days=index) for index in range(day_count)]
        headers = ['Material / Grade', 'Unit', 'Opening Stock', *(f'{day:%d/%m/%Y} {kind}' for day in days for kind in ('IN', 'OUT')), 'Closing Stock']
        rows = []
        for item in items:
            totals = {}
            earlier = Decimal(0)
            for movement in item.movements.all():
                if movement.date < start:
                    earlier += movement.quantity if movement.movement_type == 'IN' else -movement.quantity
                elif movement.date <= end:
                    key = (movement.date, movement.movement_type)
                    totals[key] = totals.get(key, Decimal(0)) + movement.quantity
            opening = None if item.opening_stock is None or start < item.opening_date else item.opening_stock + earlier
            closing = None if item.opening_stock is None or end < item.opening_date else item.opening_stock + earlier + sum(
                (quantity if kind == 'IN' else -quantity for (_, kind), quantity in totals.items()), Decimal(0))
            rows.append([item.name, item.unit, opening if opening is not None else 'Unknown',
                         *(totals.get((day, kind), Decimal(0)) for day in days for kind in ('IN', 'OUT')),
                         closing if closing is not None else 'Unknown'])
    else:
        headers = ['Material / Grade', 'Family', 'Opening date', 'Unit', 'Opening stock', 'Stock IN', 'Stock OUT', 'Closing stock' if start else 'Current stock', 'Status']
        rows = []
        for item in items:
            movements = list(item.movements.all())
            applicable = [m for m in movements if not start or start <= m.date <= end]
            incoming = sum((m.quantity for m in applicable if m.movement_type == 'IN'), Decimal(0))
            outgoing = sum((m.quantity for m in applicable if m.movement_type == 'OUT'), Decimal(0))
            opening = item.opening_stock
            if opening is not None and start:
                opening = None if start < item.opening_date else opening + sum((m.quantity if m.movement_type == 'IN' else -m.quantity for m in movements if m.date < start), Decimal(0))
            closing = None if opening is None else opening + incoming - outgoing
            status = 'Not recorded' if closing is None else 'Negative balance' if closing < 0 else 'Out of stock' if closing == 0 else 'Below minimum' if item.min_level is not None and closing < item.min_level else 'Stock in Hand'
            rows.append([item.name, item.family, item.opening_date, item.unit, opening, incoming, outgoing, closing, status])
    title = 'Raw Materials - ' + {'levels': 'Stock Levels', 'movements': 'Movements', 'report': 'Monthly Report', 'daily': 'Daily Movements'}[view]
    period = f'Period: {start:%d/%m/%Y} to {end:%d/%m/%Y}' if start else f'All recorded dates. Exported: {timezone.localdate():%d/%m/%Y}'
    return title, period, headers, rows


def csv_bytes(data):
    title, period, headers, rows = data
    output = StringIO(newline='')
    writer = csv.writer(output)
    def cell(value):
        if value is None:
            return ''
        if isinstance(value, date):
            return value.strftime('%d/%m/%Y')
        if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
            return "'" + value
        return value
    writer.writerow([title])
    writer.writerow([period])
    writer.writerow(['Quantities retain their individual units. Unknown balances are blank.'])
    writer.writerow(headers)
    writer.writerows([[cell(value) for value in row] for row in rows])
    return output.getvalue().encode('utf-8-sig')


def excel_bytes(data):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    title, period, headers, rows = data
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Raw Materials'
    sheet.append([title])
    sheet.append([period])
    sheet.append(['Current view and filters. Unknown balances remain blank. Quantities retain their individual units.'])
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    for cells in sheet:
        for cell in cells:
            cell.alignment = Alignment(vertical='top', wrap_text=True)
            if isinstance(cell.value, str):
                cell.data_type = 's'
            elif isinstance(cell.value, date):
                cell.number_format = 'dd/mm/yyyy'
            elif isinstance(cell.value, (Decimal, int, float)):
                cell.number_format = '#,##0.00####'
    for cell in sheet[4]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='19354D')
    for col, heading in enumerate(headers, 1):
        sheet.column_dimensions[get_column_letter(col)].width = 34 if heading in ('Material / Grade', 'Remarks') else 22
    sheet.freeze_panes = 'B5'
    sheet.auto_filter.ref = f'A4:{get_column_letter(len(headers))}{sheet.max_row}'
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def pdf_bytes(data):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, LongTable, TableStyle
    title, period, headers, rows = data
    output = BytesIO()
    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle('InventoryCell', parent=styles['BodyText'], fontSize=7, leading=9, splitLongWords=1)
    head_style = ParagraphStyle('InventoryHeader', parent=cell_style, textColor=colors.white, fontName='Helvetica-Bold')
    def display(value):
        if value is None:
            return 'Not recorded'
        if isinstance(value, date):
            return value.strftime('%d/%m/%Y')
        if isinstance(value, Decimal):
            return format(value, 'f').rstrip('0').rstrip('.') if '.' in format(value, 'f') else str(value)
        return str(value)
    widths = [64, 126, 65, 65, 34, 65, 30, 70, 140, 40, 55] if headers[0] == 'Date' else [165, 100, 68, 34, 70, 65, 65, 70, 133]
    # Fit to the printable landscape A4 width.
    widths = [w * (landscape(A4)[0] - 48) / sum(widths) for w in widths]
    cells = [[Paragraph(escape(h), head_style) for h in headers]]
    cells += [[Paragraph(escape(display(value)), cell_style) for value in row] for row in rows]
    if not rows:
        cells.append([Paragraph('No matching records.', cell_style)] + [''] * (len(headers) - 1))
    table = LongTable(cells, colWidths=widths, repeatRows=1, hAlign='LEFT')
    table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#19354D')), ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F1F5F9')]), ('GRID', (0, 0), (-1, -1), .25, colors.HexColor('#CBD5E1')), ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))
    story = [Paragraph(escape(title), styles['Heading1']), Paragraph(escape(period), styles['BodyText']), Paragraph('Current view and filters. Quantities retain their individual units. Unknown balances are not zero.', styles['BodyText']), Spacer(1, 12), table]
    def footer(canvas, doc):
        canvas.setFont('Helvetica', 8)
        canvas.drawString(24, 15, f'Raw Materials | Page {doc.page}')
    SimpleDocTemplate(output, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=24, bottomMargin=30).build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()


class RawInventoryExport(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return self.export(request, request.query_params)

    def post(self, request):
        return self.export(request, request.data)

    def export(self, request, params):
        require(request.user, 'view_rawmaterial')
        require(request.user, 'view_rawmovement')
        export = params.get('export')
        if export not in ('xlsx', 'csv', 'pdf'):
            raise serializers.ValidationError('Choose xlsx, csv or pdf.')
        if params.get('view') == 'daily' and export == 'pdf':
            raise serializers.ValidationError('Choose Excel or CSV for the daily report.')
        data = report_data(params)
        payload = {'xlsx': excel_bytes, 'csv': csv_bytes, 'pdf': pdf_bytes}[export](data)
        content_type = {'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'csv': 'text/csv; charset=utf-8', 'pdf': 'application/pdf'}[export]
        response = HttpResponse(payload, content_type=content_type)
        suffix = params.get('month', '') if params.get('view') == 'report' else timezone.localdate().isoformat()
        response['Content-Disposition'] = f'attachment; filename="raw-materials-{params.get("view", "levels")}-{suffix}.{export}"'
        return response
