"""AI part 1: the intelligent rules engine.

Each reading is compared with the comfort limits (ThresholdSetting). The
engine gives every parameter a status (good / warning / critical), writes a
message and a recommendation, and computes a comfort score from 0 to 100.

The limits below are classroom-comfort guidelines for a student project,
not official safety limits. Change them in the admin panel for each campus.
"""
from dataclasses import dataclass, field

# The 5 core measurements every device must send.
REQUIRED_PARAMETERS = ['temperature', 'humidity', 'light', 'noise', 'air_quality']
# Extra measurements from the professional sensor kit (optional).
OPTIONAL_PARAMETERS = ['pm25', 'voc_index']
PARAMETER_ORDER = REQUIRED_PARAMETERS + OPTIONAL_PARAMETERS

# Default limits used when the database has no ThresholdSetting rows yet.
# PM2.5 follows the WHO 2021 guideline (15 µg/m³, 24-hour). CO2 limits follow
# common ventilation guidance (≈1000 ppm good, >1500 ppm poorly ventilated).
DEFAULT_THRESHOLDS = {
    'temperature': {'unit': '°C', 'ideal_min': 20, 'ideal_max': 26, 'acceptable_min': 18, 'acceptable_max': 29},
    'humidity': {'unit': '%', 'ideal_min': 40, 'ideal_max': 60, 'acceptable_min': 30, 'acceptable_max': 70},
    'light': {'unit': 'lux', 'ideal_min': 300, 'ideal_max': 1000, 'acceptable_min': 200, 'acceptable_max': 2000},
    'noise': {'unit': 'dB', 'ideal_min': 0, 'ideal_max': 55, 'acceptable_min': 0, 'acceptable_max': 70},
    'air_quality': {'unit': 'ppm', 'ideal_min': 0, 'ideal_max': 1000, 'acceptable_min': 0, 'acceptable_max': 1500},
    'pm25': {'unit': 'µg/m³', 'ideal_min': 0, 'ideal_max': 15, 'acceptable_min': 0, 'acceptable_max': 35},
    'voc_index': {'unit': 'index', 'ideal_min': 0, 'ideal_max': 150, 'acceptable_min': 0, 'acceptable_max': 250},
}

LABELS = {
    'temperature': 'Temperature',
    'humidity': 'Humidity',
    'light': 'Light',
    'noise': 'Noise',
    'air_quality': 'CO₂',
    'pm25': 'Dust PM2.5',
    'voc_index': 'VOC',
}

WHOLE_NUMBER_UNITS = {'lux', 'ppm', 'µg/m³', 'index'}

RECOMMENDATIONS = {
    ('temperature', 'high'): 'Open windows and doors, switch on fans or air conditioning, and close curtains against direct sun.',
    ('temperature', 'low'): 'Close windows and doors to keep warmth in; allow students to wear jackets.',
    ('humidity', 'high'): 'Improve ventilation: open windows on opposite sides or switch on fans to move humid air out.',
    ('humidity', 'low'): 'Air is dry: reduce fan or air-conditioning use and remind students to drink water.',
    ('light', 'low'): 'Switch on the lights or open curtains and blinds so students can read the board comfortably.',
    ('light', 'high'): 'Close blinds partly to reduce glare on the board and projector screen.',
    ('noise', 'high'): 'Ask students to lower their voices, close doors facing corridors, or use a microphone.',
    ('noise', 'low'): 'Noise level is very low; no action needed.',
    ('air_quality', 'high'): 'Air is stuffy: open windows and doors for fresh air, or take a short break outside.',
    ('air_quality', 'low'): 'Air quality is fine; no action needed.',
    ('pm25', 'high'): 'Dusty air: close windows facing roads or construction, clean the floor with a damp mop, and use an air purifier if available.',
    ('pm25', 'low'): 'Dust level is fine; no action needed.',
    ('voc_index', 'high'): 'Chemical odours detected (cleaning products, paint, markers): ventilate the room and keep chemicals closed.',
    ('voc_index', 'low'): 'VOC level is fine; no action needed.',
}


@dataclass
class ParameterResult:
    parameter: str
    value: float
    unit: str
    status: str            # good | warning | critical
    direction: str = ''    # low | high | ''
    message: str = ''
    recommendation: str = ''


@dataclass
class Analysis:
    results: dict = field(default_factory=dict)
    score: int = 100
    status: str = 'Good'   # Good | Moderate | Poor
    insights: list = field(default_factory=list)   # smart tips that are not problems

    @property
    def problems(self):
        return [r for r in self.results.values() if r.status != 'good']

    @property
    def recommendations(self):
        return [r.recommendation for r in self.problems] + self.insights


def get_thresholds(classroom=None):
    """Limits for one room: room overrides, then global settings, then the defaults."""
    from .models import RoomThreshold, ThresholdSetting

    limits = {k: dict(v) for k, v in DEFAULT_THRESHOLDS.items()}
    rows = list(ThresholdSetting.objects.all())
    if classroom is not None:
        rows += list(RoomThreshold.objects.filter(classroom=classroom))
    for row in rows:   # later rows (room overrides) replace earlier ones
        limits[row.parameter] = {
            'unit': row.unit,
            'ideal_min': row.ideal_min,
            'ideal_max': row.ideal_max,
            'acceptable_min': row.acceptable_min,
            'acceptable_max': row.acceptable_max,
        }
    return limits


# Professional sensor that measures each parameter (shown on the dashboard and in incidents)
SENSOR_NAMES = {
    'temperature': 'SCD41',
    'humidity': 'SCD41',
    'light': 'BH1750',
    'noise': 'INMP441',
    'air_quality': 'SCD41',
    'pm25': 'PMS5003',
    'voc_index': 'SGP40',
}


def evaluate_parameter(parameter, value, limit):
    unit = limit['unit']
    if value < limit['ideal_min']:
        direction = 'low'
    elif value > limit['ideal_max']:
        direction = 'high'
    else:
        return ParameterResult(parameter, value, unit, 'good')

    outside_acceptable = value < limit['acceptable_min'] or value > limit['acceptable_max']
    status = 'critical' if outside_acceptable else 'warning'
    word = {'low': 'too low', 'high': 'too high'}[direction]
    if status == 'warning':
        word = {'low': 'slightly low', 'high': 'slightly high'}[direction]
    shown = f'{value:.0f}' if unit in WHOLE_NUMBER_UNITS else f'{value:.1f}'
    message = f'{LABELS[parameter]} is {word} ({shown} {unit})'
    return ParameterResult(
        parameter, value, unit, status, direction, message,
        RECOMMENDATIONS[(parameter, direction)],
    )


def analyze(values, limits=None, occupied=None):
    """Analyze one reading.

    `values` has the 5 core parameters and, optionally, pm25 and voc_index
    (missing or None values are skipped). `occupied` comes from the presence
    sensor: True, False or None (unknown).
    """
    limits = limits or get_thresholds()
    analysis = Analysis()
    score = 100
    for parameter in PARAMETER_ORDER:
        if values.get(parameter) is None:
            continue
        result = evaluate_parameter(parameter, float(values[parameter]), limits[parameter])
        analysis.results[parameter] = result
        if result.status == 'warning':
            score -= 10
        elif result.status == 'critical':
            score -= 25

    analysis.score = max(0, score)
    statuses = {r.status for r in analysis.results.values()}
    if 'critical' in statuses:
        analysis.status = 'Poor'
    elif 'warning' in statuses:
        analysis.status = 'Moderate'
    else:
        analysis.status = 'Good'

    # Context-aware tips using the presence sensor
    if occupied is False:
        if float(values['light']) > 300:
            analysis.insights.append('The room is empty but bright: switch off the lights to save energy.')
        if float(values['noise']) > 60:
            analysis.insights.append('Loud noise while the room is empty: the noise comes from outside (corridor, road or generator).')
    elif occupied is True and float(values['air_quality']) > 800 and float(values['temperature']) > 26:
        analysis.insights.append('Warm and crowded: plan a 5-minute ventilation break before the air gets stuffy.')
    return analysis
