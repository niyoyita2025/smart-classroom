"""AI part 5: anomaly detection and sensor-health monitoring.

1. Isolation Forest (unsupervised ML)
   Learns what "normal" looks like for the stored classroom data — no labels
   needed. A reading that is easy to isolate from the rest (an unusual
   combination of values) gets a high anomaly score. Example: very loud noise
   while the presence sensor says the room is empty, or a CO₂ level that was
   never seen at that light / noise level.

2. Sensor-health rules (IoT reliability)
   Detect faulty hardware rather than a bad environment:
     * stuck sensor  — exactly the same value for many readings in a row
     * impossible jump — a change faster than physics allows
       (a room cannot warm 4 °C in one minute)
"""
import json
from datetime import timedelta
from functools import lru_cache

from .ml import FEATURES, features, model_dir

MODEL_FILE = 'anomaly_model.joblib'
METRICS_FILE = 'anomaly_metrics.json'
CONTAMINATION = 0.03          # expect ~3 % of training readings to be unusual

# Largest believable change per minute for each sensor
MAX_RATE_PER_MIN = {'temperature': 3.0, 'humidity': 15.0, 'air_quality': 600.0}
STUCK_READINGS = 8            # identical values in a row before we call a sensor "stuck"
STUCK_PARAMS = ['temperature', 'humidity', 'noise', 'air_quality']
NAMES = {'temperature': 'Temperature', 'humidity': 'Humidity', 'noise': 'Noise', 'air_quality': 'CO₂'}


def anomaly_features(values, occupied):
    occ = 0.5 if occupied is None else float(bool(occupied))
    return features(values) + [occ]


# ---------------------------------------------------------------- training
def train(rows, seed=42):
    """rows: list of (values_dict, occupied). Returns metrics."""
    import joblib
    from sklearn.ensemble import IsolationForest

    X = [anomaly_features(v, o) for v, o in rows]
    if len(X) < 100:
        raise ValueError(f'Need at least 100 readings to learn "normal" (have {len(X)}).')
    model = IsolationForest(n_estimators=200, contamination=CONTAMINATION, random_state=seed)
    model.fit(X)
    flagged = int((model.predict(X) == -1).sum())
    metrics = {
        'algorithm': 'Isolation Forest (200 trees)',
        'training_rows': len(X),
        'contamination': CONTAMINATION,
        'flagged_in_training': flagged,
        'features': FEATURES + ['occupied'],
    }
    joblib.dump(model, model_dir() / MODEL_FILE)
    (model_dir() / METRICS_FILE).write_text(json.dumps(metrics, indent=2))
    load_model.cache_clear()
    return metrics


@lru_cache(maxsize=1)
def load_model():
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


def score_many(rows):
    """rows: list of (values, occupied) -> list of (score, is_anomaly).

    score > 0 means unusual; the more positive, the stranger.
    """
    model = load_model()
    if model is None or not rows:
        return [(None, False)] * len(rows)
    X = [anomaly_features(v, o) for v, o in rows]
    scores = -model.decision_function(X)
    return [(round(float(s), 4), bool(s > 0)) for s in scores]


def score(values, occupied):
    return score_many([(values, occupied)])[0]


# ---------------------------------------------------------------- sensor health
def sensor_health(reading):
    """Check the device's recent readings for hardware problems. Returns a list of messages."""
    from .models import SensorReading

    recent = list(
        SensorReading.objects.filter(classroom_id=reading.classroom_id, timestamp__lte=reading.timestamp,
                                     timestamp__gte=reading.timestamp - timedelta(minutes=30))
        .exclude(source='demo').order_by('-timestamp')
        .only('id', 'timestamp', *STUCK_PARAMS)[:STUCK_READINGS + 1]
    )
    if not recent or recent[0].pk != reading.pk:
        recent.insert(0, reading)
    problems = []

    if len(recent) >= STUCK_READINGS:
        window = recent[:STUCK_READINGS]
        for p in STUCK_PARAMS:
            if len({getattr(r, p) for r in window}) == 1:
                problems.append(f'{NAMES[p]} sensor is stuck: the same value ({getattr(reading, p):g}) '
                                f'for {STUCK_READINGS} readings in a row. Check its cable and power.')

    if len(recent) >= 2:
        prev = recent[1]
        seconds = (reading.timestamp - prev.timestamp).total_seconds()
        minutes = max(seconds / 60, 1.0)     # fast senders: judge per reading, not per second
        for p, max_rate in MAX_RATE_PER_MIN.items():
            change = abs(getattr(reading, p) - getattr(prev, p))
            if change / minutes > max_rate:
                problems.append(f'{NAMES[p]} jumped by {change:.1f} in {seconds:.0f} s — faster than '
                                f'a real room can change. Possible sensor glitch or loose wire.')
    return problems
