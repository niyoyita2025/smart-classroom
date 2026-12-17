"""Incident management: emergencies, device failures and their automatic open / escalate / close rules.

Measurement incidents (one per room and parameter at a time, so a continuing problem is recorded once):
- A warning or critical result opens an incident, or updates the open one.
- A warning that becomes critical escalates the open incident.
- A normal result counts towards recovery. After `recovery_readings` normal readings in a row the
  incident is resolved automatically.
- A missing value (sensor not fitted or disconnected) is skipped. It is never treated as zero or normal.

Device incidents: a room's device that stops reporting opens a device incident; it closes when the
device reports again.

Manual emergencies are raised by staff and closed by staff. Incidents are never deleted.
"""
from django.utils import timezone

from . import notify
from .models import DeviceConnectionLog, Device, Incident, SystemSettings
from .rules import PARAMETER_ORDER, SENSOR_NAMES

OPEN_STATES = ['open', 'acknowledged', 'investigating']

CATEGORY_FOR_PARAMETER = {
    'temperature': 'temperature', 'humidity': 'humidity', 'light': 'light', 'noise': 'noise',
    'air_quality': 'air_quality', 'pm25': 'air_quality', 'voc_index': 'air_quality',
}
CATEGORY_LABELS = dict(Incident.CATEGORIES)


def sync(classroom, reading, analysis, limits):
    """Apply one analysed reading to the room's incidents. Returns the incidents touched."""
    recovery_readings = SystemSettings.load().recovery_readings
    touched = []
    for parameter in PARAMETER_ORDER:
        result = analysis.results.get(parameter)
        if result is None:   # no value for this sensor: do not guess
            continue
        incident = (Incident.objects.filter(classroom=classroom, parameter=parameter, status__in=OPEN_STATES)
                    .order_by('-detected_at').first())
        now = reading.timestamp

        if result.status == 'good':
            if incident is None:
                continue
            incident.good_streak += 1
            if incident.good_streak >= recovery_readings:
                incident.status = 'resolved'
                incident.resolved_at = now
                incident.resolved_automatically = True
                incident.resolution_note = (
                    f'Back within the ideal range after {incident.good_streak} normal readings '
                    f'(value {result.value:g} {result.unit}).')
            incident.save()
            touched.append(incident)
            continue

        if incident is None:
            incident = Incident.objects.create(
                classroom=classroom,
                category=CATEGORY_FOR_PARAMETER[parameter],
                parameter=parameter,
                sensor_name=SENSOR_NAMES.get(parameter, ''),
                problem=result.message,
                unit=result.unit,
                actual_value=result.value,
                expected_min=limits[parameter]['ideal_min'],
                expected_max=limits[parameter]['ideal_max'],
                severity=result.status,
                source=reading.source,
                responsible=classroom.responsible,
                detected_at=now,
                last_seen_at=now,
            )
            notify.send_incident_email(incident, 'opened')
        else:
            incident.good_streak = 0
            incident.problem = result.message
            incident.actual_value = result.value
            incident.last_seen_at = now
            escalated = result.status == 'critical' and incident.severity == 'warning'
            if escalated:
                incident.severity = 'critical'
                incident.escalated_at = now
            incident.save()
            if escalated:
                notify.send_incident_email(incident, 'escalated')
        touched.append(incident)
    return touched


def raise_manual(classroom, category, severity, description, user):
    """A staff member raises an emergency by hand. It is announced like any other incident."""
    return Incident.objects.create(
        classroom=classroom,
        category=category,
        severity=severity,
        problem=description[:200],
        source='manual',
        issued_by=user if getattr(user, 'is_authenticated', False) else None,
        responsible=classroom.responsible,
        detected_at=timezone.now(),
        last_seen_at=timezone.now(),
    )


def sync_device(device, now=None):
    """Open an incident if this room device has stopped reporting; close it when it reports again.

    Returns the incident opened or closed, or None.
    """
    now = now or timezone.now()
    if device.classroom_id is None:   # not assigned to a room yet
        return None
    open_incident = (Incident.objects.filter(device=device, category='device', status__in=OPEN_STATES)
                     .order_by('-detected_at').first())
    if not device.online and open_incident is None:
        if device.last_seen is None:   # never reported: nothing to time yet
            return None
        incident = Incident.objects.create(
            classroom=device.classroom, category='device', device=device, severity='warning',
            problem=f'Device {device.device_id} stopped reporting', source='esp32',
            responsible=device.classroom.responsible, detected_at=device.last_seen, last_seen_at=device.last_seen,
        )
        DeviceConnectionLog.objects.create(device=device, event='offline', created_at=now,
                                           detail=f'Last report {device.last_seen:%Y-%m-%d %H:%M:%S}')
        return incident
    if device.online and open_incident is not None:
        open_incident.status = 'resolved'
        open_incident.resolved_at = now
        open_incident.resolved_automatically = True
        open_incident.resolution_note = 'Device reconnected and is sending data again.'
        open_incident.save()
        DeviceConnectionLog.objects.create(device=device, event='reconnected', created_at=now,
                                           detail='Reconnected to the server')
        return open_incident
    return None


def sync_devices(now=None):
    """Run sync_device for every device assigned to a room. Returns the incidents opened or closed."""
    changed = []
    for device in Device.objects.filter(classroom__isnull=False).select_related('classroom'):
        result = sync_device(device, now)
        if result is not None:
            changed.append(result)
    return changed


def open_payload(classroom):
    """Open incidents for the dashboard (JSON-ready). Missing measurements stay null."""
    return [
        {
            'id': inc.id,
            'code': inc.code,
            'category': inc.category,
            'category_label': CATEGORY_LABELS.get(inc.category, inc.category),
            'parameter': inc.parameter,
            'severity': inc.severity,
            'status': inc.status,
            'problem': inc.problem,
            'sensor': inc.sensor_name,
            'actual': inc.actual_value,
            'expected_min': inc.expected_min,
            'expected_max': inc.expected_max,
            'unit': inc.unit,
            'detected_at': inc.detected_at.isoformat(),
            'source': inc.source,
        }
        for inc in Incident.objects.filter(classroom=classroom, status__in=OPEN_STATES)
        .order_by('detected_at')
    ]


def alert_settings_payload(site):
    """The alert settings the dashboard needs (sent as JSON to the browser)."""
    return {
        'notifications': site.notifications_enabled,
        'sound': site.alarm_sound,
        'voice': site.voice_enabled,
        'lang': site.voice_lang,
        'voiceName': site.voice_name,
        'volume': site.volume,
        'repeatMs': site.repeat_minutes * 60000,
        'escalationMs': site.escalation_minutes * 60000,
        'criticalPriority': site.critical_priority,
        'announceRecovery': site.announce_recovery,
    }
