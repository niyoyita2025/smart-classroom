"""Fleet-wide figures for the overview, laboratories and environment pages. All numbers come from the database.

Room status uses the same rule everywhere:
- critical if the room has an open critical incident,
- warning if it has any other open incident,
- otherwise the status of its latest reading (Good / Moderate / Poor),
- no_data if it has never sent a reading. A room without data is never shown as normal.
"""
from datetime import timedelta

from django.utils import timezone

from .models import Classroom, Device, Incident, MaintenanceRequest, RoomAccount, RoomActivity, SensorReading
from .rules import PARAMETER_ORDER

OPEN_STATES = ['open', 'acknowledged', 'investigating']
READING_TO_STATUS = {'Good': 'normal', 'Moderate': 'warning', 'Poor': 'critical'}
STATUS_LABEL = {'normal': 'Normal', 'warning': 'Warning', 'critical': 'Critical', 'no_data': 'No data'}


def room_status(room, open_incidents=None):
    """Return (status, open_incident_count) for one room."""
    if open_incidents is None:
        open_incidents = list(Incident.objects.filter(classroom=room, status__in=OPEN_STATES))
    if room.management_status in ('critical', 'warning'):
        return room.management_status, len(open_incidents)
    if any(i.severity == 'critical' for i in open_incidents):
        return 'critical', len(open_incidents)
    if open_incidents:
        return 'warning', len(open_incidents)
    latest = room.readings.order_by('-timestamp').only('rule_status').first()
    if latest is None:
        return 'no_data', 0
    return READING_TO_STATUS.get(latest.rule_status, 'no_data'), 0


def room_rows():
    """One row per laboratory, for the laboratories page and the overview."""
    rows = []
    open_by_room = {}
    for inc in Incident.objects.filter(status__in=OPEN_STATES).select_related('classroom'):
        open_by_room.setdefault(inc.classroom_id, []).append(inc)
    for room in Classroom.objects.select_related('standard').order_by('code'):
        incidents = open_by_room.get(room.id, [])
        status, open_count = room_status(room, incidents)
        latest = room.readings.order_by('-timestamp').first()
        devices = list(room.devices.all())
        rows.append({
            'room': room,
            'status': status,
            'status_label': STATUS_LABEL[status],
            'open_incidents': open_count,
            'devices_total': len(devices),
            'devices_online': sum(1 for d in devices if d.online),
            'latest': latest,
            'channels': sum(1 for p in PARAMETER_ORDER if latest and getattr(latest, p) is not None),
            'sensors_total': room.sensors.count(),
            'sensors_active': room.sensors.filter(status='active').count(),
        })
    return rows


def performance_week(days=7):
    """Rooms per status for each of the last `days` days, oldest first.

    A room counts as critical on a day if it had a critical incident detected that day, as warning if it had
    only other incidents, and as normal otherwise. Rooms are not counted from readings, so this is a history
    of incidents, not a live status.
    """
    today = timezone.localdate()
    start = today - timedelta(days=days - 1)
    buckets = {start + timedelta(days=offset): {'critical': set(), 'warning': set()} for offset in range(days)}
    for inc in Incident.objects.filter(detected_at__date__gte=start).only('classroom_id', 'severity', 'detected_at'):
        day = timezone.localtime(inc.detected_at).date()
        if day in buckets:
            buckets[day]['critical' if inc.severity == 'critical' else 'warning'].add(inc.classroom_id)
    rooms_total = Classroom.objects.count()
    series = []
    for day, found in buckets.items():
        critical = len(found['critical'])
        warning = len(found['warning'] - found['critical'])
        series.append({
            'day': day.strftime('%a'),
            'normal': max(rooms_total - critical - warning, 0),
            'warning': warning,
            'critical': critical,
        })
    return series


def fleet_overview():
    rows = room_rows()
    devices = Device.objects.all()
    online = sum(1 for d in devices if d.online)
    last_seen = max((d.last_seen for d in devices if d.last_seen), default=None)
    counts = {'normal': 0, 'warning': 0, 'critical': 0, 'no_data': 0}
    for row in rows:
        counts[row['status']] += 1
    rooms_active = sum(1 for row in rows if row['devices_online'] > 0)   # a room is active while its device reports
    return {
        'rooms_total': len(rows),
        'rooms_active': rooms_active,
        'rooms_offline': len(rows) - rooms_active,
        'room_accounts_active': RoomAccount.objects.filter(active=True).count(),
        'status_counts': counts,
        'performance': performance_week(),
        'devices_total': devices.count(),
        'devices_online': online,
        'devices_offline': devices.count() - online,
        'channels_reporting': sum(row['channels'] for row in rows),
        'open_incidents': Incident.objects.filter(status__in=OPEN_STATES).count(),
        'fire_open': Incident.objects.filter(status__in=OPEN_STATES, category='fire').count(),
        'incidents_total': Incident.objects.count(),
        'maintenance_pending': MaintenanceRequest.objects.exclude(status='completed').count(),
        'recent_incidents': Incident.objects.select_related('classroom').order_by('-detected_at')[:6],
        'recent_activities': RoomActivity.objects.select_related('classroom', 'created_by')[:8],
        'last_device_seen': last_seen,
        'readings_total': SensorReading.objects.count(),
        'rows': rows[:8],
    }
