from io import BytesIO
from xml.sax.saxutils import escape

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from navapackbackend.date_display import display_date


def job_pdf(job):
    stream = BytesIO()
    reference = f'MP-{job.pk:06d}'
    pdf = SimpleDocTemplate(stream, pagesize=A4, leftMargin=16*mm, rightMargin=16*mm,
                            topMargin=16*mm, bottomMargin=17*mm, title=reference)
    styles = getSampleStyleSheet()
    content = [Paragraph('Maintenance job sheet', styles['Title'])]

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
    table(['Job sheet', 'Work type', 'Issued', 'Status'],
          [[reference, job.work_type, display_date(timezone.localdate(job.issued_at)),
            'Completed' if job.completed_at else 'Issued']], [37, 57, 43, 40])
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

    def footer(canvas, doc):
        canvas.drawString(16*mm, 10*mm, f'{reference}   |   Page {doc.page}')

    pdf.build(content, onFirstPage=footer, onLaterPages=footer)
    stream.seek(0)
    return stream
