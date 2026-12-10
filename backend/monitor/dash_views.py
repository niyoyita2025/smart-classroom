"""Administrator dashboards: alerts, reports, AI/ML analytics, users, forms and logs.

Every number comes from the database. Nothing is invented: when there is no data the page says so.
"""
import csv
from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.db.models import Avg, Count, F
from django.db.models.functions import TruncHour
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import anomaly, exports, forecast, ml
from .forms import ReportForm
from .models import (AccessRequest, AuditLog, Classroom, Device, DeviceConnectionLog, Incident, MaintenanceRequest,
                     RoomAccount, SensorReading, SystemSettings)
from .overview import room_rows
from .views import staff_required

OPEN = ['open', 'acknowledged', 'investigating']
RED, AMBER, BLUE, GREEN, PURPLE, CYAN, PINK, GREY = (
    '#ef4444', '#f59e0b', '#3b82f6', '#22c55e', '#8b5cf6', '#22d3ee', '#f43f5e', '#64748b')
PALETTE = [BLUE, GREEN, AMBER, PURPLE, CYAN, PINK]


def conic(parts):
    """[(value, colour), ...] -> CSS conic-gradient. Empty data gives a grey ring."""
    total = sum(value for value, _ in parts)
    if not total:
        return 'conic-gradient(#334155 0 100%)'
    start, stops = 0.0, []
    for value, colour in parts:
        if value <= 0:
            continue
        end = start + value * 100.0 / total
        stops.append(f'{colour} {start:.2f}% {end:.2f}%')
        start = end
    return 'conic-gradient(' + ', '.join(stops) + ')'


def pct(part, total):
    return round(part * 100 / total) if total else 0


def last_days(count=7):
    today = timezone.localdate()
    return [today - timedelta(days=count - 1 - i) for i in range(count)]


def chart_json(labels, datasets):
    return {'labels': labels, 'datasets': datasets}


def legend(items):
    """[(label, value, colour)] -> legend rows with percentages."""
    total = sum(v for _, v, _ in items)
    return [{'label': label, 'value': value, 'pct': pct(value, total), 'colour': colour} for label, value, colour in items]


def role_of(user):
    if user.is_superuser:
        return 'Admin'
    if user.is_staff:
        return 'Staff'
    if RoomAccount.objects.filter(user=user).exists():
        return 'Room account'
    return 'User'


# ------------------------------------------------------------------ alerts
STATUS_TEXT = {'open': ('Active', 'act'), 'acknowledged': ('Acknowledged', 'ack'),
               'investigating': ('In progress', 'ack'), 'resolved': ('Resolved', 'res')}


@staff_required
def alerts_dashboard(request):
    now = timezone.now()
    today = timezone.localdate()
    incidents = Incident.objects.select_related('classroom')
    total = incidents.count()
    open_qs = incidents.filter(status__in=OPEN)
    critical = open_qs.filter(severity='critical').count()
    warning = open_qs.filter(severity='warning').count()
    resolved_total = incidents.filter(status='resolved').count()
    resolved_today = incidents.filter(status='resolved', resolved_at__date=today).count()
    new_today = incidents.filter(detected_at__date=today).count()

    # last 24 hours in 2-hour steps
    start = now - timedelta(hours=24)
    buckets = {'critical': [0] * 12, 'warning': [0] * 12}
    for sev, when in incidents.filter(detected_at__gte=start).values_list('severity', 'detected_at'):
        idx = min(11, max(0, int((when - start).total_seconds() // 7200)))
        buckets[sev][idx] += 1
    labels = [timezone.localtime(start + timedelta(hours=2 * i + 2)).strftime('%H:%M') for i in range(12)]
    trend = chart_json(labels, [
        {'label': 'Critical', 'data': buckets['critical'], 'color': RED, 'fill': True},
        {'label': 'Warning', 'data': buckets['warning'], 'color': AMBER, 'fill': True}])

    by_room = list(incidents.values('classroom__code', 'classroom__name').annotate(n=Count('id')).order_by('-n')[:5])
    top = max((r['n'] for r in by_room), default=0)
    room_bars = [{'code': r['classroom__code'], 'name': r['classroom__name'], 'n': r['n'],
                  'h': max(8, round(r['n'] * 100 / top)) if top else 0, 'colour': PALETTE[i % len(PALETTE)]}
                 for i, r in enumerate(by_room)]

    recent = []
    for n, inc in enumerate(incidents.order_by('-detected_at')[:7], start=1):
        text, cls = STATUS_TEXT.get(inc.status, (inc.get_status_display(), 'ack'))
        recent.append({'n': n, 'inc': inc, 'time': timezone.localtime(inc.detected_at), 'status_text': text,
                       'status_cls': cls, 'sev_cls': 'crit' if inc.severity == 'critical' else 'warn',
                       'sev_text': inc.get_severity_display()})
    detail = open_qs.order_by('-detected_at').first() or incidents.order_by('-detected_at').first()

    rows = room_rows()
    normal = sum(1 for r in rows if r['status'] == 'normal')
    health = pct(normal, len(rows)) if rows else None
    gaps = [(i.responded_at - i.detected_at).total_seconds() / 60
            for i in incidents.exclude(responded_at=None).order_by('-detected_at')[:50]]
    response = round(sum(gaps) / len(gaps)) if gaps else None

    site = SystemSettings.load()
    profile = getattr(request.user, 'profile', None)
    channels = [('Sound', 'bi-bell-fill', '#ef4444', site.alarm_sound),
                ('Email', 'bi-envelope-fill', '#3b82f6', bool(profile and profile.email_alerts)),
                ('SMS', 'bi-chat-dots-fill', '#22c55e', bool(profile and profile.sms_alerts)),
                ('App', 'bi-phone-fill', '#a78bfa', site.notifications_enabled)]
    return render(request, 'monitor/dash_alerts.html', {
        'nav': 'alerts', 'now': timezone.localtime(now), 'total': total, 'critical': critical, 'warning': warning,
        'resolved_today': resolved_today, 'new_today': new_today,
        'stat_gradient': conic([(critical, RED), (warning, AMBER), (resolved_total, GREEN)]),
        'stat_legend': legend([('Critical', critical, RED), ('Warning', warning, AMBER), ('Resolved', resolved_total, GREEN)]),
        'stat_total': critical + warning + resolved_total,
        'trend': trend, 'room_bars': room_bars, 'recent': recent, 'detail': detail,
        'health': health, 'response': response, 'channels': channels,
    })


# ------------------------------------------------------------------ reports
@staff_required
def reports_dashboard(request):
    if request.GET.get('download'):
        from .views import report_downloads   # the existing Excel / PDF builder
        return report_downloads(request)
    today = timezone.localdate()
    downloads = AuditLog.objects.filter(action='report.downloaded')
    total_dl = downloads.count()
    month_dl = downloads.filter(created_at__year=today.year, created_at__month=today.month).count()
    days = last_days(7)
    dl_by_day, inc_by_day, ev_by_day = ({d: 0 for d in days} for _ in range(3))
    first = timezone.now() - timedelta(days=7)
    for when in downloads.filter(created_at__gte=first).values_list('created_at', flat=True):
        d = timezone.localtime(when).date()
        if d in dl_by_day:
            dl_by_day[d] += 1
    for when in Incident.objects.filter(detected_at__gte=first).values_list('detected_at', flat=True):
        d = timezone.localtime(when).date()
        if d in inc_by_day:
            inc_by_day[d] += 1
    for when in DeviceConnectionLog.objects.filter(created_at__gte=first).values_list('created_at', flat=True):
        d = timezone.localtime(when).date()
        if d in ev_by_day:
            ev_by_day[d] += 1
    overview = chart_json([d.strftime('%b %d') for d in days], [
        {'label': 'Downloads', 'data': [dl_by_day[d] for d in days], 'color': BLUE, 'fill': True},
        {'label': 'Incidents', 'data': [inc_by_day[d] for d in days], 'color': AMBER},
        {'label': 'Device events', 'data': [ev_by_day[d] for d in days], 'color': GREEN}])

    per_room = list(Incident.objects.values('classroom__name').annotate(n=Count('id')).order_by('-n')[:6])
    room_items = [(r['classroom__name'], r['n'], PALETTE[i % len(PALETTE)]) for i, r in enumerate(per_room)]
    incidents_total = Incident.objects.count()

    type_counts = [('Incidents', incidents_total), ('Readings', SensorReading.objects.count()),
                   ('Devices', Device.objects.count()), ('Connections', DeviceConnectionLog.objects.count()),
                   ('Maintenance', MaintenanceRequest.objects.count())]
    top = max((n for _, n in type_counts), default=0)
    type_bars = [{'label': label, 'n': n, 'h': max(6, round(n * 100 / top)) if top else 0, 'colour': PALETTE[i % len(PALETTE)]}
                 for i, (label, n) in enumerate(type_counts)]

    latest = [r['latest'] for r in room_rows() if r['latest'] is not None]

    def avg(attr):
        return round(sum(getattr(x, attr) for x in latest) / len(latest), 1) if latest else None
    air = avg('air_quality')
    summary = {'temperature': avg('temperature'), 'humidity': avg('humidity'), 'light': avg('light'),
               'noise': avg('noise'), 'air': air,
               'air_label': '—' if air is None else ('Good' if air <= 800 else ('Moderate' if air <= 1200 else 'Poor'))}

    recent = []
    base = reverse('report_downloads')
    for log in downloads.order_by('-created_at')[:5]:
        key = log.target
        fmt = (log.detail.split(' · ')[0] or 'xlsx').strip()
        fmt = fmt if fmt in ('pdf', 'xlsx') else 'xlsx'
        title = exports.REPORTS.get(key, {}).get('title', key)
        recent.append({'title': title, 'type': key.title(), 'when': timezone.localtime(log.created_at),
                       'records': log.detail.split(' · ')[1] if ' · ' in log.detail else '',
                       'view': f'{base}?report={key}', 'download': f'{base}?download=1&report={key}&file_format={fmt}'})
    month_start = today.replace(day=1)
    return render(request, 'monitor/dash_reports.html', {
        'nav': 'downloads', 'form': ReportForm(), 'total_dl': total_dl, 'month_dl': month_dl,
        'incidents_total': incidents_total, 'type_count': len(ReportForm.REPORT_CHOICES),
        'overview': overview, 'room_gradient': conic([(v, c) for _, v, c in room_items]),
        'room_legend': legend(room_items), 'room_total': sum(v for _, v, _ in room_items),
        'type_bars': type_bars, 'summary': summary, 'recent': recent, 'base': base,
        'preview': {'period': f'{month_start:%b %d, %Y} – {today:%b %d, %Y}',
                    'readings': SensorReading.objects.count(), 'incidents': incidents_total,
                    'critical': Incident.objects.filter(severity='critical').count(),
                    'resolved': Incident.objects.filter(status='resolved').count()},
    })


# ------------------------------------------------------------------ AI / ML analytics
@staff_required
def analytics_dashboard(request):
    now = timezone.now()
    metrics = ml.load_metrics() or {}
    macro = (metrics.get('report') or {}).get('macro avg', {})
    rows = room_rows()
    latest = [r['latest'] for r in rows if r['latest'] is not None]
    comfort = round(sum(x.comfort_score for x in latest) / len(latest)) if latest else None
    if comfort is None:
        risk, risk_cls, result = 'No data', 'dp-muted', 'Waiting for readings'
    elif comfort >= 80:
        risk, risk_cls, result = 'Low Risk', 'text-success', 'Normal Conditions'
    elif comfort >= 50:
        risk, risk_cls, result = 'Medium Risk', 'text-warning', 'Conditions need watching'
    else:
        risk, risk_cls, result = 'High Risk', 'text-danger', 'Attention needed'
    at_risk = sum(1 for r in rows if r['status'] in ('warning', 'critical'))

    since = now - timedelta(hours=24)
    hourly = list(SensorReading.objects.filter(timestamp__gte=since).annotate(h=TruncHour('timestamp')).values('h')
                  .annotate(t=Avg('temperature'), hu=Avg('humidity'), aq=Avg('air_quality'), no=Avg('noise'),
                            cs=Avg('comfort_score')).order_by('h'))
    anomaly_hours = {row['h'] for row in SensorReading.objects.filter(timestamp__gte=since, is_anomaly=True)
                     .annotate(h=TruncHour('timestamp')).values('h')}
    anomalies = SensorReading.objects.filter(timestamp__gte=since, is_anomaly=True).count()
    hlabels = [timezone.localtime(r['h']).strftime('%H:%M') for r in hourly]
    trends = chart_json(hlabels, [
        {'label': 'Temperature', 'data': [round(r['t'], 1) for r in hourly], 'color': RED},
        {'label': 'Humidity', 'data': [round(r['hu'], 1) for r in hourly], 'color': BLUE},
        {'label': 'Noise', 'data': [round(r['no'], 1) for r in hourly], 'color': PURPLE},
        {'label': 'Air quality (ppm, right)', 'data': [round(r['aq']) for r in hourly], 'color': AMBER, 'axis': 'y2'}])
    anomaly_chart = chart_json(hlabels, [
        {'label': 'Comfort score', 'data': [round(r['cs']) for r in hourly], 'color': BLUE, 'fill': True,
         'pointColors': [RED if r['h'] in anomaly_hours else BLUE for r in hourly]}])

    room_risk = []
    for r in rows:
        if r['latest'] is None:
            continue
        value = max(0, 100 - r['latest'].comfort_score)
        room_risk.append({'name': r['room'].name, 'value': value,
                          'colour': GREEN if value < 25 else (AMBER if value < 50 else RED)})

    insights = []
    if latest:
        def mean(attr):
            return sum(getattr(x, attr) for x in latest) / len(latest)
        t, h, lx, nz, aq = mean('temperature'), mean('humidity'), mean('light'), mean('noise'), mean('air_quality')
        insights = [
            (18 <= t <= 28, 'Temperature is stable.' if 18 <= t <= 28 else f'Temperature is outside the comfort range ({t:.1f}°C).'),
            (30 <= h <= 65, 'Humidity is within the normal range.' if 30 <= h <= 65 else f'Humidity is outside the normal range ({h:.0f}%).'),
            (lx >= 300, 'Light level is optimal.' if lx >= 300 else f'Light level is low ({lx:.0f} lux).'),
            (nz <= 55, 'Noise level is normal.' if nz <= 55 else f'Noise level is high ({nz:.0f} dB).'),
            (aq <= 1000, 'Air quality is good.' if aq <= 1000 else f'Air quality is poor ({aq:.0f} ppm CO₂).'),
        ]
    history = []
    for r in SensorReading.objects.exclude(ml_status='').select_related('classroom').order_by('-timestamp')[:5]:
        label, cls = {'Good': ('Normal', 'ok'), 'Moderate': ('Warning', 'warn')}.get(r.ml_status, ('Alert', 'crit'))
        history.append({'when': timezone.localtime(r.timestamp), 'room': r.classroom.code,
                        'event': f'{r.ml_status} conditions', 'result': label, 'cls': cls,
                        'conf': None if r.ml_confidence is None else round(r.ml_confidence * (100 if r.ml_confidence <= 1 else 1))})
    model_path = ml.model_dir() / ml.METRICS_FILE
    trained = timezone.localtime(datetime.fromtimestamp(model_path.stat().st_mtime, tz=dt_timezone.utc)) \
        if model_path.exists() else None
    accuracy = round(metrics.get('accuracy', 0) * 100, 1) if metrics else None
    return render(request, 'monitor/dash_analytics.html', {
        'nav': 'reports', 'predictions': SensorReading.objects.exclude(ml_status='').count(),
        'accuracy': accuracy, 'at_risk': at_risk, 'insight_count': len(insights),
        'comfort': comfort, 'risk': risk, 'risk_cls': risk_cls, 'result': result,
        'trends': trends, 'room_risk': room_risk, 'anomaly_chart': anomaly_chart, 'anomalies': anomalies,
        'insights': insights, 'history': history, 'metrics': metrics, 'macro': macro,
        'perf': {'accuracy': accuracy, 'precision': round(macro.get('precision', 0) * 100, 1),
                 'recall': round(macro.get('recall', 0) * 100, 1), 'f1': round(macro.get('f1-score', 0) * 100, 1)},
        'trained': trained, 'model_active': bool(metrics),
        'anomaly_model': anomaly.load_metrics(), 'forecast_model': forecast.load_metrics(),
    })


# ------------------------------------------------------------------ users
@staff_required
def users_dashboard(request):
    User = get_user_model()
    now = timezone.now()
    users = User.objects.all()
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="users.csv"'
        writer = csv.writer(response)
        writer.writerow(['username', 'full_name', 'email', 'role', 'active', 'last_login', 'date_joined'])
        for u in users.order_by('username'):
            writer.writerow([u.get_username(), u.get_full_name(), u.email, role_of(u), u.is_active,
                             u.last_login or '', u.date_joined])
        AuditLog.record(request.user, 'users.exported', 'users', f'{users.count()} users')
        return response
    total = users.count()
    active = users.filter(is_active=True).count()
    online = users.filter(last_login__gte=now - timedelta(minutes=15)).count()
    room_ids = set(RoomAccount.objects.values_list('user_id', flat=True))
    rows = []
    for n, u in enumerate(users.order_by(F('last_login').desc(nulls_last=True), 'username')[:60], start=1):
        role = 'Admin' if u.is_superuser else ('Staff' if u.is_staff else ('Room account' if u.pk in room_ids else 'User'))
        photo = ''
        try:
            if u.profile.photo:
                photo = u.profile.photo.url
        except Exception:
            photo = ''
        rows.append({'n': n, 'user': u, 'role': role, 'photo': photo,
                     'role_cls': {'Admin': 'crit', 'Staff': 'purple', 'Room account': 'blue'}.get(role, 'ok'),
                     'initials': (u.get_full_name() or u.get_username())[:2].upper(),
                     'name': u.get_full_name() or u.get_username(),
                     'edit': reverse('admin:auth_user_change', args=[u.pk]),
                     'delete': reverse('admin:auth_user_delete', args=[u.pk])})
    admins = users.filter(is_superuser=True).count()
    staff = users.filter(is_staff=True, is_superuser=False).count()
    room_accts = users.filter(pk__in=room_ids, is_staff=False).count()
    others = max(0, total - admins - staff - room_accts)
    role_items = [('Admins', admins, RED), ('Staff', staff, PURPLE), ('Room accounts', room_accts, BLUE), ('Users', others, GREEN)]
    recent = [{'name': u.get_full_name() or u.get_username(), 'role': role_of(u), 'when': u.date_joined,
               'new': u.date_joined >= now - timedelta(days=7)} for u in users.order_by('-date_joined')[:3]]
    last_login = users.exclude(last_login=None).order_by('-last_login').values_list('last_login', flat=True).first()
    return render(request, 'monitor/dash_users.html', {
        'nav': 'users', 'total': total, 'active': active, 'inactive': total - active, 'online': online,
        'rows': rows, 'role_gradient': conic([(v, c) for _, v, c in role_items]), 'role_legend': legend(role_items),
        'status_gradient': conic([(active, GREEN), (total - active, RED)]),
        'status_legend': legend([('Active', active, GREEN), ('Inactive', total - active, RED)]),
        'recent': recent, 'last_login': last_login,
        'pending_requests': AccessRequest.objects.filter(status='pending').count(),
    })


# ------------------------------------------------------------------ forms and logs
FORM_STATUS = {'Approved': 'ok', 'Pending': 'pend', 'Rejected': 'rej'}


@staff_required
def forms_logs(request):
    now = timezone.now()
    forms = []
    for a in AccessRequest.objects.order_by('-created_at')[:200]:
        status = {'approved': 'Approved', 'rejected': 'Rejected'}.get(a.status, 'Pending')
        forms.append({'name': 'Access Request', 'by': a.full_name, 'when': a.created_at, 'status': status,
                      'url': reverse('admin:auth_user_changelist')})
    for m in MaintenanceRequest.objects.select_related('requested_by', 'classroom').order_by('-created_at')[:200]:
        by = m.requested_by.get_username() if m.requested_by else m.classroom.code
        forms.append({'name': 'Maintenance Request', 'by': by, 'when': m.created_at,
                      'status': 'Pending' if m.status == 'pending' else 'Approved', 'url': reverse('maintenance')})
    for i in Incident.objects.filter(issued_by__isnull=False).select_related('issued_by').order_by('-detected_at')[:200]:
        forms.append({'name': 'Emergency Report', 'by': i.issued_by.get_username(), 'when': i.detected_at,
                      'status': 'Approved' if i.status == 'resolved' else 'Pending',
                      'url': reverse('incident_detail', args=[i.code]) if i.code else reverse('incidents')})
    for r in SensorReading.objects.filter(source='manual').select_related('classroom').order_by('-timestamp')[:100]:
        forms.append({'name': 'Measurement Entry', 'by': r.classroom.code, 'when': r.timestamp, 'status': 'Approved',
                      'url': reverse('measurement_entry')})
    forms.sort(key=lambda f: f['when'], reverse=True)
    for f in forms:
        f['cls'] = FORM_STATUS[f['status']]
        f['local'] = timezone.localtime(f['when'])
    total = len(forms)
    approved = sum(1 for f in forms if f['status'] == 'Approved')
    pending = sum(1 for f in forms if f['status'] == 'Pending')
    rejected = total - approved - pending

    days = last_days(7)
    sub = {d: 0 for d in days}
    pend = {d: 0 for d in days}
    rej = {d: 0 for d in days}
    for f in forms:
        d = f['local'].date()
        if d in sub:
            sub[d] += 1
            if f['status'] == 'Pending':
                pend[d] += 1
            elif f['status'] == 'Rejected':
                rej[d] += 1
    overview = chart_json([d.strftime('%b %d') for d in days], [
        {'label': 'Submitted', 'data': [sub[d] for d in days], 'color': BLUE, 'fill': True},
        {'label': 'Pending', 'data': [pend[d] for d in days], 'color': AMBER},
        {'label': 'Rejected', 'data': [rej[d] for d in days], 'color': RED}])
    names = {}
    for f in forms:
        names[f['name']] = names.get(f['name'], 0) + 1
    popular = sorted(names.items(), key=lambda kv: -kv[1])[:4]
    pop_items = [(name, n, PALETTE[i % len(PALETTE)]) for i, (name, n) in enumerate(popular)]

    logs = []
    for a in AuditLog.objects.select_related('user').order_by('-created_at')[:5]:
        logs.append({'event': a.action, 'user': a.user.get_username() if a.user else 'system',
                     'when': timezone.localtime(a.created_at), 'target': a.target or a.detail[:30]})
    if not logs:
        for c in DeviceConnectionLog.objects.select_related('device').order_by('-created_at')[:5]:
            logs.append({'event': c.get_event_display(), 'user': 'system', 'when': timezone.localtime(c.created_at),
                         'target': c.device.device_id})
    activity = [{'text': f"New form submitted: {f['name']}", 'when': f['when'], 'colour': BLUE} for f in forms[:3]]
    for a in AuditLog.objects.order_by('-created_at')[:3]:
        activity.append({'text': f'Log: {a.action} {a.target}'.strip(), 'when': a.created_at, 'colour': GREEN})
    activity.sort(key=lambda x: x['when'], reverse=True)
    return render(request, 'monitor/dash_forms.html', {
        'nav': 'forms', 'total': total, 'approved': approved, 'pending': pending, 'rejected': rejected,
        'total_logs': AuditLog.objects.count() + DeviceConnectionLog.objects.count(),
        'overview': overview, 'pop_gradient': conic([(v, c) for _, v, c in pop_items]),
        'pop_legend': legend(pop_items), 'submissions': forms[:5], 'logs': logs, 'activity': activity[:5],
        'status_gradient': conic([(approved, GREEN), (pending, AMBER), (rejected, RED)]),
        'status_legend': legend([('Approved', approved, GREEN), ('Pending', pending, AMBER), ('Rejected', rejected, RED)]),
    })
