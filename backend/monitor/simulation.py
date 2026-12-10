"""Built-in simulation: run the full AI pipeline without any hardware.

The values mirror tools/simulate_esp32.py so a click on the dashboard produces
the same kind of reading as the Python simulator. Each click stores one reading
with source='simulator', so thresholds, automatic device control, alerts and
sound alerts can all be tested before or without the real sensor box.
"""
import random

from .services import save_reading

# temp, humidity, light (lux), noise (dB), CO2 (ppm), PM2.5, VOC index, people present
SCENARIOS = {
    'normal':   {'label': 'Comfortable room', 'values': (23.5, 50, 520, 48, 750, 8, 100, True)},
    'hot':      {'label': 'Hot, humid afternoon', 'values': (31.0, 70, 480, 55, 1100, 10, 120, True)},
    'cold':     {'label': 'Cold morning', 'values': (16.5, 55, 450, 45, 700, 7, 95, True)},
    'humid':    {'label': 'Rainy day', 'values': (26.0, 78, 500, 50, 900, 9, 110, True)},
    'dark':     {'label': 'Lights off', 'values': (23.0, 50, 120, 47, 800, 8, 100, True)},
    'noisy':    {'label': 'Group discussion', 'values': (24.0, 50, 520, 76, 900, 10, 110, True)},
    'stuffy':   {'label': 'Crowded, windows closed', 'values': (26.5, 62, 450, 58, 1800, 12, 180, True)},
    'dusty':    {'label': 'Dusty wind / construction', 'values': (25.0, 45, 600, 50, 850, 48, 110, True)},
    'chemical': {'label': 'Cleaning products / paint', 'values': (23.0, 50, 520, 46, 700, 8, 330, True)},
    'empty':    {'label': 'Nobody there, lights on', 'values': (23.0, 52, 650, 38, 480, 6, 90, False)},
    'bad':      {'label': 'Everything wrong', 'values': (32.0, 75, 150, 78, 1900, 55, 300, True)},
}

KEYS = ['temperature', 'humidity', 'light', 'noise', 'air_quality', 'pm25', 'voc_index']


def run_scenario(classroom, name, rng=None):
    """Store one simulated reading for `classroom`. Returns (reading, analysis, ai)."""
    if name not in SCENARIOS:
        raise KeyError(name)
    rng = rng or random
    base = SCENARIOS[name]['values']
    values = {}
    for key, centre in zip(KEYS, base[:7]):
        # Small jitter (±2 %) so repeated clicks look like a live sensor, not a copy.
        values[key] = round(centre * (1 + rng.uniform(-0.02, 0.02)), 2)
    return save_reading(classroom, values, source='simulator', occupied=base[7])
