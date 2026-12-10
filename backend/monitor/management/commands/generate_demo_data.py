"""Fill the database with realistic past readings so charts and reports have data.

    python manage.py generate_demo_data --days 7

Simulates class days from 07:00 to 18:00, one reading every 10 minutes:
  * temperature rises in the afternoon, humidity falls as it warms
  * daylight changes during the day, lights are sometimes forgotten off
  * noise is high during lessons, lower during the 12:00-13:00 break
  * air gets stuffy (CO2 ppm rises) during each lesson and recovers in breaks
  * dust (PM2.5) is higher in the morning traffic rush
  * VOC rises after early-morning cleaning
  * the presence sensor shows when the room is empty (and lights left on)
"""
import math
import random
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from monitor import anomaly, ml
from monitor.models import Alert, Classroom, SensorReading
from monitor.rules import analyze, get_thresholds

ROOM_PROFILE = {
    # temperature offset, lesson noise, crowding (air quality)
    'NYA-A101': {'temp': 1.5, 'noise': 52, 'crowd': 1.3},
    'NYA-LAB2': {'temp': 0.5, 'noise': 46, 'crowd': 0.9},
}


def simulate(when, profile, rng):
    hour = when.hour + when.minute / 60
    weekend = when.weekday() >= 5
    in_break = 12 <= hour < 13
    in_lesson = not weekend and not in_break

    # Temperature: peaks around 14:00
    temp = 20.5 + profile['temp'] + 4.8 * math.sin(math.pi * (hour - 7) / 13) + rng.gauss(0, 0.6)
    if rng.random() < 0.06 and 12 <= hour < 17:
        temp += rng.uniform(2, 4)          # very hot afternoon
    humidity = 60 - (temp - 20) * 1.8 + rng.gauss(0, 4)
    if rng.random() < 0.05:
        humidity += rng.uniform(10, 18)    # rainy day

    # Presence sensor: full during lessons, sometimes used in the break
    if in_lesson:
        occupied = rng.random() < 0.95
    elif in_break:
        occupied = rng.random() < 0.3
    else:
        occupied = rng.random() < 0.08
    in_lesson = in_lesson and occupied

    daylight = max(0, 900 * math.sin(math.pi * (hour - 6) / 13))
    if occupied:
        lights_on = rng.random() > 0.12    # sometimes lights are forgotten off
    else:
        lights_on = rng.random() < 0.35    # ...or left on when everyone leaves
    light = daylight * 0.45 + (350 if lights_on else 0) + rng.gauss(0, 40)
    light = max(15, light)

    # Dust: road traffic in the morning rush, occasional dusty wind
    pm25 = 4 + (7 if 7 <= hour < 9 else 0) + (2.5 if occupied else 0) + abs(rng.gauss(0, 2.5))
    if rng.random() < 0.04:
        pm25 += rng.uniform(15, 35)
    pm10 = pm25 * 1.7 + abs(rng.gauss(0, 4))

    # VOC: cleaning products early morning, markers and people during lessons
    voc = 85 + (25 if occupied else 0) + rng.gauss(0, 12)
    if hour < 8 and rng.random() < 0.4:
        voc += rng.uniform(80, 170)

    if in_lesson:
        noise = profile['noise'] + rng.gauss(0, 6)
        if rng.random() < 0.1:
            noise += rng.uniform(8, 15)    # group work / discussion
    else:
        noise = 40 + rng.gauss(0, 4)

    minutes_into_lesson = (hour - 7) % 2 * 60   # 2-hour lessons
    if in_lesson:
        air = 550 + profile['crowd'] * minutes_into_lesson * 5.5 + rng.gauss(0, 60)
    else:
        air = 480 + rng.gauss(0, 40)

    return {
        'temperature': round(temp, 1),
        'humidity': round(min(95, max(15, humidity)), 1),
        'light': round(light),
        'noise': round(max(30, noise), 1),
        'air_quality': round(max(400, air)),
        'pm25': round(pm25, 1),
        'voc_index': round(max(1, min(500, voc))),
    }, {'pm10': round(pm10, 1), 'occupied': occupied}


class Command(BaseCommand):
    help = 'Generate realistic historical classroom readings for the demo.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=7)
        parser.add_argument('--clear', action='store_true', help='Delete existing demo data first')
        parser.add_argument('--seed', type=int, default=7)

    @transaction.atomic
    def handle(self, *args, **opts):
        rng = random.Random(opts['seed'])
        rooms = list(Classroom.objects.all())
        if not rooms:
            self.stderr.write('No classrooms. Run: python manage.py setup_demo')
            return
        if opts['clear']:
            SensorReading.objects.filter(source='demo').delete()

        limits = get_thresholds()
        now = timezone.localtime()
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        total = 0
        for room in rooms:
            profile = ROOM_PROFILE.get(room.code, {'temp': 1.0, 'noise': 57, 'crowd': 1.0})
            items = []
            for d in range(opts['days'], -1, -1):
                day = today - timedelta(days=d)
                t = day.replace(hour=7)
                while t.hour < 18 and t < now:
                    items.append((t, *simulate(t, profile, rng)))
                    t += timedelta(minutes=10)

            predictions = ml.predict_many([v for _, v, _ in items])
            scores = anomaly.score_many([(v, e['occupied']) for _, v, e in items])
            readings, analyses = [], []
            for (when, values, extra), (ml_status, ml_conf), (a_score, a_flag) in zip(items, predictions, scores):
                a = analyze(values, limits, occupied=extra['occupied'])
                analyses.append(a)
                readings.append(SensorReading(
                    classroom=room, timestamp=when, source='demo',
                    comfort_score=a.score, rule_status=a.status,
                    ml_status=ml_status or '', ml_confidence=ml_conf,
                    anomaly_score=a_score, is_anomaly=a_flag, **values, **extra,
                ))
            readings = SensorReading.objects.bulk_create(readings)

            alerts = []
            for reading, a in zip(readings, analyses):
                for r in a.problems:
                    alerts.append(Alert(
                        classroom=room, reading=reading, parameter=r.parameter, level=r.status,
                        message=r.message, recommendation=r.recommendation,
                        resolved=reading.timestamp < today,   # old alerts are closed
                    ))
            alerts = Alert.objects.bulk_create(alerts)
            # auto_now_add stamps "now"; give each past alert its reading's time instead
            for alert in alerts:
                alert.created_at = alert.reading.timestamp
            Alert.objects.bulk_update(alerts, ['created_at'], batch_size=500)
            total += len(readings)
            self.stdout.write(f'  {room.code}: {len(readings)} readings, {len(alerts)} alerts')

        self.stdout.write(self.style.SUCCESS(f'Created {total} demo readings.'))
