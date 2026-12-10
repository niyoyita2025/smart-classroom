"""AI part 2: the machine-learning model.

A Random Forest classifier learns to predict how comfortable a classroom
feels (Good / Moderate / Poor) from the 5 sensor values.

Where do the training labels come from?
  * In a real deployment: from short student comfort surveys
    ("How comfortable is the classroom right now?") saved with the readings.
    Put them in a CSV file and run:  python manage.py train_model --csv survey.csv
  * For the demo: `make_synthetic_dataset()` simulates those survey answers.
    Simulated students feel discomfort when values move away from comfort,
    feel heat worse when it is also humid, and answer with some randomness,
    so the model learns patterns the simple rules do not capture.
"""
import json
import random
from functools import lru_cache
from pathlib import Path

from django.conf import settings

FEATURES = ['temperature', 'humidity', 'light', 'noise', 'air_quality', 'pm25', 'voc_index']
# Value used when a basic device has no PM2.5 / VOC sensor (a normal, clean room)
NEUTRAL = {'pm25': 8.0, 'voc_index': 100.0}
CLASSES = ['Good', 'Moderate', 'Poor']
MODEL_FILE = 'comfort_model.joblib'
METRICS_FILE = 'metrics.json'


def model_dir() -> Path:
    path = Path(settings.ML_MODEL_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------- data
def features(values):
    """Turn a reading dict into the model's input row (fills missing extras)."""
    row = []
    for f in FEATURES:
        v = values.get(f)
        row.append(float(NEUTRAL[f] if v in (None, '') else v))
    return row


def simulated_survey_label(r, rng=random):
    """How a (simulated) student would rate the room."""
    t, h, light = r['temperature'], r['humidity'], r['light']
    noise, air, pm, voc = r['noise'], r['air_quality'], r['pm25'], r['voc_index']
    discomfort = (
        max(0, abs(t - 23) - 2) / 3
        + max(0, abs(h - 50) - 10) / 10
        + max(0, 300 - light) / 150
        + max(0, light - 1500) / 1500
        + max(0, noise - 55) / 10
        + max(0, air - 1000) / 400
        + max(0, pm - 15) / 15                      # dust irritates eyes and throat
        + max(0, voc - 150) / 80                    # chemical smells
        + max(0, t - 26) * max(0, h - 60) / 40      # hot AND humid feels worse
        + rng.gauss(0, 0.15)                       # people answer differently
    )
    if discomfort < 0.5:
        return 'Good'
    if discomfort < 1.5:
        return 'Moderate'
    return 'Poor'


def random_reading(rng=random):
    """A random but realistic classroom reading."""
    if rng.random() < 0.5:   # near-normal classroom
        return {
            'temperature': rng.gauss(24, 3),
            'humidity': rng.gauss(52, 10),
            'light': max(20, rng.gauss(500, 250)),
            'noise': rng.gauss(52, 8),
            'air_quality': max(400, rng.gauss(900, 300)),
            'pm25': max(1, rng.gauss(10, 6)),
            'voc_index': max(1, rng.gauss(110, 35)),
        }
    return {                 # anything can happen
        'temperature': rng.uniform(15, 36),
        'humidity': rng.uniform(20, 90),
        'light': rng.uniform(20, 2500),
        'noise': rng.uniform(30, 95),
        'air_quality': rng.uniform(400, 2500),
        'pm25': rng.uniform(1, 80),
        'voc_index': rng.uniform(20, 400),
    }


def make_synthetic_dataset(n=4000, seed=42):
    rng = random.Random(seed)
    rows = []
    for _ in range(n):
        r = random_reading(rng)
        r['label'] = simulated_survey_label(r, rng=rng)
        rows.append(r)
    return rows


# ---------------------------------------------------------------- training
def candidate_models(seed=42):
    """The algorithms compared during training (name -> unfitted model)."""
    from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.neighbors import KNeighborsClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.tree import DecisionTreeClassifier

    return {
        'Logistic Regression': make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)),
        'k-Nearest Neighbours (k=15)': make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=15)),
        'Decision Tree (depth 8)': DecisionTreeClassifier(max_depth=8, random_state=seed),
        'Random Forest (150 trees)': RandomForestClassifier(n_estimators=150, max_depth=10, random_state=seed,
                                                            n_jobs=-1),
        'Gradient Boosting (150 stages)': GradientBoostingClassifier(n_estimators=150, max_depth=3,
                                                                     random_state=seed),
    }


def train(rows, test_size=0.25, seed=42, compare=True):
    """Compare algorithms with 5-fold cross-validation, keep the best one,
    evaluate it on a held-out test set and save it. Returns the metrics dict."""
    import joblib
    from sklearn.base import clone
    from sklearn.inspection import permutation_importance
    from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
    from sklearn.model_selection import StratifiedKFold, cross_validate, train_test_split

    X = [features(r) for r in rows]
    y = [r['label'] for r in rows]
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=test_size, random_state=seed, stratify=y)

    candidates = candidate_models(seed)
    if not compare:
        candidates = {k: v for k, v in candidates.items() if k.startswith('Random Forest')}
    folds = StratifiedKFold(n_splits=5, shuffle=True, random_state=seed)
    comparison = []
    for name, estimator in candidates.items():
        cv = cross_validate(estimator, X_train, y_train, cv=folds, scoring=['accuracy', 'f1_macro'])
        comparison.append({
            'name': name,
            'cv_accuracy': round(float(cv['test_accuracy'].mean()), 4),
            'cv_accuracy_std': round(float(cv['test_accuracy'].std()), 4),
            'cv_f1': round(float(cv['test_f1_macro'].mean()), 4),
            'fit_seconds': round(float(cv['fit_time'].mean()), 3),
        })
    comparison.sort(key=lambda c: -c['cv_f1'])
    best_name = comparison[0]['name']
    comparison[0]['selected'] = True

    model = clone(candidates[best_name]).fit(X_train, y_train)
    predictions = model.predict(X_test)

    # Model-agnostic importance: how much test accuracy drops when a sensor is shuffled
    perm = permutation_importance(model, X_test, y_test, n_repeats=5, random_state=seed, n_jobs=-1)

    metrics = {
        'algorithm': best_name,
        'selection': 'Best macro-F1 in 5-fold cross-validation',
        'comparison': comparison,
        'training_rows': len(X_train),
        'test_rows': len(X_test),
        'accuracy': round(accuracy_score(y_test, predictions), 4),
        'f1_macro': round(f1_score(y_test, predictions, average='macro'), 4),
        'report': classification_report(y_test, predictions, output_dict=True, zero_division=0),
        'confusion_matrix': {
            'labels': CLASSES,
            'matrix': confusion_matrix(y_test, predictions, labels=CLASSES).tolist(),
        },
        'feature_importance': {
            f: round(max(0.0, float(w)), 4) for f, w in zip(FEATURES, perm.importances_mean)
        },
    }

    joblib.dump(model, model_dir() / MODEL_FILE)
    (model_dir() / METRICS_FILE).write_text(json.dumps(metrics, indent=2))
    load_model.cache_clear()
    return metrics


# ---------------------------------------------------------------- prediction
@lru_cache(maxsize=1)
def load_model():
    path = model_dir() / MODEL_FILE
    if not path.exists():
        return None
    try:
        import joblib
        model = joblib.load(path)
    except Exception:  # scikit-learn missing or file damaged
        return None
    if getattr(model, 'n_features_in_', len(FEATURES)) != len(FEATURES):
        return None    # old model trained with other sensors: run train_model again
    return model


def predict_many(value_dicts):
    """Return a list of (status, confidence) or (None, None) if no model."""
    model = load_model()
    if model is None or not value_dicts:
        return [(None, None)] * len(value_dicts)
    X = [features(v) for v in value_dicts]
    probabilities = model.predict_proba(X)
    out = []
    for probs in probabilities:
        best = probs.argmax()
        out.append((str(model.classes_[best]), round(float(probs[best]), 3)))
    return out


def predict(values):
    return predict_many([values])[0]


# ---------------------------------------------------------------- explainable AI
# A typical comfortable classroom, used for "what if this sensor were normal?"
REFERENCE = {'temperature': 23.0, 'humidity': 50.0, 'light': 500.0, 'noise': 45.0,
             'air_quality': 700.0, 'pm25': 8.0, 'voc_index': 100.0}
FEATURE_LABELS = {'temperature': 'Temperature', 'humidity': 'Humidity', 'light': 'Light',
                  'noise': 'Noise', 'air_quality': 'CO₂', 'pm25': 'Dust PM2.5', 'voc_index': 'VOC'}


def _comfort_index(model, probs):
    """0-100: P(Good) counts fully, P(Moderate) counts half."""
    weight = {'Good': 1.0, 'Moderate': 0.5, 'Poor': 0.0}
    return 100 * sum(weight[str(c)] * p for c, p in zip(model.classes_, probs))


def explain(values, top=4):
    """Counterfactual explanation of one prediction.

    For each sensor we ask the model: "if only this value were normal, how
    much more comfortable would the room be predicted to be?" The sensors
    with the biggest gain are the reasons behind the prediction.
    Returns {'comfort_index': 0-100, 'factors': [{feature, label, impact}]}.
    """
    model = load_model()
    if model is None:
        return None
    base = features(values)
    rows = [base]
    for i, f in enumerate(FEATURES):
        row = list(base)
        row[i] = REFERENCE[f]
        rows.append(row)
    probs = model.predict_proba(rows)
    base_index = _comfort_index(model, probs[0])
    factors = []
    for i, f in enumerate(FEATURES):
        gain = _comfort_index(model, probs[i + 1]) - base_index
        if gain >= 2:   # ignore tiny effects
            factors.append({'feature': f, 'label': FEATURE_LABELS[f], 'impact': round(gain, 1)})
    factors.sort(key=lambda x: -x['impact'])
    return {'comfort_index': round(base_index, 1), 'factors': factors[:top]}


def load_metrics():
    path = model_dir() / METRICS_FILE
    if not path.exists():
        return None
    return json.loads(path.read_text())
