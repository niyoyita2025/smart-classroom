"""Virtual ESP32 node(s): send classroom readings to the Django API.

Behaves like the real firmware in wokwi/sketch.ino:
  * values change smoothly (a room does not jump from 23 °C to 31 °C instantly)
  * sends a device heartbeat: device id, firmware, Wi-Fi RSSI, uptime, free RAM
  * obeys the server's commands: fan / lights / alarm (printed as relay states)
  * the fan really cools the room and lowers CO₂; lights really add lux
  * optional Wi-Fi outage: readings are buffered and re-sent with their timestamps
  * can inject sensor faults so you can watch the AI detect them

No extra libraries needed (uses Python's built-in urllib).

Examples (PowerShell, from the smart-classroom folder):
    python tools/simulate_esp32.py                                  # normal classroom, every 5 s
    python tools/simulate_esp32.py --scenario lesson                # CO2 builds up: watch the fan react
    python tools/simulate_esp32.py --scenario lesson --history 90   # + 90 min of real-speed past: watch the forecast
    python tools/simulate_esp32.py --scenario cycle --interval 3    # tour of all conditions
    python tools/simulate_esp32.py --rooms NYA-A101,NYA-LAB2        # two devices at once
    python tools/simulate_esp32.py --scenario stuck                 # frozen sensor -> sensor-health alert
    python tools/simulate_esp32.py --scenario spike                 # glitch -> impossible-jump alert
    python tools/simulate_esp32.py --outage 5                       # Wi-Fi drops for readings 5-9, then replays
    python tools/simulate_esp32.py --basic                          # only the 5 basic sensors

Scenarios: normal, lesson, hot, cold, humid, dark, noisy, stuffy, dusty, chemical,
empty, bad, stuck, spike, random, cycle
"""
import argparse
import json
import random
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

FIRMWARE = '2.1.0-sim'
SCENARIOS = {
    #             temp  hum  light noise  CO2  PM2.5  VOC  people
    'normal':   (23.5, 50, 520, 48,  750,   8,  100, True),
    'hot':      (31.0, 70, 480, 55, 1100,  10,  120, True),
    'cold':     (16.5, 55, 450, 45,  700,   7,   95, True),
    'humid':    (26.0, 78, 500, 50,  900,   9,  110, True),
    'dark':     (23.0, 50, 120, 47,  800,   8,  100, True),
    'noisy':    (24.0, 50, 520, 76,  900,  10,  110, True),
    'stuffy':   (26.5, 62, 450, 58, 1800,  12,  180, True),
    'dusty':    (25.0, 45, 600, 50,  850,  48,  110, True),   # dusty wind / construction
    'chemical': (23.0, 50, 520, 46,  700,   8,  330, True),   # cleaning products, paint
    'empty':    (23.0, 52, 650, 38,  480,   6,   90, False),  # nobody there, lights left on
    'bad':      (32.0, 75, 150, 78, 1900,  55,  300, True),
}
KEYS = ['temperature', 'humidity', 'light', 'noise', 'air_quality', 'pm25', 'voc_index']
CYCLE = ['normal', 'lesson', 'hot', 'noisy', 'dark', 'stuffy', 'dusty', 'chemical', 'empty', 'bad', 'normal']
SMOOTHING = 0.25            # how fast the room moves toward the scenario each reading


class VirtualNode:
    """One simulated ESP32 in one classroom."""

    def __init__(self, room, rng, basic=False):
        self.room = room
        self.rng = rng
        self.basic = basic
        self.device_id = f'sim-{room.lower()}'
        self.started = time.time()
        self.state = dict(zip(KEYS, SCENARIOS['normal'][:7]))
        self.occupied = True
        self.actions = {'fan': False, 'lights': False, 'alarm': False}
        self.lesson_co2 = 600.0
        self.co2_step = 35        # ppm added per reading in the "lesson" scenario (fast demo)
        self.fan_drop = 60        # ppm removed per reading while the fan runs
        self.frozen = None
        self.buffer = []

    def step(self, scenario, n):
        """Advance the simulated room by one reading and return the payload."""
        if scenario == 'random':
            scenario = self.rng.choice(list(SCENARIOS))
        if scenario == 'lesson':
            # A full class breathing: CO2 climbs every reading unless the fan runs
            self.lesson_co2 += -self.fan_drop if self.actions['fan'] else self.co2_step
            self.lesson_co2 = max(600, self.lesson_co2)
            target = dict(zip(KEYS, (25.5, 55, 480, 55, self.lesson_co2, 10, 130)))
            people = True
        else:
            base = 'normal' if scenario in ('stuck', 'spike') else scenario
            target = dict(zip(KEYS, SCENARIOS[base][:7]))
            people = SCENARIOS[base][7]

        # Closed loop: the server's commands change the physical room
        if self.actions['fan']:
            target['temperature'] -= 2.5
            target['air_quality'] = max(450, target['air_quality'] - 500)
            target['humidity'] -= 6
        if self.actions['lights']:
            target['light'] += 350

        for k in KEYS:
            self.state[k] += (target[k] - self.state[k]) * SMOOTHING
        self.occupied = people
        r = self.rng
        values = {
            'temperature': round(self.state['temperature'] + r.gauss(0, 0.15), 1),
            'humidity': round(min(99, max(5, self.state['humidity'] + r.gauss(0, 0.8))), 1),
            'light': round(max(5, self.state['light'] + r.gauss(0, 12))),
            'noise': round(max(25, self.state['noise'] + r.gauss(0, 1.5)), 1),
            'air_quality': round(max(400, self.state['air_quality'] + r.gauss(0, 15))),
        }
        if not self.basic:
            pm = max(0.5, self.state['pm25'] + r.gauss(0, 1))
            values.update({
                'pm25': round(pm, 1),
                'pm10': round(pm * 1.6 + abs(r.gauss(0, 2)), 1),
                'voc_index': round(max(1, min(500, self.state['voc_index'] + r.gauss(0, 4)))),
                'occupied': people,
            })

        # Fault injection
        if scenario == 'stuck':
            self.frozen = self.frozen or {k: values[k] for k in ('temperature', 'humidity')}
            values.update(self.frozen)
        else:
            self.frozen = None
        if scenario == 'spike' and n % 4 == 2:
            values['temperature'] = 48.0           # one impossible reading

        return scenario, {
            'classroom': self.room, 'source': 'simulator', **values,
            'device': {
                'id': self.device_id, 'fw': FIRMWARE,
                'rssi': int(max(-95, min(-35, -58 + r.gauss(0, 6)))),
                'uptime': int(time.time() - self.started),
                'heap': int(180000 + r.gauss(0, 4000)),
            },
        }


def send(url, key, payload):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method='POST',
        headers={'Content-Type': 'application/json', 'X-API-KEY': key, 'X-Compact': '1'},
    )
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.status, json.loads(res.read())


def show(node, scenario, payload, status, body, tag=''):
    v = payload
    a = body.get('actions', {})
    relays = ' '.join(f'{k.upper()}:{"ON " if a.get(k) else "off"}' for k in ('fan', 'lights', 'alarm'))
    co2f = body.get('co2_30min')
    extra = f' | CO2+30min {co2f:.0f}' if co2f else ''
    extra += ' | ANOMALY' if body.get('anomaly') else ''
    print(f'[{node.room} {scenario:>8}]{tag} T {v["temperature"]:>4} RH {v["humidity"]:>4} '
          f'lux {v["light"]:>4} dB {v["noise"]:>4} CO2 {v["air_quality"]:>4} -> HTTP {status} '
          f'{body.get("status")} {body.get("score")} ML:{body.get("ml") or "-"}{extra} | {relays}')


def replay_history(nodes, args):
    """Send a lesson at real speed (CO2 +12 ppm per minute) with past timestamps."""
    now = datetime.now(timezone.utc)
    print(f'Replaying the last {args.history} minutes of a lesson (1 reading / minute)...')
    for node in nodes:
        node.co2_step, node.fan_drop = 12, 30          # realistic per-minute rates
        for m in range(args.history, -1, -1):
            _, payload = node.step('lesson', m)
            payload['timestamp'] = (now - timedelta(minutes=m)).isoformat()
            try:
                status, body = send(args.url, args.key, payload)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                print(f'Cannot reach server ({exc}).')
                return
            node.actions = body.get('actions', node.actions)
            if m % 10 == 0:
                show(node, f'-{m}min', payload, status, body)
        node.co2_step, node.fan_drop = 35, 60
    print('History done - now sending live readings.\n')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--url', default='http://127.0.0.1:8000/api/readings/')
    p.add_argument('--key', default='classroom-demo-key', help='Same as SENSOR_API_KEY in Django')
    p.add_argument('--room', default='NYA-A101')
    p.add_argument('--rooms', help='Comma-separated rooms, one virtual device each (overrides --room)')
    p.add_argument('--scenario', default='normal',
                   choices=list(SCENARIOS) + ['lesson', 'stuck', 'spike', 'random', 'cycle'])
    p.add_argument('--interval', type=float, default=5, help='Seconds between readings')
    p.add_argument('--count', type=int, default=0, help='Stop after N readings per room (0 = forever)')
    p.add_argument('--history', type=int, default=0, metavar='MIN',
                   help='First replay the last MIN minutes of a real-speed lesson (1 reading per minute, '
                        'real timestamps) so the 30-minute forecast has a true trend to learn from')
    p.add_argument('--outage', type=int, default=0, metavar='N',
                   help='Simulate Wi-Fi loss for readings N..N+4, then replay the buffer')
    p.add_argument('--basic', action='store_true',
                   help='Send only the 5 basic sensors (no PM2.5, VOC or presence)')
    p.add_argument('--seed', type=int)
    args = p.parse_args()

    rng = random.Random(args.seed)
    rooms = [r.strip() for r in (args.rooms or args.room).split(',') if r.strip()]
    nodes = [VirtualNode(room, rng, basic=args.basic) for room in rooms]
    print(f'{len(nodes)} virtual ESP32 node(s) -> {args.url}  (Ctrl+C to stop)')
    if args.history:
        replay_history(nodes, args)
    n = 0
    try:
        while args.count == 0 or n < args.count:
            scenario_now = CYCLE[(n // 8) % len(CYCLE)] if args.scenario == 'cycle' else args.scenario
            offline = args.outage and args.outage <= n < args.outage + 5
            for node in nodes:
                scenario, payload = node.step(scenario_now, n)
                if offline:
                    payload.update(timestamp=datetime.now(timezone.utc).isoformat(), buffered=True)
                    node.buffer.append(payload)
                    print(f'[{node.room}] Wi-Fi DOWN - stored reading in buffer ({len(node.buffer)} waiting)')
                    continue
                try:
                    while node.buffer:                     # replay oldest first
                        old = node.buffer[0]
                        status, body = send(args.url, args.key, old)
                        node.buffer.pop(0)
                        show(node, scenario, old, status, body, tag=' [replayed]')
                    status, body = send(args.url, args.key, payload)
                    node.actions = body.get('actions', node.actions)
                    show(node, scenario, payload, status, body)
                except urllib.error.HTTPError as exc:
                    print(f'HTTP {exc.code}: {exc.read().decode()[:300]}')
                except urllib.error.URLError as exc:
                    print(f'Cannot reach server ({exc.reason}). Is "python manage.py runserver" running?')
                except (TimeoutError, ConnectionError) as exc:
                    print(f'Network problem ({exc}); will retry next reading.')
            n += 1
            if args.count == 0 or n < args.count:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\nStopped.')


if __name__ == '__main__':
    main()
