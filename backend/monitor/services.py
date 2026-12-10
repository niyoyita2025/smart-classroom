"""Save readings, run the full AI pipeline and create alerts.

Pipeline for every new reading:
    validate (views) -> rules engine -> ML comfort prediction -> anomaly score
    -> save -> sensor-health check -> 30-min forecast -> explanation
    -> actuator commands (fan / lights / alarm) -> alerts
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.db import transaction
from django.db.models import Avg, Count, Max, Min
from django.utils import timezone

from . import anomaly, control, forecast, ml
from .models import Alert, SensorReading
from . import incidents
from .rules import LABELS, PARAMETER_ORDER, analyze, get_thresholds

ALERT_DEDUP_MINUTES = 10      # do not repeat the same AI alert more often than this


def save_reading(classroom, values, timestamp=None, source='esp32', pm10=None, occupied=None,
                 device=None, buffered=False):
    """Store one reading with its AI results.

    Returns (reading, analysis, ai) where `ai` holds forecast, explanation,
    anomaly, sensor health and actuator commands.
    """
    limits = get_thresholds(classroom)
    analysis = analyze(values, limits, occupied=occupied)
    # Model inference happens before the database transaction so a slow model
    # never keeps the database locked.
    ml_status, ml_conf = ml.predict(values)
    a_score, a_flag = anomaly.score(values, occupied)
    with transaction.atomic():
        return _store(classroom, values, timestamp, source, pm10, occupied, device, buffered,
                      limits, analysis, ml_status, ml_conf, a_score, a_flag)


def _store(classroom, values, timestamp, source, pm10, occupied, device, buffered,
           limits, analysis, ml_status, ml_conf, a_score, a_flag):
    reading = SensorReading.objects.create(
        classroom=classroom,
        device=device,
        timestamp=timestamp or timezone.now(),
        source=source,
        buffered=buffered,
        comfort_score=analysis.score,
        rule_status=analysis.status,
        ml_status=ml_status or '',
        ml_confidence=ml_conf,
        anomaly_score=a_score,
        is_anomaly=a_flag,
        pm10=pm10,
        occupied=occupied,
        **{p: values.get(p) for p in PARAMETER_ORDER},
    )
    incidents.sync(classroom, reading, analysis, limits)
    alerts = [
        Alert(classroom=classroom, reading=reading, parameter=r.parameter,
              level=r.status, message=r.message, recommendation=r.recommendation)
        for r in analysis.problems
    ]

    ai = ai_insights(reading, analysis, limits)
    if buffered:
        ai['actions'] = control.current_state(classroom)   # old data must not drive relays
    else:
        ai['actions'] = control.decide(classroom, values, analysis, occupied, ai['forecast'], limits)
        alerts += _ai_alerts(classroom, reading, ai, limits)
    Alert.objects.bulk_create(alerts)
    return reading, analysis, ai


def ai_insights(reading, analysis, limits=None):
    """Everything the AI says about one reading (not stored, recomputed on demand)."""
    limits = limits or get_thresholds(reading.classroom)
    values = reading.values()
    fc = forecast.forecast_for(reading)
    ai = {
        'forecast': fc,
        'explanation': ml.explain(values),
        'anomaly': {'score': reading.anomaly_score, 'is_anomaly': reading.is_anomaly},
        'sensor_health': anomaly.sensor_health(reading) if reading.source != 'demo' else [],
        'predictions': [],
    }
    if fc:
        for target, f in fc['targets'].items():
            limit = limits[target]['ideal_max']
            if f['predicted'] > limit >= f['now']:
                unit = limits[target]['unit']
                ai['predictions'].append({
                    'parameter': target,
                    'message': f'{LABELS[target]} is forecast to reach {f["predicted"]:.0f} {unit} '
                               f'in {fc["horizon_min"]} min (limit {limit:g} {unit}).',
                    'recommendation': ('Open windows and doors now, before the air becomes stuffy.'
                                       if target == 'air_quality' else
                                       'Start ventilation or fans now and close curtains against the sun.'),
                })
    ai['summary'] = ai_summary(reading, analysis, ai)
    return ai


def ai_summary(reading, analysis, ai):
    """One plain-language paragraph that combines all the AI parts."""
    parts = [f'The classroom is {reading.rule_status.lower()} (comfort score {reading.comfort_score}/100).']
    if reading.ml_status:
        agree = 'agrees' if reading.ml_status == reading.rule_status else 'disagrees'
        parts.append(f'The ML model {agree}: it predicts {reading.ml_status} '
                     f'({round((reading.ml_confidence or 0) * 100)}% confidence).')
    exp = ai.get('explanation')
    if exp and exp['factors']:
        names = ', '.join(f['label'] for f in exp['factors'][:2])
        parts.append(f'Main cause of discomfort: {names}.')
    fc = ai.get('forecast')
    if fc and 'air_quality' in fc['targets']:
        co2 = fc['targets']['air_quality']
        parts.append(f'CO₂ is {co2["trend"]} and should be about {co2["predicted"]:.0f} ppm '
                     f'in {fc["horizon_min"]} minutes.')
    if ai['sensor_health']:
        parts.append('A sensor may be faulty — see sensor health.')
    elif reading.is_anomaly:
        parts.append('This combination of readings is unusual for this classroom.')
    return ' '.join(parts)


def _ai_alerts(classroom, reading, ai, limits):
    """Predictive, anomaly and sensor-health alerts (de-duplicated)."""
    since = timezone.now() - timedelta(minutes=ALERT_DEDUP_MINUTES)
    recent = set(Alert.objects.filter(classroom=classroom, resolved=False, created_at__gte=since,
                                       parameter__in=['forecast', 'anomaly', 'sensor'])
                 .values_list('parameter', flat=True))
    new = []

    def add(kind, level, message, recommendation):
        if kind not in recent:
            recent.add(kind)
            new.append(Alert(classroom=classroom, reading=reading, parameter=kind, level=level,
                             message=message[:200], recommendation=recommendation[:300]))

    for p in ai['predictions']:
        add('forecast', 'info', p['message'], p['recommendation'])
    for msg in ai['sensor_health']:
        add('sensor', 'warning', msg, 'Inspect the ESP32 node: check wiring, power and that the sensor is not covered.')
    if reading.is_anomaly and not ai['sensor_health']:
        add('anomaly', 'warning',
            f'Unusual readings for this classroom (anomaly score {reading.anomaly_score:.2f}).',
            'Check what is happening in the room (event, broken window, generator, cleaning) or the sensor.')
    return new


def device_to_dict(device):
    if device is None:
        return None
    return {
        'id': device.device_id, 'online': device.online, 'firmware': device.firmware,
        'rssi': device.rssi, 'signal': device.signal, 'uptime_s': device.uptime_s,
        'free_heap': device.free_heap, 'readings': device.readings_count,
        'buffered': device.buffered_count, 'ip': device.ip_address,
        'ssid': device.ssid, 'mac': device.mac_address,
        'last_seen': timezone.localtime(device.last_seen).isoformat() if device.last_seen else None,
    }


def reading_to_dict(reading, analysis=None, ai=None):
    analysis = analysis or analyze(reading.values(), get_thresholds(reading.classroom), occupied=reading.occupied)
    if ai is None:
        ai = ai_insights(reading, analysis)
        ai['actions'] = control.current_state(reading.classroom)
    return {
        'id': reading.id,
        'classroom': reading.classroom.code,
        'timestamp': timezone.localtime(reading.timestamp).isoformat(),
        'values': reading.values(),
        'pm10': reading.pm10,
        'occupied': reading.occupied,
        'parameters': {
            p: {
                'value': r.value, 'unit': r.unit, 'status': r.status,
                'label': LABELS[p], 'message': r.message,
            }
            for p, r in analysis.results.items()
        },
        'comfort_score': reading.comfort_score,
        'rule_status': reading.rule_status,
        'ml_status': reading.ml_status or None,
        'ml_confidence': reading.ml_confidence,
        'recommendations': [p['recommendation'] for p in ai['predictions']] + analysis.recommendations,
        'source': reading.source,
        'buffered': reading.buffered,
        'ai': ai,
        'actions': ai['actions'],
        'device': device_to_dict(reading.device),
        'incidents': incidents.open_payload(reading.classroom),
    }


def compact_response(reading, ai):
    """Small reply for the ESP32 (less RAM, faster over weak Wi-Fi)."""
    fc = (ai.get('forecast') or {}).get('targets', {})
    a = ai['actions']
    return {
        'id': reading.id,
        'score': reading.comfort_score,
        'status': reading.rule_status,
        'ml': reading.ml_status or None,
        'anomaly': reading.is_anomaly,
        'co2_30min': fc.get('air_quality', {}).get('predicted'),
        'actions': {'fan': a['fan'], 'lights': a['lights'], 'alarm': a['alarm']},
    }


def _avg(items):
    items = [v for v in items if v is not None]
    return round(sum(items) / len(items), 1) if items else None


def pattern_report(readings):
    """AI part 3: find patterns in stored data for the reports page."""
    limits = get_thresholds()
    total = readings.count()
    if total == 0:
        return None

    summary = readings.aggregate(
        **{f'{p}_avg': Avg(p) for p in PARAMETER_ORDER},
        **{f'{p}_min': Min(p) for p in PARAMETER_ORDER},
        **{f'{p}_max': Max(p) for p in PARAMETER_ORDER},
        score_avg=Avg('comfort_score'),
    )
    stats = []
    for p in PARAMETER_ORDER:
        measured = readings.filter(**{f'{p}__isnull': False})
        n = measured.count()
        if n == 0:
            continue   # this sensor was not installed in the period
        lim = limits[p]
        outside = measured.exclude(**{f'{p}__gte': lim['ideal_min'], f'{p}__lte': lim['ideal_max']}).count()
        stats.append({
            'parameter': p, 'label': LABELS[p], 'unit': lim['unit'],
            'avg': summary[f'{p}_avg'], 'min': summary[f'{p}_min'], 'max': summary[f'{p}_max'],
            'outside_pct': round(100 * outside / n, 1),
            'ideal': f"{lim['ideal_min']:g}–{lim['ideal_max']:g}",
        })
    measured_params = [s['parameter'] for s in stats]

    status_counts = {
        row['rule_status']: row['n']
        for row in readings.order_by().values('rule_status').annotate(n=Count('id'))
    }

    # Average values for each hour of the day (local time)
    hourly = defaultdict(lambda: defaultdict(list))
    for r in readings.only('timestamp', *PARAMETER_ORDER, 'comfort_score').iterator():
        hour = timezone.localtime(r.timestamp).hour
        for p in measured_params:
            hourly[hour][p].append(getattr(r, p))
        hourly[hour]['score'].append(r.comfort_score)
    hours = sorted(hourly)
    hourly_avg = {key: [_avg(hourly[h][key]) for h in hours] for key in measured_params + ['score']}

    alerts = Alert.objects.filter(reading__in=readings, parameter__in=PARAMETER_ORDER)
    issue_counts = Counter(alerts.values_list('parameter', flat=True))
    top_issues = [
        {'parameter': p, 'label': LABELS[p], 'count': n}
        for p, n in issue_counts.most_common()
    ]

    # Plain-language findings
    findings = []
    # Only trust hours with enough readings (a few test readings should not decide a pattern)
    idx = [i for i, h in enumerate(hours) if len(hourly[h]['score']) >= 5] or list(range(len(hours)))

    def pick(key, best):
        options = [i for i in idx if hourly_avg[key][i] is not None]
        if not options:
            return None, None
        i = (max if best else min)(options, key=lambda i: hourly_avg[key][i])
        return hours[i], hourly_avg[key][i]

    if idx:
        worst_hour, _ = pick('score', best=False)
        best_hour, _ = pick('score', best=True)
        findings.append(f'Comfort is lowest around {worst_hour:02d}:00 and highest around {best_hour:02d}:00.')
        hottest, temp = pick('temperature', best=True)
        findings.append(f'The classroom is hottest around {hottest:02d}:00 (average {temp:.1f} °C).')
        stuffiest, air = pick('air_quality', best=True)
        findings.append(f'CO₂ is highest around {stuffiest:02d}:00 '
                        f'(average {air:.0f} ppm) — ventilate before this time.')
        if 'pm25' in measured_params:
            dustiest, dust = pick('pm25', best=True)
            findings.append(f'Dust (PM2.5) is highest around {dustiest:02d}:00 (average {dust:.0f} µg/m³).')
    if top_issues:
        findings.append(f'The most frequent problem is {top_issues[0]["label"]} '
                        f'({top_issues[0]["count"]} alerts).')
    for s in stats:
        if s['outside_pct'] >= 30:
            findings.append(f'{s["label"]} was outside the ideal range {s["outside_pct"]}% of the time.')

    # Occupancy and energy insights from the presence sensor
    occupancy = None
    known = readings.filter(occupied__isnull=False)
    if known.exists():
        occupied_n = known.filter(occupied=True).count()
        empty = known.filter(occupied=False)
        wasted = empty.filter(light__gt=300).count()
        occupancy = {
            'occupied_pct': round(100 * occupied_n / known.count(), 1),
            'empty_readings': empty.count(),
            'lights_wasted_pct': round(100 * wasted / empty.count(), 1) if empty.exists() else 0,
        }
        findings.append(f'The room was occupied {occupancy["occupied_pct"]}% of the measured time.')
        if wasted:
            findings.append(f'Lights were left on in the empty room {occupancy["lights_wasted_pct"]}% of the '
                            f'empty time — automatic light control could save energy.')

    # Machine learning on the stored data
    anomalies = readings.filter(is_anomaly=True).count()
    with_ml = readings.exclude(ml_status='')
    ml_n = with_ml.count()
    agreement = None
    if ml_n:
        same = sum(1 for rs, ms in with_ml.values_list('rule_status', 'ml_status') if rs == ms)
        agreement = round(100 * same / ml_n, 1)
        findings.append(f'The ML model agreed with the rules for {agreement}% of readings; '
                        f'differences show where students may feel the room differently from the limits.')
    if anomalies:
        findings.append(f'The anomaly detector flagged {anomalies} unusual readings '
                        f'({round(100 * anomalies / total, 1)}%).')

    return {
        'total': total,
        'anomalies': anomalies,
        'ml_agreement': agreement,
        'score_avg': round(summary['score_avg'] or 0, 1),
        'stats': stats,
        'measured': measured_params,
        'labels': {p: LABELS[p] for p in measured_params},
        'status_counts': {k: status_counts.get(k, 0) for k in ['Good', 'Moderate', 'Poor']},
        'hours': [f'{h:02d}:00' for h in hours],
        'hourly': hourly_avg,
        'top_issues': top_issues,
        'occupancy': occupancy,
        'findings': findings,
    }
