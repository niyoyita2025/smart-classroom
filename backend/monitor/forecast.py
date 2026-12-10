"""AI part 4: forecasting — what will the classroom be like in 30 minutes?

A Gradient Boosting regressor is trained on the stored history to predict
CO₂ and temperature HORIZON_MIN minutes ahead. The dashboard uses it to
warn *before* a problem happens ("CO₂ will reach 1600 ppm in 30 min:
open the windows now").

Features (computed the same way in training and live use, so the model
works whatever the sending interval is — 5 seconds or 10 minutes):
    current value
    trend over the last 10 minutes (units per minute, least-squares slope)
    trend over the last 30 minutes
    time of day (sin / cos, so 23:00 and 00:00 are close)
    people present (1 / 0, 0.5 when unknown)

The model is compared with the "persistence" baseline (assume nothing
changes). A forecast is only useful if it beats that baseline.
"""
import json
import math
from bisect import bisect_left
from datetime import timedelta
from functools import lru_cache

from django.utils import timezone

from .ml import model_dir

TARGETS = ['air_quality', 'temperature']
HORIZON_MIN = 30
TOLERANCE_MIN = 6           # how far a "30 minutes later" reading may be from exactly 30 min
MODEL_FILE = 'forecast_model.joblib'
METRICS_FILE = 'forecast_metrics.json'
FEATURE_NAMES = ['current', 'trend_10min', 'trend_30min', 'hour_sin', 'hour_cos', 'occupied']
VALID = {'air_quality': (350, 5000), 'temperature': (-10, 50)}


# ---------------------------------------------------------------- features
def _slope_per_min(times, values):
    """Least-squares slope (units per minute). 0 when there is not enough data."""
    n = len(times)
    if n < 2 or times[-1] - times[0] < 60:
        return 0.0
    t0 = times[0]
    xs = [(t - t0) / 60 for t in times]
    mx, my = sum(xs) / n, sum(values) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var == 0:
        return 0.0
    return sum((x - mx) * (v - my) for x, v in zip(xs, values)) / var


def build_features(times, values, occupied, at_index, local_hour):
    """Features for the reading at `at_index` using only readings before it.

    times: epoch seconds (sorted), values: same length.
    """
    t = times[at_index]
    start10 = bisect_left(times, t - 10 * 60 - 1, 0, at_index + 1)
    start30 = bisect_left(times, t - 30 * 60 - 1, 0, at_index + 1)
    slope10 = _slope_per_min(times[start10:at_index + 1], values[start10:at_index + 1])
    slope30 = _slope_per_min(times[start30:at_index + 1], values[start30:at_index + 1])
    angle = 2 * math.pi * local_hour / 24
    occ = 0.5 if occupied is None else float(bool(occupied))
    return [values[at_index], slope10, slope30, math.sin(angle), math.cos(angle), occ]


def _series(readings):
    """readings (oldest first) -> times, local hours, occupied, {target: values}."""
    times, hours, occ = [], [], []
    vals = {t: [] for t in TARGETS}
    for r in readings:
        local = timezone.localtime(r.timestamp)
        times.append(r.timestamp.timestamp())
        hours.append(local.hour + local.minute / 60)
        occ.append(r.occupied)
        for target in TARGETS:
            vals[target].append(getattr(r, target))
    return times, hours, occ, vals


def make_training_set(readings):
    """Build (X, y) for every target from a list of readings of ONE classroom."""
    times, hours, occ, vals = _series(readings)
    data = {t: ([], [], []) for t in TARGETS}     # X, y, current value (baseline)
    horizon = HORIZON_MIN * 60
    tol = TOLERANCE_MIN * 60
    for i, t in enumerate(times):
        j = bisect_left(times, t + horizon - tol)
        if j >= len(times) or abs(times[j] - (t + horizon)) > tol:
            continue                                # no reading ~30 min later (night, gap)
        for target in TARGETS:
            X, y, base = data[target]
            X.append(build_features(times, vals[target], occ, i, hours[i]))
            y.append(vals[target][j])
            base.append(vals[target][i])
    return data


# ---------------------------------------------------------------- training
def train(classrooms_readings, seed=42):
    """classrooms_readings: list of reading lists (one per classroom, oldest first).

    The last 20 % of each classroom's history is kept for testing
    (time-based split: the model never sees the future during training).
    """
    import joblib
    from sklearn.ensemble import GradientBoostingRegressor
    from sklearn.metrics import mean_absolute_error

    train_set = {t: ([], []) for t in TARGETS}
    test_set = {t: ([], [], []) for t in TARGETS}
    for readings in classrooms_readings:
        data = make_training_set(readings)
        for target in TARGETS:
            X, y, base = data[target]
            cut = int(len(X) * 0.8)
            train_set[target][0].extend(X[:cut])
            train_set[target][1].extend(y[:cut])
            test_set[target][0].extend(X[cut:])
            test_set[target][1].extend(y[cut:])
            test_set[target][2].extend(base[cut:])

    models, metrics = {}, {'horizon_min': HORIZON_MIN, 'algorithm': 'Gradient Boosting Regressor',
                           'features': FEATURE_NAMES, 'targets': {}}
    for target in TARGETS:
        X_train, y_train = train_set[target]
        X_test, y_test, baseline = test_set[target]
        if len(X_train) < 50 or len(X_test) < 10:
            raise ValueError(f'Not enough history to train the {target} forecast '
                             f'({len(X_train)} samples). Run: python manage.py generate_demo_data --days 14')
        model = GradientBoostingRegressor(n_estimators=200, max_depth=3, learning_rate=0.05,
                                          subsample=0.9, random_state=seed)
        model.fit(X_train, y_train)
        pred = model.predict(X_test)
        mae = mean_absolute_error(y_test, pred)
        mae_base = mean_absolute_error(y_test, baseline)
        models[target] = model
        metrics['targets'][target] = {
            'train_samples': len(X_train),
            'test_samples': len(X_test),
            'mae': round(float(mae), 2),
            'baseline_mae': round(float(mae_base), 2),
            'improvement_pct': round(100 * (1 - mae / mae_base), 1) if mae_base else 0.0,
            'feature_importance': {n: round(float(w), 4)
                                   for n, w in zip(FEATURE_NAMES, model.feature_importances_)},
        }

    joblib.dump(models, model_dir() / MODEL_FILE)
    (model_dir() / METRICS_FILE).write_text(json.dumps(metrics, indent=2))
    load_models.cache_clear()
    return metrics


# ---------------------------------------------------------------- prediction
@lru_cache(maxsize=1)
def load_models():
    path = model_dir() / MODEL_FILE
    if not path.exists():
        return None
    try:
        import joblib
        return joblib.load(path)
    except Exception:
        return None


def load_metrics():
    path = model_dir() / METRICS_FILE
    return json.loads(path.read_text()) if path.exists() else None


def forecast_for(reading):
    """Forecast for one classroom at the time of `reading`.

    Returns {target: {'now', 'predicted', 'change', 'trend'}} or None.
    """
    models = load_models()
    if not models:
        return None
    from .models import SensorReading
    window = list(
        SensorReading.objects.filter(
            classroom_id=reading.classroom_id,
            timestamp__gte=reading.timestamp - timedelta(minutes=31),
            timestamp__lte=reading.timestamp,
        ).order_by('timestamp').only('timestamp', 'occupied', *TARGETS)
    )
    if not window or window[-1].pk != reading.pk:
        window.append(reading)
    times, hours, occ, vals = _series(window)
    out = {}
    for target in TARGETS:
        model = models.get(target)
        if model is None:
            continue
        x = build_features(times, vals[target], occ, len(times) - 1, hours[-1])
        low, high = VALID[target]
        predicted = min(high, max(low, float(model.predict([x])[0])))
        now = vals[target][-1]
        change = predicted - now
        step = 50 if target == 'air_quality' else 0.5        # below this = "steady"
        out[target] = {
            'now': round(now, 1),
            'predicted': round(predicted, 1),
            'change': round(change, 1),
            'trend': 'rising' if change > step else 'falling' if change < -step else 'steady',
            'slope_per_min': round(x[1], 2),
        }
    return {'horizon_min': HORIZON_MIN, 'targets': out} if out else None
