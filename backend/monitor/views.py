"""Web pages and the HTTP API."""
import csv
import hmac
import json
import math
import time
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.models import Group
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import close_old_connections, transaction
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.db.models import Avg, Count, Max, Q
from django.db.models.functions import TruncMinute
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from datetime import datetime, timezone as dt_timezone

from . import anomaly, forecast, incidents, ml
from . import exports
from .forms import (VALID_RANGES, EmergencyAlertForm, IncidentActionForm, IncidentFilterForm,
                    MaintenanceActionForm, MaintenanceRequestForm, MeasurementForm, ReportForm, RoomAccountForm,
                    RoomIncidentForm, RoomStatusForm, SystemSettingsForm, AccountProfileForm,
                    AccountSettingsForm)
from .models import (Alert, AuditLog, Classroom, Device, DeviceConnectionLog, Incident, MeasurementStandard,
                     MaintenanceRequest, ResponsiblePerson, RoomAccount, RoomActivity, RoomThreshold,
                     SensorReading, SystemSettings, ThresholdSetting, UserProfile, AlarmSound)
from .rules import (DEFAULT_THRESHOLDS, LABELS, OPTIONAL_PARAMETERS, PARAMETER_ORDER, REQUIRED_PARAMETERS,
                    SENSOR_NAMES, evaluate_parameter, get_thresholds)
from .overview import STATUS_LABEL, fleet_overview, room_rows, room_status
from .services import compact_response, device_to_dict, pattern_report, reading_to_dict, save_reading
from .simulation import SCENARIOS, run_scenario

MAX_BUFFER_AGE = timedelta(hours=24)     # oldest offline-buffered reading we accept
STREAM_SECONDS = 300                     # live stream length before the browser reconnects


def _is_staff(user):
    return user.is_authenticated and user.is_staff


def staff_required(view):
    """HTML pages: administrators only. Anyone else is sent to the sign-in page."""
    return user_passes_test(_is_staff, login_url='login')(view)


def staff_json_required(view):
    """JSON endpoints: administrators only, answered with 403 JSON instead of a redirect."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not _is_staff(request.user):
            return JsonResponse({'error': 'administrator login required'}, status=403)
        return view(request, *args, **kwargs)
    return wrapper


@login_required
def room_dashboard(request):
    account = get_object_or_404(RoomAccount.objects.select_related('classroom', 'classroom__responsible'),
                                user=request.user, active=True)
    room = account.classroom
    latest = room.readings.first()
    status_form = RoomStatusForm(initial={'status': room.management_status})
    incident_form = RoomIncidentForm()
    maintenance_form = MaintenanceRequestForm()
    open_incidents = room.incidents.exclude(status='resolved')
    status, incident_count = room_status(room)
    devices = list(room.devices.all())
    sensor_rows = [
        ('Temperature', f'{latest.temperature:.1f}' if latest else '--', '°C', 'bi-thermometer-half'),
        ('Humidity', f'{latest.humidity:.0f}' if latest else '--', '%', 'bi-droplet-half'),
        ('Air quality', f'{latest.air_quality:.0f}' if latest else '--', 'ppm', 'bi-wind'),
        ('Noise', f'{latest.noise:.0f}' if latest else '--', 'dB', 'bi-soundwave'),
    ]
    return render(request, 'monitor/room_dashboard.html', {
        'report': room_report(room), 'state_url': reverse('room_state'),
        'refresh_seconds': UserProfile.for_user(request.user).refresh_seconds,
        'room': room, 'account': account, 'latest': latest, 'status_form': status_form,
        'incident_form': incident_form, 'maintenance_form': maintenance_form,
        'open_incidents': open_incidents, 'status': status, 'status_label': STATUS_LABEL.get(status, 'Offline'),
        'activities': room.activities.select_related('created_by')[:12],
        'devices': devices, 'device_online': any(device.online for device in devices), 'sensors': room.sensors.all(),
        'sensor_rows': sensor_rows,
        'maintenance_requests': room.maintenance_requests.select_related('requested_by')[:8],
        'recent_readings': list(reversed(list(
            room.readings.order_by('-timestamp')
            .values('timestamp', 'temperature', 'humidity', 'air_quality', 'noise')[:24]
        ))),
    })


def room_overview(request, code):
    """One laboratory on one page: status, live readings, trend, AI, alerts and device. Read-only, public."""
    room = get_object_or_404(Classroom.objects.select_related('responsible'), code=code)
    latest = room.readings.select_related('device').first()
    status, _ = room_status(room)
    devices = list(room.devices.all())
    rows = room.readings.order_by('-timestamp').values('timestamp', 'temperature', 'humidity', 'light', 'noise')[:60]
    trend = [
        {'t': _iso(r['timestamp']), 'temperature': r['temperature'], 'humidity': r['humidity'],
         'light': r['light'], 'noise': r['noise']}
        for r in reversed(list(rows))
    ]
    return render(request, 'monitor/room_overview.html', {
        'room': room, 'latest': latest, 'status': status,
        'status_label': STATUS_LABEL.get(status, 'Offline'),
        'alerts': room.alerts.filter(resolved=False)[:4],
        'open_incidents': room.incidents.exclude(status='resolved')[:4],
        'devices': devices, 'device_online': any(d.online for d in devices),
        'trend': trend, 'nav': 'dashboard', 'can_manage': request.user.is_staff,
    })


def _iso(value):
    return timezone.localtime(value).isoformat() if value else None


def room_report(room, days=7):
    """Summary of one room for the client's report section: real database rows only."""
    since = timezone.now() - timedelta(days=days)
    readings = room.readings.filter(timestamp__gte=since)
    agg = readings.aggregate(count=Count('id'), avg_temperature=Avg('temperature'),
                             avg_humidity=Avg('humidity'), avg_air_quality=Avg('air_quality'),
                             max_temperature=Max('temperature'), max_air_quality=Max('air_quality'))
    incidents_week = room.incidents.filter(detected_at__gte=since)
    return {
        'days': days,
        'readings': agg['count'] or 0,
        'avg_temperature': agg['avg_temperature'], 'avg_humidity': agg['avg_humidity'],
        'avg_air_quality': agg['avg_air_quality'],
        'max_temperature': agg['max_temperature'], 'max_air_quality': agg['max_air_quality'],
        'incidents_week': incidents_week.count(),
        'incidents_critical': incidents_week.filter(severity='critical').count(),
        'incidents_open': room.incidents.exclude(status='resolved').count(),
        'maintenance_week': room.maintenance_requests.filter(created_at__gte=since).count(),
        'maintenance_open': room.maintenance_requests.exclude(status='completed').count(),
    }


def room_snapshot(room):
    """Everything the client dashboard shows, for this one room, as JSON-ready data."""
    status, _ = room_status(room)
    latest = room.readings.first()
    devices = list(room.devices.all())
    recent = list(reversed(list(
        room.readings.order_by('-timestamp')
        .values('timestamp', 'temperature', 'humidity', 'air_quality', 'noise')[:24]
    )))
    return {
        'room': {'code': room.code, 'name': room.name},
        'status': status,
        'status_label': STATUS_LABEL.get(status, 'Offline'),
        'latest': None if latest is None else {
            'timestamp': _iso(latest.timestamp), 'temperature': latest.temperature,
            'humidity': latest.humidity, 'air_quality': latest.air_quality,
            'noise': latest.noise, 'light': latest.light,
        },
        'device_online': any(device.online for device in devices),
        'devices': [{'device_id': d.device_id, 'online': d.online} for d in devices],
        'recent_readings': [
            {'timestamp': _iso(row['timestamp']), 'temperature': row['temperature'],
             'humidity': row['humidity'], 'air_quality': row['air_quality'], 'noise': row['noise']}
            for row in recent
        ],
        'activities': [
            {'activity_type': a.activity_type, 'type_label': a.get_activity_type_display(),
             'message': a.message, 'created_at': _iso(a.created_at)}
            for a in room.activities.all()[:12]
        ],
        'open_incidents': [
            {'code': i.code, 'problem': i.problem, 'severity': i.severity,
             'severity_label': i.get_severity_display(), 'status': i.status,
             'status_label': i.get_status_display(), 'detected_at': _iso(i.detected_at)}
            for i in room.incidents.exclude(status='resolved')[:20]
        ],
        'maintenance': [
            {'title': m.title, 'status': m.status, 'status_label': m.get_status_display(),
             'created_at': _iso(m.created_at)}
            for m in room.maintenance_requests.all()[:5]
        ],
        'server_time': timezone.localtime().isoformat(),
    }


@login_required
def room_state(request):
    """JSON for the client dashboard. Only the room linked to the signed-in room account is ever returned."""
    account = RoomAccount.objects.select_related('classroom').filter(user=request.user, active=True).first()
    if account is None:
        return JsonResponse({'error': 'room account required'}, status=403)
    return JsonResponse(room_snapshot(account.classroom))


@login_required
@require_POST
def room_status_update(request):
    account = get_object_or_404(RoomAccount.objects.select_related('classroom'), user=request.user, active=True)
    form = RoomStatusForm(request.POST)
    if form.is_valid():
        room = account.classroom
        previous = room.management_status
        room.management_status = form.cleaned_data['status']
        room.save(update_fields=['management_status'])
        note = form.cleaned_data['note'].strip()
        message = f'Status updated from {previous} to {room.management_status}.'
        if note:
            message = f'{message} {note}'
        RoomActivity.objects.create(
            classroom=room, activity_type='status', status=room.management_status,
            message=message, created_by=request.user,
        )
        AuditLog.record(request.user, 'room.status.updated', room.code, message)
        messages.success(request, 'Room status updated.')
    else:
        messages.error(request, 'Choose a valid room status.')
    return redirect('room_dashboard')


@login_required
@require_POST
def room_incident_report(request):
    account = get_object_or_404(RoomAccount.objects.select_related('classroom'), user=request.user, active=True)
    form = RoomIncidentForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, 'Please correct the incident details and try again.')
        return redirect('room_dashboard')
    room = account.classroom
    data = form.cleaned_data
    now = timezone.now()
    incident = Incident.objects.create(
        classroom=room, category=data['category'], severity=data['severity'],
        problem=data['description'].strip(), source='manual', issued_by=request.user,
        responsible=room.responsible, detected_at=now, last_seen_at=now,
        attachment=data.get('attachment') or '',
    )
    RoomActivity.objects.create(
        classroom=room, activity_type='incident', message=f'{incident.code}: {incident.problem}',
        created_by=request.user,
    )
    AuditLog.record(request.user, 'room.incident.reported', incident.code,
                    f'{room.code} · {incident.severity} · {incident.problem}')
    messages.success(request, f'{incident.code} reported to laboratory administrators.')
    return redirect('room_dashboard')


@login_required
@require_POST
def room_maintenance_request(request):
    account = get_object_or_404(RoomAccount.objects.select_related('classroom'), user=request.user, active=True)
    form = MaintenanceRequestForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, 'Please enter a title and description for the maintenance request.')
        return redirect('room_dashboard')
    data = form.cleaned_data
    task = MaintenanceRequest.objects.create(
        classroom=account.classroom, title=data['title'].strip(), description=data['description'].strip(),
        priority=data['priority'], due_date=data['due_date'], requested_by=request.user,
        maintenance_type=data['maintenance_type'], attachment=data.get('attachment') or '',
    )
    RoomActivity.objects.create(
        classroom=account.classroom, activity_type='note',
        message=f'Maintenance request {task.pk} submitted: {task.title}', created_by=request.user,
    )
    AuditLog.record(request.user, 'maintenance.requested', str(task.pk), task.title)
    messages.success(request, 'Maintenance request sent to the administrator.')
    return redirect('room_dashboard')


@staff_required
def room_management(request):
    rows = room_rows()
    accounts = {
        account.classroom_id: account
        for account in RoomAccount.objects.select_related('user', 'classroom')
    }
    for row in rows:
        row['account'] = accounts.get(row['room'].id)
    return render(request, 'monitor/room_management.html', {
        'rows': rows,
        'nav': 'room_management',
    })


@staff_required
def room_account_edit(request, pk=None, room_pk=None):
    account = None
    classroom = None
    if pk is not None:
        account = get_object_or_404(RoomAccount.objects.select_related('classroom', 'user', 'classroom__responsible'),
                                    pk=pk)
    elif room_pk is not None:
        classroom = get_object_or_404(Classroom.objects.select_related('responsible'), pk=room_pk)
        if RoomAccount.objects.filter(classroom=classroom).exists():
            return redirect('room_management')
    form = RoomAccountForm(request.POST or None, account=account, classroom=classroom)
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        User = get_user_model()
        with transaction.atomic():
            room = account.classroom if account else classroom or Classroom()
            room.code = data['code']
            room.name = data['name']
            room.building = data['building']
            room.department = data['department']
            room.capacity = data['capacity']
            room.description = data['description']
            if data['responsible_name']:
                person = room.responsible or ResponsiblePerson()
                person.name = data['responsible_name']
                person.email = data['responsible_email']
                person.save()
                room.responsible = person
            else:
                room.responsible = None
            room.save()

            user = account.user if account else User(username=data['username'])
            user.username = data['username']
            user.is_staff = False
            user.is_superuser = False
            user.is_active = data['account_active']
            if data['password']:
                user.set_password(data['password'])
            user.save()
            room_group, _ = Group.objects.get_or_create(name='Room Account')
            user.groups.add(room_group)
            saved_account, _ = RoomAccount.objects.update_or_create(
                classroom=room,
                defaults={'user': user, 'active': data['account_active']},
            )
            AuditLog.record(
                request.user, 'room.account.created' if account is None else 'room.account.updated',
                room.code, f'Room account {user.get_username()} · {"active" if saved_account.active else "inactive"}',
            )
        messages.success(request, f'{room.code} room account saved.')
        return redirect('room_management')
    return render(request, 'monitor/room_account_form.html', {
        'form': form, 'account': account, 'nav': 'room_management',
    })


@staff_required
def maintenance_list(request):
    tasks = list(MaintenanceRequest.objects.select_related('classroom', 'requested_by'))
    counts = {key: sum(1 for task in tasks if task.status == key) for key in ('pending', 'in_progress', 'completed')}
    return render(request, 'monitor/maintenance.html', {'tasks': tasks, 'counts': counts, 'nav': 'maintenance'})


@staff_required
@require_POST
def maintenance_update(request, pk):
    task = get_object_or_404(MaintenanceRequest.objects.select_related('classroom'), pk=pk)
    form = MaintenanceActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Please provide valid assignment and resolution details.')
        return redirect('maintenance')
    data = form.cleaned_data
    task.status = data['status']
    task.assigned_to = data['assigned_to'].strip()
    task.due_date = data['due_date']
    task.resolution = data['resolution'].strip()
    task.completed_at = timezone.now() if task.status == 'completed' else None
    task.save()
    RoomActivity.objects.create(
        classroom=task.classroom, activity_type='note',
        message=f'Maintenance request {task.pk} updated to {task.get_status_display()}.',
        created_by=request.user,
    )
    AuditLog.record(request.user, 'maintenance.updated', str(task.pk), task.status)
    messages.success(request, f'Maintenance request for {task.classroom.code} updated.')
    return redirect('maintenance')


def _selected_classroom(request):
    """The room in the query string, else the room whose device reported most recently."""
    classrooms = list(Classroom.objects.all())
    code = request.GET.get('room')
    most_recent = Classroom.objects.annotate(last=Max('readings__timestamp')).exclude(last=None) \
        .order_by('-last').first()
    fallback = most_recent or (classrooms[0] if classrooms else None)
    selected = next((c for c in classrooms if c.code == code), fallback)
    return classrooms, selected


# ------------------------------------------------------------------ pages
def _control_center(request):
    """Administrator panels on the dashboard: users, health insight, logs and report links."""
    from .models import AccessRequest
    User = get_user_model()
    users = User.objects.all()
    admins = users.filter(is_superuser=True).count()
    staff = users.filter(is_staff=True, is_superuser=False).count()
    room_accounts = RoomAccount.objects.filter(active=True).count()
    recent_users = []
    for u in users.exclude(last_login=None).order_by('-last_login')[:3]:
        role = 'Admin' if u.is_superuser else ('Staff' if u.is_staff else 'Room account')
        recent_users.append({'name': u.get_full_name() or u.get_username(), 'role': role,
                             'last': u.last_login, 'active': u.is_active})
    rooms = room_rows()
    total = len(rooms)
    normal = sum(1 for r in rooms if r['status'] == 'normal')
    attention = sum(1 for r in rooms if r['status'] in ('warning', 'critical'))
    devices = Device.objects.all()
    online = sum(1 for d in devices if d.online)
    open_inc = Incident.objects.filter(status__in=['open', 'acknowledged', 'investigating']).count()
    health = round(normal * 100 / total) if total else None
    risk = 'High Risk' if any(r['status'] == 'critical' for r in rooms) else ('Medium Risk' if attention else 'Low Risk')
    return {
        'users_total': users.count(), 'admins': admins, 'staff': staff, 'room_accounts': room_accounts,
        'pending_requests': AccessRequest.objects.filter(status='pending').count(),
        'recent_users': recent_users,
        'health': health, 'risk': risk, 'rooms_total': total, 'rooms_normal': normal,
        'devices_online': online, 'devices_total': devices.count(), 'open_incidents': open_inc,
        'audit': list(AuditLog.objects.select_related('user')[:5]),
        'conn_logs': list(DeviceConnectionLog.objects.select_related('device')[:5]),
        'reports': [(key, spec['title']) for key, spec in list(exports.REPORTS.items())[:5]],
        'site_url': request.build_absolute_uri('/'),
    }


def dashboard(request):
    classrooms, classroom = _selected_classroom(request)
    incidents.sync_devices()   # raise or close device-failure incidents as devices go quiet or return
    latest = None
    alerts = []
    if classroom:
        reading = classroom.readings.select_related('device', 'classroom').first()
        latest = reading_to_dict(reading) if reading else None
        alerts = classroom.alerts.filter(resolved=False)[:8]
    return render(request, 'monitor/dashboard.html', {
        'classrooms': classrooms,
        'classroom': classroom,
        'latest': latest,
        'alerts': alerts,
        'modes': Classroom.MODES,
        'actuators': [('fan', 'bi-fan', 'Fan / ventilation'), ('lights', 'bi-lightbulb', 'Lights')],
        'thresholds': get_thresholds(classroom),
        'labels': LABELS,
        'parameters': PARAMETER_ORDER,
        'sensor_names': SENSOR_NAMES,
        'metrics': ml.load_metrics(),
        'can_simulate': request.user.is_staff,
        'new_rooms': Classroom.objects.filter(created_at__gte=timezone.now() - timedelta(minutes=30))
                                       .order_by('-created_at')[:3],
        'scenarios': [(key, s['label']) for key, s in SCENARIOS.items()],
        'nav': 'dashboard',
        'overview': fleet_overview(),
        'alert_settings': incidents.alert_settings_payload(SystemSettings.load()),
        'open_incidents': incidents.open_payload(classroom) if classroom else [],
        'control': _control_center(request) if request.user.is_staff else None,
    })


@staff_required
def history(request):
    classrooms, classroom = _selected_classroom(request)
    readings = SensorReading.objects.select_related('classroom')
    if classroom:
        readings = readings.filter(classroom=classroom)
    status = request.GET.get('status')
    if status in ('Good', 'Moderate', 'Poor'):
        readings = readings.filter(rule_status=status)
    day = request.GET.get('date')
    if day:
        readings = readings.filter(timestamp__date=day)

    if request.GET.get('format') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="classroom_readings.csv"'
        writer = csv.writer(response)
        writer.writerow(['timestamp', 'classroom'] + PARAMETER_ORDER + ['pm10', 'occupied'] +
                        ['comfort_score', 'rule_status', 'ml_status', 'ml_confidence',
                         'anomaly_score', 'is_anomaly', 'source', 'buffered'])
        for r in readings.iterator():
            writer.writerow([timezone.localtime(r.timestamp).strftime('%Y-%m-%d %H:%M:%S'), r.classroom.code]
                            + [getattr(r, p) for p in PARAMETER_ORDER] + [r.pm10, r.occupied]
                            + [r.comfort_score, r.rule_status, r.ml_status, r.ml_confidence,
                               r.anomaly_score, r.is_anomaly, r.source, r.buffered])
        return response

    page = Paginator(readings, 40).get_page(request.GET.get('page'))
    query = request.GET.copy()
    query.pop('page', None)
    return render(request, 'monitor/history.html', {
        'classrooms': classrooms, 'classroom': classroom, 'page': page,
        'status': status or '', 'date': day or '', 'query': query.urlencode(), 'nav': 'history',
    })


@staff_required
def alerts_page(request):
    classrooms, classroom = _selected_classroom(request)
    show = request.GET.get('show', 'open')
    alerts = Alert.objects.select_related('classroom')
    if classroom:
        alerts = alerts.filter(classroom=classroom)
    if show == 'open':
        alerts = alerts.filter(resolved=False)
    page = Paginator(alerts, 30).get_page(request.GET.get('page'))
    return render(request, 'monitor/alerts.html', {
        'classrooms': classrooms, 'classroom': classroom, 'page': page, 'show': show, 'nav': 'alerts',
    })


@require_POST
@staff_required
def resolve_alerts(request):
    room = request.POST.get('room', '')
    alert_id = request.POST.get('alert_id')
    alerts = Alert.objects.filter(resolved=False)
    if alert_id:
        alerts = alerts.filter(id=alert_id)
    elif room:
        alerts = alerts.filter(classroom__code=room)
    count = alerts.update(resolved=True)
    messages.success(request, f'{count} alert(s) marked as resolved.')
    next_url = request.POST.get('next', '')
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = 'alerts'
    return redirect(next_url)


@staff_required
def reports(request):
    classrooms, classroom = _selected_classroom(request)
    try:
        days = int(request.GET.get('days', 7))
    except ValueError:
        days = 7
    readings = SensorReading.objects.filter(timestamp__gte=timezone.now() - timedelta(days=days))
    if classroom:
        readings = readings.filter(classroom=classroom)
    report = pattern_report(readings)
    return render(request, 'monitor/reports.html', {
        'classrooms': classrooms, 'classroom': classroom, 'days': days,
        'report': report,
        'metrics': ml.load_metrics(),
        'forecast_metrics': forecast.load_metrics(),
        'anomaly_metrics': anomaly.load_metrics(),
        'labels': LABELS,
        'nav': 'reports',
    })


def _sensor_last_text(sensor, latest):
    """Last value for one registered sensor, taken from the room's latest reading (blank when unknown)."""
    if latest is None:
        return '—'
    kind = sensor.sensor_type
    if kind == 'temp_humidity':
        return f'{latest.temperature:.1f}°C / {latest.humidity:.0f}%'
    if kind == 'light':
        return f'{latest.light:.0f} lx'
    if kind == 'noise':
        return f'{latest.noise:.0f} dB'
    if kind == 'co2':
        return f'{latest.air_quality:.0f} ppm'
    if kind == 'particulate':
        return '—' if latest.pm25 is None else f'{latest.pm25:.0f} µg/m³'
    if kind == 'voc':
        return '—' if latest.voc_index is None else f'{latest.voc_index:.0f}'
    if kind == 'presence':
        return '—' if latest.occupied is None else ('Occupied' if latest.occupied else 'Empty')
    return 'Normal'


def _rooms_sensors_context(classroom):
    """Figures for the Rooms & Sensors dashboard: room cards, selected-room readings, chart, sensor table."""
    rows = room_rows()
    counts = {'normal': 0, 'warning': 0, 'critical': 0, 'no_data': 0}
    for row in rows:
        counts[row['status']] += 1
    sensors_total = sum(r['sensors_total'] for r in rows)
    sensors_active = sum(r['sensors_active'] for r in rows)
    if not sensors_total:   # no sensors registered: count the ESP32 nodes instead
        sensors_total = sum(r['devices_total'] for r in rows)
        sensors_active = sum(r['devices_online'] for r in rows)
    at_risk = counts['warning'] + counts['critical']
    total = len(rows)
    ring = []
    if total:
        start = 0.0
        for key, colour in (('normal', '#22c55e'), ('warning', '#f59e0b'), ('critical', '#ef4444'), ('no_data', '#64748b')):
            end = start + counts[key] * 100.0 / total
            if counts[key]:
                ring.append(f'{colour} {start:.2f}% {end:.2f}%')
            start = end
    latest = None
    chart = {'labels': [], 'temperature': [], 'humidity': [], 'light': []}
    sensor_rows = []
    if classroom:
        recent = list(classroom.readings.order_by('-timestamp')[:20])
        latest = recent[0] if recent else None
        for reading in reversed(recent):
            chart['labels'].append(timezone.localtime(reading.timestamp).strftime('%H:%M'))
            chart['temperature'].append(round(reading.temperature, 1))
            chart['humidity'].append(round(reading.humidity, 1))
            chart['light'].append(round(reading.light))
        for sensor in classroom.sensors.select_related('classroom'):
            sensor_rows.append({'sensor': sensor, 'last': _sensor_last_text(sensor, latest), 'live': latest is not None and _sensor_last_text(sensor, latest) != '—' and (timezone.now() - latest.timestamp).total_seconds() <= settings.DEVICE_OFFLINE_SECONDS})
    return {
        'room_rows': rows, 'room_counts': counts, 'rooms_total': total,
        'sensors_total': sensors_total, 'sensors_active': sensors_active,
        'sensors_pct': round(sensors_active * 100 / sensors_total) if sensors_total else 0,
        'rooms_at_risk': at_risk,
        'system_health': 'Critical' if counts['critical'] else ('Attention' if counts['warning'] else 'Healthy'),
        'ring_gradient': ', '.join(ring) if ring else '#334155 0% 100%',
        'sel_latest': latest, 'rs_chart': chart, 'sensor_rows': sensor_rows,
        'fire_open': Incident.objects.filter(status__in=['open', 'acknowledged', 'investigating'],
                                             category='fire').count(),
    }


@staff_required
def devices_page(request):
    classrooms, classroom = _selected_classroom(request)
    incidents.sync_devices()
    devices = list(Device.objects.select_related('classroom'))
    for d in devices:   # sensor status: how many of the 7 measurements the latest reading contains
        latest = d.readings.order_by('-timestamp').first()
        d.channels = None if latest is None else sum(1 for p in PARAMETER_ORDER if getattr(latest, p) is not None)
    online_count = sum(1 for d in devices if d.online)
    return render(request, 'monitor/devices.html', {
        'classrooms': classrooms, 'classroom': classroom, 'devices': devices,
        'offline_after': settings.DEVICE_OFFLINE_SECONDS, 'nav': 'devices',
        'online_count': online_count, 'offline_count': len(devices) - online_count,
        'resent_total': sum(d.buffered_count for d in devices),
        'sensor_total': sum(d.channels or 0 for d in devices),
        'logs': DeviceConnectionLog.objects.select_related('device')[:25],
        **_rooms_sensors_context(classroom),
    })


@require_POST
@require_POST
def api_control(request):
    """Dashboard: set one device to auto / on / off, or the whole room to Automatic / Manual.

    actuator=all, mode=auto   -> every device follows the AI
    actuator=all, mode=manual -> every device is frozen in its current on/off state
                                 (the per-device buttons can then change them one by one)
    """
    if not request.user.is_authenticated or not request.user.is_staff:
        return JsonResponse({'error': 'administrator login required'}, status=403)
    code = request.POST.get('classroom', '')
    actuator = request.POST.get('actuator')
    mode = request.POST.get('mode')
    valid = ((actuator in ('fan', 'lights') and mode in ('auto', 'on', 'off'))
             or (actuator == 'all' and mode in ('auto', 'manual')))
    if not valid:
        return JsonResponse({'error': 'actuator must be fan|lights|all, mode auto|on|off (all: auto|manual)'},
                            status=400)
    try:
        classroom = Classroom.objects.get(code=code)
    except Classroom.DoesNotExist:
        return JsonResponse({'error': 'unknown classroom'}, status=404)

    if actuator == 'all':
        if mode == 'auto':
            classroom.fan_mode = classroom.lights_mode = 'auto'
        else:
            classroom.fan_mode = 'on' if classroom.fan_on else 'off'
            classroom.lights_mode = 'on' if classroom.lights_on else 'off'
        classroom.save(update_fields=['fan_mode', 'lights_mode'])
    else:
        setattr(classroom, f'{actuator}_mode', mode)
        fields = [f'{actuator}_mode']
        if mode != 'auto':                     # manual mode takes effect at once
            setattr(classroom, f'{actuator}_on', mode == 'on')
            fields.append(f'{actuator}_on')
        classroom.save(update_fields=fields)
    return JsonResponse({'classroom': code, 'fan_mode': classroom.fan_mode, 'lights_mode': classroom.lights_mode,
                         'fan': classroom.fan_on, 'lights': classroom.lights_on,
                         'room_mode': _room_mode(classroom)})


def _room_mode(classroom):
    """'auto' when every device follows the AI, 'manual' when every device is set by hand, else 'mixed'."""
    modes = {classroom.fan_mode, classroom.lights_mode}
    if modes == {'auto'}:
        return 'auto'
    return 'manual' if 'auto' not in modes else 'mixed'


@require_POST
def api_simulate(request):
    """Staff only: store one simulated reading so the whole AI pipeline runs without hardware."""
    if not request.user.is_staff:
        return JsonResponse({'error': 'staff login required'}, status=403)
    code = request.POST.get('classroom', '')
    scenario = request.POST.get('scenario', '')
    if scenario not in SCENARIOS:
        return JsonResponse({'error': 'unknown scenario', 'scenarios': list(SCENARIOS)}, status=400)
    classroom = Classroom.objects.filter(code=code).first()
    if classroom is None:
        return JsonResponse({'error': 'unknown classroom'}, status=404)
    reading, analysis, ai = run_scenario(classroom, scenario)
    return JsonResponse(reading_to_dict(reading, analysis, ai), status=201)


# ------------------------------------------------------------------ threshold settings (staff)
THRESHOLD_FIELDS = ['ideal_min', 'ideal_max', 'acceptable_min', 'acceptable_max']
THRESHOLD_FIELD_LABELS = {
    'ideal_min': 'Ideal minimum', 'ideal_max': 'Ideal maximum',
    'acceptable_min': 'Acceptable minimum', 'acceptable_max': 'Acceptable maximum',
}


def _check_threshold(raw):
    """Validate one parameter's four limits. Returns (values, field_errors)."""
    values, field_errors = {}, {}
    for f in THRESHOLD_FIELDS:
        try:
            value = float(raw.get(f, ''))
            if not math.isfinite(value):
                raise ValueError
            values[f] = value
        except (TypeError, ValueError):
            field_errors[f] = 'Enter a number.'
    if field_errors:
        return values, field_errors
    if values['ideal_min'] > values['ideal_max']:
        return values, {'ideal_min': 'Must not be above the ideal maximum.'}
    if values['acceptable_min'] > values['ideal_min']:
        return values, {'acceptable_min': 'Must be at or below the ideal minimum.'}
    if values['acceptable_max'] < values['ideal_max']:
        return values, {'acceptable_max': 'Must be at or above the ideal maximum.'}
    return values, {}


def _thresholds_url(room):
    url = reverse('thresholds')
    return f'{url}?room={room.code}' if room else url


@staff_required
def thresholds_page(request):
    """Administrators set the limits for every sensor: for all rooms, or for one room (with its standard)."""
    room_code = request.POST.get('room') or request.GET.get('room') or ''
    room = Classroom.objects.filter(code=room_code).first() if room_code else None
    scope = f'Room {room.code}' if room else 'All rooms (global settings)'
    current = get_thresholds(room)
    standards = MeasurementStandard.objects.all()
    errors = {}

    if request.method == 'POST' and request.POST.get('action') == 'reset':
        if room:
            RoomThreshold.objects.filter(classroom=room).delete()
        else:
            ThresholdSetting.objects.all().delete()
        AuditLog.record(request.user, 'thresholds.reset', scope)
        messages.success(request, f'{scope}: limits reset to the recommended defaults.')
        return redirect(_thresholds_url(room))

    checked = {}
    if request.method == 'POST':
        for p in PARAMETER_ORDER:
            raw = {f: request.POST.get(f'{p}__{f}', '') for f in THRESHOLD_FIELDS}
            values, field_errors = _check_threshold(raw)
            checked[p] = (raw, values, field_errors)
            if field_errors:
                errors[p] = field_errors
        if not errors:
            with transaction.atomic():
                for p in PARAMETER_ORDER:
                    if room:
                        RoomThreshold.objects.update_or_create(
                            classroom=room, parameter=p,
                            defaults={'unit': DEFAULT_THRESHOLDS[p]['unit'], **checked[p][1]})
                    else:
                        ThresholdSetting.objects.update_or_create(
                            parameter=p, defaults={'unit': DEFAULT_THRESHOLDS[p]['unit'], **checked[p][1]})
                if room:
                    sid = request.POST.get('standard') or ''
                    room.standard = standards.filter(pk=sid).first() if sid else None
                    room.save(update_fields=['standard'])
            AuditLog.record(request.user, 'thresholds.saved', scope, detail='; '.join(
                f'{p} ideal {checked[p][1]["ideal_min"]:g}-{checked[p][1]["ideal_max"]:g}' for p in PARAMETER_ORDER))
            messages.success(request, f'{scope}: limits saved. New readings use the new limits at once.')
            return redirect(_thresholds_url(room))

    rows = []
    for p in PARAMETER_ORDER:
        if p in checked:
            raw, field_errors = checked[p][0], checked[p][2]
        else:
            raw, field_errors = {f: f'{current[p][f]:g}' for f in THRESHOLD_FIELDS}, {}
        if room:
            is_custom = RoomThreshold.objects.filter(classroom=room, parameter=p).exists()
        else:
            is_custom = ThresholdSetting.objects.filter(parameter=p).exists()
        rows.append({
            'parameter': p, 'label': LABELS[p], 'unit': current[p]['unit'],
            'fields': [{'name': f, 'label': THRESHOLD_FIELD_LABELS[f], 'value': raw[f],
                        'error': field_errors.get(f, '')} for f in THRESHOLD_FIELDS],
            'is_custom': is_custom,
        })
    return render(request, 'monitor/thresholds.html', {
        'rows': rows, 'nav': 'thresholds', 'room': room, 'scope': scope,
        'classrooms': Classroom.objects.all(), 'standards': standards,
    })


# ------------------------------------------------------------------ manual measurement entry (staff)
@staff_required
def measurement_entry(request):
    """Staff enter measurements by hand. They go through the same AI pipeline as sensor data."""
    if request.method == 'POST':
        form = MeasurementForm(request.POST)
        if form.is_valid():
            classroom = form.cleaned_data['classroom']
            reading, analysis, _ai = save_reading(
                classroom,
                form.measurement_values(),
                timestamp=form.cleaned_data['measured_at'],
                source='manual',
                pm10=form.cleaned_data['pm10'],
                occupied=form.cleaned_data['occupied'],
            )
            messages.success(
                request,
                f'Saved measurement for {classroom.code}: {analysis.status}, '
                f'comfort score {analysis.score}/100.')
            return redirect('measurement_entry')
    else:
        form = MeasurementForm()

    recent = (SensorReading.objects.filter(source='manual')
              .select_related('classroom').order_by('-timestamp')[:10])
    return render(request, 'monitor/measurement_entry.html', {
        'form': form, 'recent': recent, 'nav': 'measurements',
    })


# ------------------------------------------------------------------ system settings (staff)
@staff_required
def settings_page(request):
    """Project name, logo, favicon, alert sound and voice. Saved in the database and applied at once."""
    site = SystemSettings.load()
    if request.method == 'POST':
        form = SystemSettingsForm(request.POST, request.FILES, instance=site)
        sound = request.FILES.get('alarm_file')
        sound_problem = ''
        if sound:
            if not sound.name.lower().endswith(('.mp3', '.wav', '.ogg')):
                sound_problem = 'The alarm sound must be an MP3, WAV or OGG file.'
            elif sound.size > 1500000:
                sound_problem = 'The alarm sound must be smaller than 1.5 MB.'
        if sound_problem:
            messages.error(request, sound_problem)
        elif form.is_valid():
            changed = sorted(form.changed_data)
            site_obj = form.save(commit=False)
            if sound:
                kinds = {'mp3': 'audio/mpeg', 'wav': 'audio/wav', 'ogg': 'audio/ogg'}
                AlarmSound.objects.all().delete()
                AlarmSound.objects.create(audio=sound.read(), content_type=kinds[sound.name.lower().rsplit('.', 1)[-1]])
                site_obj.alarm_audio_name = sound.name[:120]
                changed.append('alarm_sound_file')
            elif request.POST.get('remove_alarm_file') and site_obj.alarm_audio_name:
                AlarmSound.objects.all().delete()
                site_obj.alarm_audio_name = ''
                changed.append('alarm_sound_file')
            site_obj.save()
            AuditLog.record(request.user, 'settings.saved', 'System settings',
                            'Changed: ' + (', '.join(changed) or 'nothing'))
            messages.success(request, 'Settings saved. They apply to every page straight away.')
            return redirect('settings')
    else:
        form = SystemSettingsForm(instance=site)
    fleet = fleet_overview()
    metrics = ml.load_metrics() or {}
    macro = (metrics.get('report') or {}).get('macro avg', {})
    User = get_user_model()
    thresholds = ThresholdSetting.objects.all().order_by('parameter')
    return render(request, 'monitor/settings.html', {
        'form': form, 'site': site, 'nav': 'settings',
        'recent_audit': AuditLog.objects.select_related('user')[:15],
        'thresholds': thresholds, 'fleet': fleet, 'time_zone': settings.TIME_ZONE,
        'model_active': bool(metrics), 'accuracy': round(metrics.get('accuracy', 0) * 100, 1) if metrics else None,
        'macro_f1': round(macro.get('f1-score', 0) * 100, 1) if macro else None,
        'training_rows': metrics.get('training_rows'), 'algorithm': metrics.get('algorithm', ''),
        'users_total': User.objects.count(), 'admins_total': User.objects.filter(is_superuser=True).count(),
        'session_days': round(settings.SESSION_COOKIE_AGE / 86400),
        'last_audit': AuditLog.objects.order_by('-created_at').first(),
    })


@login_required
def alarm_sound(request):
    """The custom alarm sound an administrator uploaded on the Settings page."""
    sound = AlarmSound.objects.first()
    if sound is None:
        raise Http404
    response = HttpResponse(bytes(sound.audio), content_type=sound.content_type)
    response['Cache-Control'] = 'private, max-age=3600'
    return response


# ------------------------------------------------------------------ incidents (staff)
INCIDENT_CSV_FIELDS = ['code', 'detected_at', 'resolved_at', 'duration_minutes', 'classroom', 'room_name',
                       'parameter', 'sensor', 'problem', 'actual_value', 'unit', 'expected_min', 'expected_max',
                       'severity', 'status', 'source', 'acknowledged_at', 'acknowledged_by', 'resolved_by',
                       'resolved_automatically', 'notes', 'resolution_note']
OPEN_INCIDENT_STATES = ['open', 'acknowledged', 'investigating']


def _filtered_incidents(form):
    qs = Incident.objects.select_related('classroom', 'acknowledged_by', 'resolved_by')
    if not form.is_valid():
        return qs
    d = form.cleaned_data
    if d['q']:
        q = d['q'].strip()
        qs = qs.filter(Q(code__icontains=q) | Q(classroom__code__icontains=q) | Q(classroom__name__icontains=q)
                       | Q(sensor_name__icontains=q) | Q(problem__icontains=q))
    if d['room']:
        qs = qs.filter(classroom=d['room'])
    if d['status']:
        qs = qs.filter(status=d['status'])
    if d['severity']:
        qs = qs.filter(severity=d['severity'])
    if d['source']:
        qs = qs.filter(source=d['source'])
    if d['date_from']:
        qs = qs.filter(detected_at__date__gte=d['date_from'])
    if d['date_to']:
        qs = qs.filter(detected_at__date__lte=d['date_to'])
    return qs


def _incident_csv(qs):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="incidents.csv"'
    writer = csv.writer(response)
    writer.writerow(INCIDENT_CSV_FIELDS)
    for inc in qs.iterator():
        writer.writerow([
            inc.code, timezone.localtime(inc.detected_at).strftime('%Y-%m-%d %H:%M:%S'),
            timezone.localtime(inc.resolved_at).strftime('%Y-%m-%d %H:%M:%S') if inc.resolved_at else '',
            round(inc.duration.total_seconds() / 60, 1), inc.classroom.code, inc.classroom.name,
            inc.parameter, inc.sensor_name, inc.problem, inc.actual_value, inc.unit, inc.expected_min,
            inc.expected_max, inc.severity, inc.status, inc.source,
            timezone.localtime(inc.acknowledged_at).strftime('%Y-%m-%d %H:%M:%S') if inc.acknowledged_at else '',
            inc.acknowledged_by.get_username() if inc.acknowledged_by else '',
            inc.resolved_by.get_username() if inc.resolved_by else '',
            'yes' if inc.resolved_automatically else 'no', inc.notes, inc.resolution_note,
        ])
    return response


@staff_required
def incidents_list(request):
    form = IncidentFilterForm(request.GET or None)
    qs = _filtered_incidents(form)
    if request.GET.get('format') == 'csv':
        return _incident_csv(qs)
    counts = qs.aggregate(
        total=Count('id'),
        open=Count('id', filter=Q(status__in=OPEN_INCIDENT_STATES)),
        critical=Count('id', filter=Q(severity='critical', status__in=OPEN_INCIDENT_STATES)),
    )
    page = Paginator(qs, 25).get_page(request.GET.get('page'))
    return render(request, 'monitor/incidents.html', {
        'form': form, 'page': page, 'counts': counts, 'nav': 'incidents',
        'query_string': request.GET.urlencode(),
    })


@staff_required
def incident_detail(request, code):
    incident = get_object_or_404(Incident.objects.select_related('classroom', 'acknowledged_by', 'resolved_by'),
                                 code=code)
    form = IncidentActionForm()
    if request.method == 'POST':
        form = IncidentActionForm(request.POST)
        if form.is_valid():
            action = form.cleaned_data['action']
            now = timezone.now()
            user = request.user
            if incident.status == 'resolved' and action != 'investigate':
                messages.error(request, f'{incident.code} is already resolved. Add notes to record a review.')
                return redirect('incident_detail', code=incident.code)
            if incident.acknowledged_at is None:
                incident.acknowledged_at = now
                incident.acknowledged_by = user
            if action == 'acknowledge':
                if incident.status == 'open':
                    incident.status = 'acknowledged'
                text = 'acknowledged'
            elif action == 'respond':
                if incident.responded_at is None:
                    incident.responded_by = user
                    incident.responded_at = now
                if incident.status == 'open':
                    incident.status = 'investigating'
                text = 'marked as responding'
            elif action == 'investigate':
                note = form.cleaned_data['notes'].strip()
                stamp = f'[{timezone.localtime(now):%Y-%m-%d %H:%M}] {user.get_username()}: {note}'
                incident.notes = (incident.notes + '\n' if incident.notes else '') + stamp
                if incident.status != 'resolved':
                    incident.status = 'investigating'
                text = 'investigation note saved'
            else:
                incident.status = 'resolved'
                incident.resolved_at = now
                incident.resolved_by = user
                incident.resolved_automatically = False
                incident.resolution_note = form.cleaned_data['resolution_note'].strip()
                text = 'resolved'
            incident.save()
            AuditLog.record(user, f'incident.{action}', incident.code,
                            detail=(form.cleaned_data['resolution_note'] or form.cleaned_data['notes'] or '')[:500])
            messages.success(request, f'{incident.code}: {text}.')
            return redirect('incident_detail', code=incident.code)
    return render(request, 'monitor/incident_detail.html', {
        'incident': incident, 'form': form, 'nav': 'incidents',
        'history': AuditLog.objects.filter(target=incident.code).select_related('user')[:20],
    })


# ------------------------------------------------------------------ laboratories, environment, search
@staff_required
def laboratories(request):
    rows = room_rows()
    counts = {key: sum(1 for row in rows if row['status'] == key) for key in ('normal', 'warning', 'critical', 'no_data')}
    return render(request, 'monitor/laboratories.html', {
        'rows': rows, 'total_rooms': len(rows), 'counts': counts, 'nav': 'laboratories'})


ENVIRONMENT_PARAMETERS = {
    'humidity': {'label': 'Humidity', 'unit_label': '%RH', 'icon': 'bi-droplet-half', 'nav': 'env_humidity',
                 'blurb': 'Relative humidity measured by the SCD41 sensor.'},
    'light': {'label': 'Light', 'unit_label': 'lux', 'icon': 'bi-sun', 'nav': 'env_light',
              'blurb': 'Illuminance measured by the BH1750 sensor.'},
    'noise': {'label': 'Noise', 'unit_label': 'dB(A)', 'icon': 'bi-soundwave', 'nav': 'env_noise',
              'blurb': 'Sound level measured by the INMP441 microphone.'},
    'air_quality': {'label': 'Air quality (CO₂)', 'unit_label': 'ppm', 'icon': 'bi-wind', 'nav': 'env_air',
                    'blurb': 'Carbon dioxide measured by the SCD41 sensor.'},
}


@staff_required
def environment(request, parameter):
    """One page per measurement: every room's latest value against its own limits, with a trend chart."""
    if parameter not in ENVIRONMENT_PARAMETERS:
        raise Http404('Unknown measurement')
    info = ENVIRONMENT_PARAMETERS[parameter]
    rooms = list(Classroom.objects.select_related('standard').order_by('code'))
    code = request.GET.get('room')
    selected = next((r for r in rooms if r.code == code), rooms[0] if rooms else None)

    table = []
    for room in rooms:
        limit = get_thresholds(room)[parameter]
        latest = room.readings.filter(**{f'{parameter}__isnull': False}).order_by('-timestamp').first()
        if latest is None:
            status, value, when = 'no_data', None, None
        else:
            value = getattr(latest, parameter)
            status = evaluate_parameter(parameter, value, limit).status
            when = latest.timestamp
        table.append({'room': room, 'value': value, 'status': status, 'when': when, 'limit': limit})

    selected_limit = get_thresholds(selected)[parameter] if selected else None
    return render(request, 'monitor/environment.html', {
        'parameter': parameter, 'info': info, 'parameters': ENVIRONMENT_PARAMETERS,
        'table': table, 'selected': selected, 'selected_limit': selected_limit,
        'nav': info['nav'], 'rooms': rooms,
    })


@staff_required
def search(request):
    q = request.GET.get('q', '').strip()
    results = {'rooms': [], 'devices': [], 'incidents': []}
    if q:
        results['rooms'] = Classroom.objects.filter(
            Q(code__icontains=q) | Q(name__icontains=q) | Q(building__icontains=q))[:25]
        results['devices'] = Device.objects.select_related('classroom').filter(
            Q(device_id__icontains=q) | Q(classroom__code__icontains=q))[:25]
        if request.user.is_staff:
            results['incidents'] = Incident.objects.select_related('classroom').filter(
                Q(code__icontains=q) | Q(problem__icontains=q) | Q(classroom__code__icontains=q))[:25]
    return render(request, 'monitor/search.html', {'q': q, 'results': results, 'nav': 'search'})


@staff_required
def emergency_new(request):
    """Staff raise an emergency by hand. It is announced on the dashboard like a sensor incident."""
    if request.method == 'POST':
        form = EmergencyAlertForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            incident = incidents.raise_manual(d['classroom'], d['category'], d['severity'], d['description'],
                                              request.user)
            AuditLog.record(request.user, 'emergency.raised', incident.code,
                            detail=f"{d['classroom'].code}: {d['category']} / {d['severity']}: {d['description']}")
            messages.success(request, f'Emergency {incident.code} raised for {d["classroom"].code}. '
                                      'The dashboard announces it now.')
            return redirect('incident_detail', code=incident.code)
    else:
        form = EmergencyAlertForm()
    return render(request, 'monitor/emergency_new.html', {'form': form, 'nav': 'incidents'})


@staff_required
def report_downloads(request):
    """Download Excel or PDF reports built from the database, with the chosen filters."""
    form = ReportForm(request.GET or None)
    if request.GET.get('download') and form.is_valid():
        f = form.cleaned_data
        if f['file_format'] == 'pdf':
            content, count, truncated = exports.pdf_report(f['report'], f)
            mime = 'application/pdf'
        else:
            content, count, truncated = exports.excel_report(f['report'], f)
            mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        AuditLog.record(request.user, 'report.downloaded', f['report'],
                        detail=f"{f['file_format']} · {count} records · {exports.describe_filters(f)}")
        response = HttpResponse(content, content_type=mime)
        response['Content-Disposition'] = f'attachment; filename="{exports.filename(f["report"], f["file_format"])}"'
        return response
    return render(request, 'monitor/report_downloads.html', {
        'form': form, 'nav': 'downloads', 'report_titles': {k: v['title'] for k, v in exports.REPORTS.items()},
        'pdf_limit': exports.PDF_ROW_LIMIT, 'xlsx_limit': exports.MAX_ROWS,
    })


@staff_json_required
def api_devices(request):
    return JsonResponse({'devices': [
        {**device_to_dict(d), 'classroom': d.classroom.code if d.classroom else None}
        for d in Device.objects.select_related('classroom')
    ]})


# ------------------------------------------------------------------ API
def _api_key_ok(request):
    key = request.headers.get('X-API-KEY', '')
    return hmac.compare_digest(key, settings.SENSOR_API_KEY)


def _validate(data):
    """Check the JSON body. Core sensors are required; professional extras are optional."""
    errors = {}
    values = {}
    for field in REQUIRED_PARAMETERS + OPTIONAL_PARAMETERS + ['pm10']:
        raw = data.get(field)
        if raw is None and field not in REQUIRED_PARAMETERS:
            values[field] = None
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            errors[field] = 'required number' if field in REQUIRED_PARAMETERS else 'must be a number'
            continue
        low, high = VALID_RANGES[field]
        if not low <= value <= high:
            errors[field] = f'must be between {low} and {high}'
        values[field] = value

    occupied = data.get('occupied')
    if occupied is not None and not isinstance(occupied, bool):
        errors['occupied'] = 'must be true or false'

    code = str(data.get('classroom', '')).strip()
    if not code or len(code) > 30:
        errors['classroom'] = 'required classroom code (max 30 characters)'
    return code, values, occupied, errors


def _parse_timestamp(raw, errors):
    """Optional time the device measured the reading (NTP epoch seconds or ISO 8601).

    Used when the ESP32 re-sends readings it stored during a Wi-Fi outage.
    """
    if raw in (None, ''):
        return None
    try:
        if isinstance(raw, (int, float)):
            when = datetime.fromtimestamp(float(raw), tz=dt_timezone.utc)
        else:
            when = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
            if timezone.is_naive(when):
                when = timezone.make_aware(when)
    except (ValueError, OverflowError, OSError):
        errors['timestamp'] = 'must be epoch seconds or ISO 8601'
        return None
    now = timezone.now()
    if when > now + timedelta(minutes=2) or when < now - MAX_BUFFER_AGE:
        errors['timestamp'] = 'must be within the last 24 hours'
        return None
    return when


def _parse_device(data, request, classroom):
    """Register / update the sending device (IoT heartbeat). Returns Device or None."""
    info = data.get('device') if isinstance(data.get('device'), dict) else {}
    device_id = str(info.get('id') or data.get('device_id') or '').strip()[:40]
    if not device_id:
        return None

    def as_int(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    device, _ = Device.objects.get_or_create(device_id=device_id)
    previous_ip, previous_ssid = device.ip_address, device.ssid
    was_offline = device.last_seen is None or not device.online
    device.classroom = classroom
    device.firmware = str(info.get('fw', device.firmware or ''))[:20]
    device.rssi = as_int(info.get('rssi'))
    uptime, heap = as_int(info.get('uptime')), as_int(info.get('heap'))
    device.uptime_s = uptime if uptime is not None and uptime >= 0 else None
    device.free_heap = heap if heap is not None and heap >= 0 else None
    # The device's own address when it reports one; otherwise the address the request came from.
    reported_ip = str(info.get('ip') or '').strip()
    device.ip_address = reported_ip or request.META.get('REMOTE_ADDR') or None
    device.ssid = str(info.get('ssid') or device.ssid or '')[:40]
    device.mac_address = str(info.get('mac') or device.mac_address or '').upper()[:17]
    device.last_seen = timezone.now()
    device.readings_count += 1
    if data.get('buffered') is True:
        device.buffered_count += 1
    device.save()

    # Connection log: Wi-Fi and IP changes, and reconnection after an outage
    if previous_ssid and previous_ssid != device.ssid:
        DeviceConnectionLog.objects.create(device=device, event='wifi_changed',
                                           detail=f'{previous_ssid} -> {device.ssid}')
    if previous_ip and previous_ip != device.ip_address:
        DeviceConnectionLog.objects.create(device=device, event='ip_changed',
                                           detail=f'{previous_ip} -> {device.ip_address}')
    if was_offline and device.readings_count > 1:
        incidents.sync_device(device)   # closes the open device incident, if any
    return device


CHART_FIELDS = ('temperature', 'humidity', 'light', 'noise', 'air_quality')


def _windowed_readings(readings, hours):
    """Average readings into time buckets for the last `hours`, so a 24 h chart stays short and readable.

    Buckets are 1 minute for 1 h, 5 minutes up to 6 h and 15 minutes beyond that. Averaging happens in the
    database per minute, then the minutes are grouped here, so a day of readings is never loaded into memory.
    """
    bucket_minutes = 1 if hours <= 1 else 5 if hours <= 6 else 15
    since = timezone.now() - timedelta(hours=hours)
    per_minute = (readings.filter(timestamp__gte=since)
                  .annotate(minute=TruncMinute('timestamp'))
                  .values('minute')
                  .annotate(**{f'avg_{f}': Avg(f) for f in CHART_FIELDS})
                  .order_by('minute'))
    totals = {}
    for row in per_minute:
        key = int((row['minute'] - since).total_seconds() // (bucket_minutes * 60))
        acc = totals.setdefault(key, {'n': 0, **{f: 0.0 for f in CHART_FIELDS}})
        acc['n'] += 1
        for f in CHART_FIELDS:
            acc[f] += row[f'avg_{f}']
    return [
        {'timestamp': timezone.localtime(since + timedelta(minutes=key * bucket_minutes)).isoformat(),
         **{f: round(acc[f] / acc['n'], 2) for f in CHART_FIELDS}}
        for key, acc in sorted(totals.items())
    ]


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def api_readings(request):
    """POST: device sends a reading.  GET: list recent readings for charts."""
    if request.method == 'POST':
        if not _api_key_ok(request):
            return JsonResponse({'error': 'invalid or missing X-API-KEY header'}, status=401)
        try:
            data = json.loads(request.body or b'{}')
        except json.JSONDecodeError:
            return JsonResponse({'error': 'body must be JSON'}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({'error': 'body must be a JSON object'}, status=400)
        code, values, occupied, errors = _validate(data)
        timestamp = _parse_timestamp(data.get('timestamp'), errors)
        if errors:
            return JsonResponse({'error': 'validation failed', 'fields': errors}, status=400)

        classroom, _ = Classroom.objects.get_or_create(code=code, defaults={'name': code})
        source = data.get('source') if data.get('source') in ('esp32', 'simulator') else 'esp32'
        pm10 = values.pop('pm10')
        device = _parse_device(data, request, classroom)
        buffered = data.get('buffered') is True and timestamp is not None
        reading, analysis, ai = save_reading(classroom, values, timestamp=timestamp, source=source, pm10=pm10,
                                             occupied=occupied, device=device, buffered=buffered)
        if request.headers.get('X-Compact') == '1' or request.GET.get('compact') == '1':
            return JsonResponse(compact_response(reading, ai), status=201)
        return JsonResponse(reading_to_dict(reading, analysis, ai), status=201)

    readings = SensorReading.objects.select_related('classroom')
    code = request.GET.get('classroom')
    if code:
        readings = readings.filter(classroom__code=code)
    try:
        hours = int(request.GET.get('hours', 0))
    except ValueError:
        hours = 0
    if hours:   # time window for the dashboard graphs (1 to 24 hours, averaged into buckets)
        hours = max(1, min(hours, 24))
        return JsonResponse({'classroom': code, 'hours': hours, 'readings': _windowed_readings(readings, hours)})
    try:
        limit = max(1, min(int(request.GET.get('limit', 60)), 500))
    except ValueError:
        limit = 60
    rows = list(readings[:limit])[::-1]   # oldest first for charts
    return JsonResponse({
        'classroom': code,
        'count': len(rows),
        'readings': [
            {'timestamp': timezone.localtime(r.timestamp).isoformat(), **r.values(), **r.extra(),
             'comfort_score': r.comfort_score, 'rule_status': r.rule_status, 'ml_status': r.ml_status,
             'is_anomaly': r.is_anomaly}
            for r in rows
        ],
    })


def api_latest(request):
    readings = SensorReading.objects.select_related('classroom', 'device')
    code = request.GET.get('classroom')
    if code:
        readings = readings.filter(classroom__code=code)
    reading = readings.first()
    if not reading:
        return JsonResponse({'error': 'no readings yet'}, status=404)
    return JsonResponse(_latest_payload(reading))


def _latest_payload(reading):
    data = reading_to_dict(reading)
    data['open_alerts'] = Alert.objects.filter(classroom=reading.classroom, resolved=False).count()
    if data['device'] is None:
        data['device'] = device_to_dict(reading.classroom.devices.order_by('-last_seen').first())
    return data


def api_stream(request):
    """Server-Sent Events: push every new reading to the dashboard the moment it is saved.

    The browser keeps this connection open (EventSource). The server checks the
    database once a second and sends a `reading` event as soon as the detector
    has posted a new reading, so the screen updates automatically with no refresh.
    The stream ends after a few minutes and the browser reconnects by itself.
    """
    code = request.GET.get('classroom', '')
    try:
        last_id = int(request.GET.get('last_id') or request.headers.get('Last-Event-ID') or 0)
    except ValueError:
        last_id = 0

    def events():
        nonlocal last_id
        yield 'retry: 2000\n\n'
        started = time.monotonic()
        last_ping = started
        while time.monotonic() - started < STREAM_SECONDS:
            try:
                readings = SensorReading.objects.all()
                if code:
                    readings = readings.filter(classroom__code=code)
                newest_id = readings.values_list('id', flat=True).first()
                if newest_id and newest_id != last_id:
                    reading = SensorReading.objects.select_related('classroom', 'device').get(id=newest_id)
                    last_id = newest_id
                    payload = json.dumps(_latest_payload(reading), default=str)
                    yield f'id: {last_id}\nevent: reading\ndata: {payload}\n\n'
                elif time.monotonic() - last_ping > 15:
                    yield ': ping\n\n'            # keeps proxies (ngrok) from closing the connection
                    last_ping = time.monotonic()
            finally:
                close_old_connections()
            time.sleep(1)

    response = StreamingHttpResponse(events(), content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response


@staff_required
def api_incidents_stream(request):
    """Push open incident changes to administrators without waiting for another sensor reading."""
    def snapshot_payload():
        active = [
            {
                'id': incident.id,
                'code': incident.code,
                'room': incident.classroom.code,
                'room_name': incident.classroom.name,
                'severity': incident.severity,
                'status': incident.status,
                'problem': incident.problem,
                'detected_at': incident.detected_at.isoformat(),
            }
            for incident in Incident.objects.filter(status__in=OPEN_INCIDENT_STATES)
            .select_related('classroom').order_by('-detected_at')
        ]
        rooms = [
            {
                'code': row['room'].code,
                'name': row['room'].name,
                'status': row['status'],
                'status_label': row['status_label'],
                'updated_at': row['latest'].timestamp.isoformat() if row['latest'] else '',
            }
            for row in room_rows()
        ]
        activities = [
            {
                'room': activity.classroom.code,
                'type': activity.get_activity_type_display(),
                'message': activity.message,
                'created_at': activity.created_at.isoformat(),
            }
            for activity in RoomActivity.objects.select_related('classroom')[:8]
        ]
        return {'incidents': active, 'rooms': rooms, 'activities': activities}

    def events():
        previous = None
        started = time.monotonic()
        last_ping = started
        while time.monotonic() - started < STREAM_SECONDS:
            try:
                payload = snapshot_payload()
                signature = tuple(
                    (item['id'], item['severity'], item['status'], item['problem'])
                    for item in payload['incidents']
                ) + tuple((room['code'], room['status']) for room in payload['rooms']) + tuple(
                    (activity['room'], activity['message'], activity['created_at'])
                    for activity in payload['activities']
                )
                if previous is None:
                    yield f'event: snapshot\ndata: {json.dumps(payload)}\n\n'
                    previous = signature
                elif signature != previous:
                    yield f'event: incidents\ndata: {json.dumps(payload)}\n\n'
                    previous = signature
                elif time.monotonic() - last_ping > 15:
                    yield ': ping\n\n'
                    last_ping = time.monotonic()
            finally:
                close_old_connections()
            time.sleep(1)

    response = StreamingHttpResponse(events(), content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response


def api_classrooms(request):
    return JsonResponse({'classrooms': [
        {'code': c.code, 'name': c.name, 'building': c.building} for c in Classroom.objects.all()
    ]})


# ------------------------------------------------------------------ account (any signed-in user)
def account_role(user):
    if user.is_superuser:
        return 'Super Administrator'
    if user.is_staff:
        return 'Administrator'
    if RoomAccount.objects.filter(user=user).exists():
        return 'Room Client'
    return 'User'


@login_required
def account_profile(request):
    profile = UserProfile.for_user(request.user)
    room_account = RoomAccount.objects.select_related('classroom').filter(user=request.user).first()
    if request.method == 'POST':
        form = AccountProfileForm(request.POST, request.FILES)
        if form.is_valid():
            data = form.cleaned_data
            user = request.user
            user.first_name = data['first_name'].strip()
            user.last_name = data['last_name'].strip()
            user.email = data['email'] or ''
            user.save(update_fields=['first_name', 'last_name', 'email'])
            profile.phone = data['phone'].strip()
            if data.get('remove_photo') and profile.photo:
                profile.photo.delete(save=False)
                profile.photo = ''
            if data.get('photo'):
                profile.photo = data['photo']
            profile.save()
            AuditLog.record(request.user, 'account.profile.updated', user.get_username(), 'Profile details saved')
            messages.success(request, 'Profile saved.')
            return redirect('account_profile')
    else:
        user = request.user
        form = AccountProfileForm(initial={
            'first_name': user.first_name, 'last_name': user.last_name,
            'email': user.email, 'phone': profile.phone,
        })
    return render(request, 'monitor/account_profile.html', {
        'form': form, 'profile': profile, 'role': account_role(request.user),
        'room_account': room_account, 'nav': 'account_profile',
    })


def _style_form(form):
    for field in form.fields.values():
        field.widget.attrs['class'] = 'form-control'


@login_required
def account_password(request):
    if request.method == 'POST':
        form = PasswordChangeForm(request.user, request.POST)
        _style_form(form)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)   # keep this session signed in
            AuditLog.record(request.user, 'account.password.changed', user.get_username(), '')
            messages.success(request, 'Password changed.')
            return redirect('account_password')
    else:
        form = PasswordChangeForm(request.user)
        _style_form(form)
    return render(request, 'monitor/account_password.html', {'form': form, 'nav': 'account_password'})


@login_required
def account_settings(request):
    profile = UserProfile.for_user(request.user)
    if request.method == 'POST':
        form = AccountSettingsForm(request.POST, instance=profile)
        if form.is_valid():
            form.save()
            AuditLog.record(request.user, 'account.settings.updated', request.user.get_username(), '')
            messages.success(request, 'Settings saved.')
            return redirect('account_settings')
    else:
        form = AccountSettingsForm(instance=profile)
    return render(request, 'monitor/account_settings.html', {'form': form, 'nav': 'account_settings'})


# ------------------------------------------------------------------ about (any signed-in user)
@login_required(login_url='login')
def about(request):
    """Short description of the project, shown from the sidebar."""
    return render(request, 'monitor/about.html', {'nav': 'about', 'site': SystemSettings.load()})
