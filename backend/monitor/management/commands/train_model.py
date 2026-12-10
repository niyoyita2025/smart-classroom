"""Train all the machine-learning models.

    python manage.py train_model                    # all 3 models
    python manage.py train_model --only comfort     # one model: comfort | forecast | anomaly
    python manage.py train_model --csv data.csv     # comfort model from your real survey data

1. Comfort classifier (supervised)  — compares 5 algorithms, keeps the best.
   Labels: simulated student surveys, or your CSV with columns
   temperature, humidity, light, noise, air_quality, label  (pm25, voc_index optional),
   where label is Good, Moderate or Poor.
2. Forecaster (supervised, time series) — CO₂ and temperature 30 minutes ahead,
   learned from the stored history. Needs about a week of data.
3. Anomaly detector (unsupervised) — Isolation Forest on the stored readings.

After training, stored readings are re-scored with the new models.
"""
import csv

from django.core.management.base import BaseCommand, CommandError

from monitor import anomaly, forecast, ml
from monitor.models import Classroom, SensorReading


class Command(BaseCommand):
    help = 'Train and evaluate the comfort, forecasting and anomaly-detection models.'

    def add_arguments(self, parser):
        parser.add_argument('--only', choices=['comfort', 'forecast', 'anomaly'])
        parser.add_argument('--csv', help='CSV file with labelled readings (comfort model)')
        parser.add_argument('--rows', type=int, default=3000, help='Synthetic rows when no CSV is given')
        parser.add_argument('--no-compare', action='store_true', help='Train only the Random Forest (faster)')
        parser.add_argument('--no-rescore', action='store_true', help='Do not update stored readings')

    def handle(self, *args, **opts):
        only = opts['only']
        if only in (None, 'comfort'):
            self.train_comfort(opts)
        if only in (None, 'forecast'):
            self.train_forecast()
        if only in (None, 'anomaly'):
            self.train_anomaly()
        if not opts['no_rescore']:
            self.rescore()

    # ------------------------------------------------------------ comfort
    def train_comfort(self, opts):
        self.stdout.write(self.style.MIGRATE_HEADING('\n[1/3] Comfort classifier'))
        if opts['csv']:
            try:
                with open(opts['csv'], newline='', encoding='utf-8') as fh:
                    rows = list(csv.DictReader(fh))
            except OSError as exc:
                raise CommandError(exc)
            required = ['temperature', 'humidity', 'light', 'noise', 'air_quality', 'label']
            missing = set(required) - set(rows[0].keys() if rows else [])
            if missing:
                raise CommandError(f'CSV is missing columns: {", ".join(sorted(missing))}')
            self.stdout.write(f'Loaded {len(rows)} labelled rows from {opts["csv"]}')
        else:
            rows = ml.make_synthetic_dataset(opts['rows'])
            self.stdout.write(f'Generated {len(rows)} rows of simulated student-survey data')

        self.stdout.write('Comparing algorithms with 5-fold cross-validation...')
        metrics = ml.train(rows, compare=not opts['no_compare'])
        self.stdout.write(f'  {"Algorithm":<32}{"CV accuracy":>14}{"CV F1":>9}')
        for c in metrics['comparison']:
            mark = '  <- selected' if c.get('selected') else ''
            self.stdout.write(f'  {c["name"]:<32}{c["cv_accuracy"]:>9.1%} ±{c["cv_accuracy_std"]:.1%}'
                              f'{c["cv_f1"]:>9.3f}{mark}')
        self.stdout.write(self.style.SUCCESS(
            f'{metrics["algorithm"]}: test accuracy {metrics["accuracy"]:.1%}, macro-F1 {metrics["f1_macro"]:.3f}'))
        self.stdout.write('Permutation importance (accuracy lost when the sensor is shuffled):')
        for feature, weight in sorted(metrics['feature_importance'].items(), key=lambda x: -x[1]):
            self.stdout.write(f'  {feature:<12} {weight:.3f}')

    # ------------------------------------------------------------ forecast
    def train_forecast(self):
        self.stdout.write(self.style.MIGRATE_HEADING('\n[2/3] 30-minute forecaster'))
        histories = [
            list(SensorReading.objects.filter(classroom=room).order_by('timestamp')
                 .only('timestamp', 'occupied', *forecast.TARGETS))
            for room in Classroom.objects.all()
        ]
        try:
            metrics = forecast.train([h for h in histories if h])
        except ValueError as exc:
            self.stdout.write(self.style.WARNING(f'Skipped: {exc}'))
            return
        for target, m in metrics['targets'].items():
            self.stdout.write(self.style.SUCCESS(
                f'  {target:<12} MAE {m["mae"]:>7}  vs "no change" baseline {m["baseline_mae"]:>7}  '
                f'-> {m["improvement_pct"]}% better  ({m["train_samples"]} train / {m["test_samples"]} test)'))

    # ------------------------------------------------------------ anomaly
    def train_anomaly(self):
        self.stdout.write(self.style.MIGRATE_HEADING('\n[3/3] Anomaly detector'))
        rows = [(r.values(), r.occupied) for r in SensorReading.objects.only(*ml.FEATURES, 'occupied')]
        if len(rows) < 100:
            rows += [(ml.random_reading(), None) for _ in range(600)]
            self.stdout.write('  Few stored readings: adding simulated normal readings.')
        try:
            metrics = anomaly.train(rows)
        except ValueError as exc:
            self.stdout.write(self.style.WARNING(f'Skipped: {exc}'))
            return
        self.stdout.write(self.style.SUCCESS(
            f'  Isolation Forest trained on {metrics["training_rows"]} readings; '
            f'{metrics["flagged_in_training"]} look unusual.'))

    # ------------------------------------------------------------ rescore
    def rescore(self):
        readings = list(SensorReading.objects.all())
        if not readings:
            return
        predictions = ml.predict_many([r.values() for r in readings])
        scores = anomaly.score_many([(r.values(), r.occupied) for r in readings])
        for reading, (status, conf), (a_score, a_flag) in zip(readings, predictions, scores):
            reading.ml_status, reading.ml_confidence = status or '', conf
            reading.anomaly_score, reading.is_anomaly = a_score, a_flag
        SensorReading.objects.bulk_update(
            readings, ['ml_status', 'ml_confidence', 'anomaly_score', 'is_anomaly'], batch_size=500)
        self.stdout.write(f'\nRe-scored {len(readings)} stored readings with the new models.')
        self.stdout.write(f'Models saved in {ml.model_dir()}')
