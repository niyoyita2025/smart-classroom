"""Export data to CSV for Jupyter Notebook.

    python manage.py export_dataset readings.csv          # stored readings
    python manage.py export_dataset survey.csv --synthetic  # simulated labelled data
"""
import csv

from django.core.management.base import BaseCommand
from django.utils import timezone

from monitor import ml
from monitor.models import SensorReading


class Command(BaseCommand):
    help = 'Export readings (or a synthetic labelled dataset) to CSV.'

    def add_arguments(self, parser):
        parser.add_argument('path')
        parser.add_argument('--synthetic', action='store_true')
        parser.add_argument('--rows', type=int, default=3000)

    def handle(self, *args, **opts):
        with open(opts['path'], 'w', newline='', encoding='utf-8') as fh:
            if opts['synthetic']:
                writer = csv.DictWriter(fh, fieldnames=ml.FEATURES + ['label'])
                writer.writeheader()
                rows = ml.make_synthetic_dataset(opts['rows'])
                for r in rows:
                    writer.writerow({k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()})
                count = len(rows)
            else:
                fields = ['timestamp', 'classroom'] + ml.FEATURES + ['pm10', 'occupied',
                    'comfort_score', 'rule_status', 'ml_status', 'ml_confidence', 'source']
                writer = csv.writer(fh)
                writer.writerow(fields)
                count = 0
                for r in SensorReading.objects.select_related('classroom').order_by('timestamp').iterator():
                    writer.writerow(
                        [timezone.localtime(r.timestamp).isoformat(), r.classroom.code]
                        + [getattr(r, f) for f in ml.FEATURES] + [r.pm10, r.occupied]
                        + [r.comfort_score, r.rule_status, r.ml_status, r.ml_confidence, r.source]
                    )
                    count += 1
        self.stdout.write(self.style.SUCCESS(f'Wrote {count} rows to {opts["path"]}'))
