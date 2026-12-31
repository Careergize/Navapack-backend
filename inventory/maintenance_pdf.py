from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from navapackbackend.date_display import display_date
from quotations.from_order import COMPANY


def job_pdf(job, print_images=None):
    stream = BytesIO()
    reference = f'MP-{job.pk:06d}'
    pdf = SimpleDocTemplate(stream, pagesize=A4, leftMargin=16*mm, rightMargin=16*mm,
                            topMargin=16*mm, bottomMargin=17*mm, title=reference)
    styles = getSampleStyleSheet()
    navy = colors.HexColor('#142344')
    styles['Heading2'].textColor = navy
    header = Table([[Paragraph('Machine Preventives / Maintenance Job Sheet', styles['Heading2'])]], colWidths=[177*mm])
    header.setStyle(TableStyle([('BOX', (0, 0), (-1, -1), .5, navy), ('ALIGN', (0, 0), (-1, -1), 'CENTER')]))
    company = []
    logo = Path(settings.QUOTATION_LOGO_PATH)
    if logo.is_file():
        image = Image(str(logo))
        image.drawHeight = image.imageHeight * (42*mm / image.imageWidth)
        image.drawWidth = 42*mm
        company.append(image)
    company += [
        Paragraph(escape(COMPANY['tradingName']), styles['Heading2']),
        Paragraph(escape(COMPANY['legalName']), styles['BodyText']),
        Paragraph(escape(COMPANY['address']).replace('\n', '<br/>'), styles['BodyText']),
        Paragraph(escape(f"{COMPANY['telephone']} ? {COMPANY['email']}"), styles['BodyText']),
        Paragraph(escape(f"TIN: {COMPANY['tin']}"), styles['BodyText']),
    ]
    metadata = [
        Paragraph('Maintenance Job Sheet', styles['Heading2']),
        Paragraph(reference, styles['BodyText']),
        Paragraph('Issued: ' + display_date(timezone.localdate(job.issued_at)), styles['BodyText']),
        Paragraph('Status: ' + ('Completed' if job.completed_at else 'Issued'), styles['BodyText']),
    ]
    identity = Table([[company, metadata]], colWidths=[112*mm, 65*mm])
    identity.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'),
                                 ('LINEBELOW', (0, 0), (-1, -1), .6, navy),
                                 ('BOTTOMPADDING', (0, 0), (-1, -1), 10)]))
    content = [header, Spacer(1, 5*mm), identity, Spacer(1, 5*mm)]

    def table(headers, rows, widths):
        cells = [[Paragraph(escape(str(value)).replace('\n', '<br/>'), styles['BodyText'])
                  for value in row] for row in [headers, *rows]]
        grid = Table(cells, colWidths=[w*mm for w in widths], repeatRows=1, splitInRow=1)
        grid.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e9edf2')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BOTTOMPADDING', (0, 1), (-1, -1), 12),
        ]))
        content.extend([grid, Spacer(1, 5*mm)])

    info = job.machine_snapshot
    content.append(Paragraph('Work type: ' + escape(job.work_type), styles['BodyText']))
    content.append(Spacer(1, 3*mm))
    table(['Machine', 'Type', 'Department', 'Assigned to'],
          [[info['name'], info['type'], info['department'], job.assigned_to]], [47, 36, 44, 50])
    table(['Work to perform', 'Done', 'Findings / work performed'],
          [[task['work'], 'Yes' if task.get('done') else '', task.get('remarks', '')] for task in job.tasks],
          [72, 18, 87])
    rows = [[m['kind'], m['code'] + ' / ' + m['name'], m['unit'], m['planned'], m.get('actual', '')]
            for m in job.materials]
    if not job.completed_at:
        rows.extend([[''] * 5 for _ in range(2)])
    table(['Register', 'Material code / name', 'Unit', 'Planned', 'Used'], rows, [29, 75, 23, 25, 25])
    table(['Technician name / signature', 'Service date', 'Clerk / received by'],
          [[job.signed_by, display_date(job.service_date) if job.service_date else '',
            job.completed_by.username if job.completed_by else '']], [77, 42, 58])
    content.append(Paragraph('Issued by ' + escape(job.issued_by.username), styles['BodyText']))

    content.append(Spacer(1, 4*mm))
    print_images = print_images or {}
    sign_row = [Image(print_images[key], width=65*mm, height=19*mm, kind='proportional')
                if key in print_images else Spacer(1, 19*mm) for key in ('signature', 'seal')]
    sign_off = Table([['Authorized signature', 'Company seal'], sign_row], colWidths=[88*mm, 89*mm])
    sign_off.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                                  ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
    content.append(sign_off)

    def footer(canvas, doc):
        canvas.drawString(16*mm, 10*mm, f'{reference}   |   Page {doc.page}')

    pdf.build(content, onFirstPage=footer, onLaterPages=footer)
    stream.seek(0)
    return stream
