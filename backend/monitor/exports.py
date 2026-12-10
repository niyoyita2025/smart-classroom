"""Reports built from the database: Excel (.xlsx) and PDF.

Every figure comes from a query at download time. Blank cells mean "no value": a missing measurement
or a device that never reported is never written as zero.
"""
import io
from datetime import datetime
from xml.sax.saxutils import escape

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .models import Device, DeviceConnectionLog, Incident, MaintenanceRequest, SensorReading, SystemSettings

MAX_ROWS = 20000          # limit for one download, so a huge request cannot exhaust memory
PDF_ROW_LIMIT = 1500      # PDFs stay readable; Excel carries the full data

NAVY = colors.HexColor('#14243A')
BLUE = colors.HexColor('#2563EB')
TEAL = colors.HexColor('#0D9488')
ZEBRA = colors.HexColor('#F4F7FB')

REPORTS = {
    'incidents': {
        'title': 'Emergency and incident records',
        'columns': [
            ('code', 'Reference'), ('detected', 'Detected'), ('resolved', 'Resolved'), ('duration', 'Duration (min)'),
            ('room', 'Room'), ('category', 'Emergency type'), ('severity', 'Severity'), ('status', 'Status'),
            ('problem', 'Description'), ('sensor', 'Sensor'), ('actual', 'Actual'), ('expected', 'Expected range'),
            ('responsible', 'Responsible person'), ('raised_by', 'Raised by'), ('acknowledged', 'Acknowledged by'),
            ('acked_at', 'Acknowledged at'), ('responded', 'Responded by'), ('responded_at', 'Responded at'),
            ('resolved_by', 'Resolved by'), ('auto', 'Closed automatically'), ('source', 'Data source'),
            ('notes', 'Investigation notes'), ('resolution', 'Resolution note'),
        ],
        'pdf': ['code', 'detected', 'resolved', 'room', 'category', 'severity', 'status', 'problem', 'actual',
                'responsible', 'responded', 'resolved_by'],
    },
    'readings': {
        'title': 'Sensor measurement report',
        'columns': [
            ('timestamp', 'Measured at'), ('room', 'Room'), ('device', 'Device'), ('source', 'Data source'),
            ('temperature', 'Temperature (°C)'), ('humidity', 'Humidity (%RH)'), ('light', 'Light (lux)'),
            ('noise', 'Noise (dB(A))'), ('air_quality', 'CO₂ (ppm)'), ('pm25', 'PM2.5 (µg/m³)'),
            ('voc_index', 'VOC index'), ('occupied', 'People present'), ('comfort', 'Comfort score'),
            ('rule_status', 'Condition'),
        ],
        'pdf': ['timestamp', 'room', 'temperature', 'humidity', 'light', 'noise', 'air_quality', 'comfort',
                'rule_status'],
    },
    'devices': {
        'title': 'IoT device connection status',
        'columns': [
            ('device_id', 'Device ID'), ('room', 'Room'), ('ssid', 'Wi-Fi network'), ('ip', 'IP address'),
            ('mac', 'MAC address'), ('status', 'Connection status'), ('rssi', 'Wi-Fi signal (dBm)'),
            ('last_seen', 'Last communication'), ('firmware', 'Firmware'), ('readings', 'Readings received'),
            ('buffered', 'Re-sent after outage'),
        ],
        'pdf': ['device_id', 'room', 'ssid', 'ip', 'status', 'rssi', 'last_seen', 'readings', 'buffered'],
    },
    'connections': {
        'title': 'IoT connection and offline events',
        'columns': [
            ('time', 'Time'), ('device', 'Device'), ('room', 'Room'), ('event', 'Event'), ('detail', 'Detail'),
        ],
        'pdf': ['time', 'device', 'room', 'event', 'detail'],
    },
    'maintenance': {
        'title': 'Room maintenance report',
        'columns': [
            ('created', 'Requested'), ('room', 'Room'), ('title', 'Request'), ('description', 'Details'),
            ('priority', 'Priority'), ('status', 'Status'), ('assigned_to', 'Assigned staff'),
            ('due_date', 'Due date'), ('requested_by', 'Requested by'), ('resolution', 'Resolution'),
        ],
        'pdf': ['created', 'room', 'title', 'priority', 'status', 'assigned_to', 'due_date', 'resolution'],
    },
}


def _local(dt):
    return timezone.localtime(dt).strftime('%Y-%m-%d %H:%M') if dt else ''


def _yes_no(value):
    if value is None:
        return ''
    return 'Yes' if value else 'No'


def _number(value, digits=1):
    return '' if value is None else round(float(value), digits)


def incident_rows(qs):
    for inc in qs.iterator(chunk_size=500):
        yield {
            'code': inc.code, 'detected': _local(inc.detected_at), 'resolved': _local(inc.resolved_at),
            'duration': round(inc.duration.total_seconds() / 60, 1), 'room': inc.classroom.code,
            'category': inc.get_category_display(), 'severity': inc.get_severity_display(),
            'status': inc.get_status_display(), 'problem': inc.problem, 'sensor': inc.sensor_name,
            'actual': '' if inc.actual_value is None else f'{inc.actual_value:g} {inc.unit}',
            'expected': '' if inc.expected_min is None else f'{inc.expected_min:g}–{inc.expected_max:g} {inc.unit}',
            'responsible': str(inc.responsible) if inc.responsible else '',
            'raised_by': inc.issued_by.get_username() if inc.issued_by else 'automatic',
            'acknowledged': inc.acknowledged_by.get_username() if inc.acknowledged_by else '',
            'acked_at': _local(inc.acknowledged_at),
            'responded': inc.responded_by.get_username() if inc.responded_by else '',
            'responded_at': _local(inc.responded_at),
            'resolved_by': inc.resolved_by.get_username() if inc.resolved_by else '',
            'auto': _yes_no(inc.resolved_automatically) if inc.resolved_at else '',
            'source': inc.source, 'notes': inc.notes, 'resolution': inc.resolution_note,
        }


def reading_rows(qs):
    for r in qs.iterator(chunk_size=500):
        yield {
            'timestamp': _local(r.timestamp), 'room': r.classroom.code,
            'device': r.device.device_id if r.device else '', 'source': r.source,
            'temperature': _number(r.temperature), 'humidity': _number(r.humidity, 0),
            'light': _number(r.light, 0), 'noise': _number(r.noise, 1), 'air_quality': _number(r.air_quality, 0),
            'pm25': _number(r.pm25), 'voc_index': _number(r.voc_index, 0), 'occupied': _yes_no(r.occupied),
            'comfort': r.comfort_score, 'rule_status': r.rule_status,
        }


def device_rows(qs):
    for d in qs.iterator():
        yield {
            'device_id': d.device_id, 'room': d.classroom.code if d.classroom else '', 'ssid': d.ssid,
            'ip': d.ip_address or '', 'mac': d.mac_address,
            'status': 'Online' if d.online else 'Offline', 'rssi': d.rssi if d.rssi is not None else '',
            'last_seen': _local(d.last_seen), 'firmware': d.firmware,
            'readings': d.readings_count, 'buffered': d.buffered_count,
        }


def connection_rows(qs):
    for c in qs.iterator(chunk_size=500):
        yield {
            'time': _local(c.created_at), 'device': c.device.device_id,
            'room': c.device.classroom.code if c.device.classroom else '',
            'event': c.get_event_display(), 'detail': c.detail,
        }


def maintenance_rows(qs):
    for task in qs.iterator(chunk_size=500):
        yield {
            'created': _local(task.created_at), 'room': task.classroom.code,
            'title': task.title, 'description': task.description,
            'priority': task.get_priority_display(), 'status': task.get_status_display(),
            'assigned_to': task.assigned_to, 'due_date': task.due_date.isoformat() if task.due_date else '',
            'requested_by': task.requested_by.get_username() if task.requested_by else '',
            'resolution': task.resolution,
        }


def _date_filter(qs, field, date_from, date_to):
    if date_from:
        qs = qs.filter(**{f'{field}__date__gte': date_from})
    if date_to:
        qs = qs.filter(**{f'{field}__date__lte': date_to})
    return qs


def build(report, f):
    """Return (rows, total_count) for the report and filters `f` (a dict from ReportForm.cleaned_data)."""
    room, date_from, date_to = f.get('room'), f.get('date_from'), f.get('date_to')
    if report == 'incidents':
        qs = Incident.objects.select_related('classroom', 'responsible', 'issued_by', 'acknowledged_by',
                                             'responded_by', 'resolved_by')
        if room:
            qs = qs.filter(classroom=room)
        qs = _date_filter(qs, 'detected_at', date_from, date_to)
        for key, field in (('category', 'category'), ('severity', 'severity'), ('source', 'source')):
            if f.get(key):
                qs = qs.filter(**{field: f[key]})
        qs = qs.order_by('-detected_at')
        rows = incident_rows(qs)
    elif report == 'readings':
        qs = SensorReading.objects.select_related('classroom', 'device')
        if room:
            qs = qs.filter(classroom=room)
        qs = _date_filter(qs, 'timestamp', date_from, date_to)
        if f.get('source'):
            qs = qs.filter(source=f['source'])
        if f.get('parameter'):
            qs = qs.filter(**{f"{f['parameter']}__isnull": False})
        qs = qs.order_by('-timestamp')
        rows = reading_rows(qs)
    elif report == 'devices':
        qs = Device.objects.select_related('classroom')
        if room:
            qs = qs.filter(classroom=room)
        qs = _date_filter(qs, 'last_seen', date_from, date_to).order_by('device_id')
        rows = device_rows(qs)
        if f.get('device_status'):
            wanted = f['device_status'] == 'online'
            rows = (r for r in rows if (r['status'] == 'Online') == wanted)
    elif report == 'connections':
        qs = DeviceConnectionLog.objects.select_related('device__classroom')
        if room:
            qs = qs.filter(device__classroom=room)
        qs = _date_filter(qs, 'created_at', date_from, date_to).order_by('-created_at')
        rows = connection_rows(qs)
    elif report == 'maintenance':
        qs = MaintenanceRequest.objects.select_related('classroom', 'requested_by')
        if room:
            qs = qs.filter(classroom=room)
        qs = _date_filter(qs, 'created_at', date_from, date_to).order_by('-created_at')
        rows = maintenance_rows(qs)
    else:
        raise ValueError(f'unknown report {report}')
    return rows


def _collect(rows):
    collected = []
    for row in rows:
        collected.append(row)
        if len(collected) > MAX_ROWS:
            break
    truncated = len(collected) > MAX_ROWS
    return collected[:MAX_ROWS], truncated


def describe_filters(f):
    parts = []
    if f.get('room'):
        parts.append(f"Room {f['room'].code}")
    if f.get('date_from') or f.get('date_to'):
        parts.append(f"Dates {f.get('date_from') or 'start'} to {f.get('date_to') or 'today'}")
    for key, label in (('category', 'Type'), ('severity', 'Severity'), ('source', 'Source'),
                       ('parameter', 'Sensor'), ('device_status', 'Device status')):
        if f.get(key):
            parts.append(f'{label}: {f[key]}')
    return '; '.join(parts) or 'All records'


def excel_report(report, f):
    spec = REPORTS[report]
    rows, truncated = _collect(build(report, f))
    site = SystemSettings.load()
    wb = Workbook()
    ws = wb.active
    ws.title = spec['title'][:31]
    ws['A1'] = f"{site.project_name} · {spec['title']}"
    ws['A1'].font = Font(bold=True, size=14, color='14243A')
    ws['A2'] = f"Generated {timezone.localtime(timezone.now()):%Y-%m-%d %H:%M} · {describe_filters(f)} · {len(rows)} records"
    ws['A2'].font = Font(italic=True, color='5B6B82')
    header_row = 4
    header_fill = PatternFill('solid', fgColor='14243A')
    for col, (_, header) in enumerate(spec['columns'], start=1):
        cell = ws.cell(row=header_row, column=col, value=header)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = header_fill
        cell.alignment = Alignment(wrap_text=True, vertical='center')
    for r, row in enumerate(rows, start=header_row + 1):
        for col, (key, _) in enumerate(spec['columns'], start=1):
            value = row.get(key, '')
            ws.cell(row=r, column=col, value=value if value != '' else None)
    last_row = header_row + len(rows)
    if rows:
        ws.auto_filter.ref = f'A{header_row}:{get_column_letter(len(spec["columns"]))}{last_row}'
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    for col, (key, header) in enumerate(spec['columns'], start=1):
        longest = max([len(header)] + [len(str(ws.cell(row=r, column=col).value or ''))
                                       for r in range(header_row + 1, min(last_row, header_row + 300) + 1)])
        ws.column_dimensions[get_column_letter(col)].width = min(max(12, longest + 2), 48)
    ws.row_dimensions[header_row].height = 32
    if truncated:
        ws.cell(row=last_row + 2, column=1, value=f'Only the first {MAX_ROWS} records are included. Narrow the dates to see the rest.')
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue(), len(rows), truncated


def _chart(report, rows):
    """Create a report chart for incident categories, device connectivity, or maintenance status."""
    drawing = Drawing(480, 150)
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 40, 25, 420, 110
    if report == 'incidents':
        counts = {}
        for row in rows:
            counts[row['category']] = counts.get(row['category'], 0) + 1
        labels = sorted(counts, key=lambda k: -counts[k])[:8]
        values = [counts[k] for k in labels]
        title = 'Records by emergency type'
    elif report == 'devices':
        online = sum(1 for r in rows if r['status'] == 'Online')
        labels, values = ['Online', 'Offline'], [online, len(rows) - online]
        title = 'Devices by connection status'
    else:
        counts = {}
        for row in rows:
            counts[row['status']] = counts.get(row['status'], 0) + 1
        labels = sorted(counts, key=lambda key: -counts[key])
        values = [counts[key] for key in labels]
        title = 'Maintenance requests by status'
    if not values:
        return None
    chart.data = [values]
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontSize = 7
    chart.valueAxis.valueMin = 0
    chart.valueAxis.labels.fontSize = 7
    chart.bars[0].fillColor = BLUE
    drawing.add(chart)
    drawing.add(String(40, 138, title, fontSize=9, fillColor=NAVY))
    return drawing


def pdf_report(report, f):
    spec = REPORTS[report]
    rows, truncated = _collect(build(report, f))
    site = SystemSettings.load()
    keys = spec['pdf']
    headers = {k: h for k, h in spec['columns']}
    styles = getSampleStyleSheet()
    cell = ParagraphStyle('cell', parent=styles['Normal'], fontSize=6.8, leading=8)
    head = ParagraphStyle('head', parent=cell, textColor=colors.white, fontName='Helvetica-Bold')
    title = ParagraphStyle('title', parent=styles['Title'], textColor=NAVY, fontSize=17, alignment=0, spaceAfter=2)
    sub = ParagraphStyle('sub', parent=styles['Normal'], textColor=colors.HexColor('#5B6B82'), fontSize=8.5)

    page_w, _ = landscape(A4)
    usable = page_w - 24 * mm
    story = []
    if site.logo:
        try:
            story.append(Image(site.logo.path, width=14 * mm, height=14 * mm, kind='proportional', hAlign='LEFT'))
        except Exception:   # a missing or unreadable logo must not stop the report
            pass
    story.append(Paragraph(escape(f'{site.project_name}'), sub))
    story.append(Paragraph(escape(spec['title']), title))
    story.append(Paragraph(escape(
        f"Generated {timezone.localtime(timezone.now()):%d %b %Y %H:%M} · {describe_filters(f)} · {len(rows)} records"), sub))
    story.append(Spacer(1, 6))

    shown = rows[:PDF_ROW_LIMIT]
    chart = _chart(report, rows) if rows and report in ('incidents', 'devices', 'maintenance') else None
    if chart is not None:
        story.append(chart)
        story.append(Spacer(1, 6))

    if shown:
        data = [[Paragraph(escape(headers[k]), head) for k in keys]]
        for row in shown:
            data.append([Paragraph(escape(str(row.get(k, '') if row.get(k, '') is not None else '')), cell) for k in keys])
        col_w = usable / len(keys)
        table = Table(data, colWidths=[col_w] * len(keys), repeatRows=1)
        table_style = [
            ('BACKGROUND', (0, 0), (-1, 0), NAVY),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.25, colors.HexColor('#DBE3EE')),
            ('LEFTPADDING', (0, 0), (-1, -1), 3), ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]
        for i in range(1, len(data)):
            if i % 2 == 0:
                table_style.append(('BACKGROUND', (0, i), (-1, i), ZEBRA))
        table.setStyle(TableStyle(table_style))
        story.append(table)
    else:
        story.append(Paragraph('No records match these filters.', styles['Normal']))
    if truncated or len(rows) > PDF_ROW_LIMIT:
        story.append(Spacer(1, 6))
        story.append(Paragraph(escape(
            f'The PDF shows the first {PDF_ROW_LIMIT} records. Download the Excel file for all of them, '
            'or narrow the dates.'), sub))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(colors.HexColor('#5B6B82'))
        canvas.drawString(12 * mm, 8 * mm, f'{site.project_name} · {site.organisation}')
        canvas.setFillColor(BLUE)
        canvas.drawRightString(page_w - 12 * mm, 8 * mm, f'Page {doc.page}')
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=10 * mm, bottomMargin=16 * mm, title=spec['title'],
                            author=site.project_name)
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue(), len(rows), truncated


def filename(report, fmt):
    return f"{report}-{datetime.now():%Y%m%d-%H%M}.{fmt}"
