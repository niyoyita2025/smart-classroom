#!/usr/bin/env python3
"""Send simulated sensor readings for each classroom to the Smart Classroom dashboard.

Each room gets its own stable "personality" (base temperature, humidity, light,
noise, air quality, dust, VOC) plus a small random walk every cycle, so every
room shows different numbers on the dashboard. Each reading also carries
PM10, occupancy and a device heartbeat (device ID, firmware, uptime).

Usage (run on your own computer):

export SENSOR_API_KEY="your-key-from-render" # Linux / macOS
set SENSOR_API_KEY=your-key-from-render # Windows cmd
python smart_classroom_simulator.py # every room on the site

Every cycle the script asks the site for the current list of rooms, so rooms
created later are picked up automatically. Room codes can also be given
explicitly, e.g. python smart_classroom_simulator.py LAB-101 LAB-102.

Options:
--url Site URL (default: https://smart-classroom-r9x9.onrender.com)
--interval Seconds between cycles (default: 30)
--once Send one cycle and exit (useful for testing)

Only the Python standard library is used, so nothing needs to be installed.
"""

import argparse
import json
import os
import random
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

DEFAULT_URL = "https://smart-classroom-r9x9.onrender.com"
FIRMWARE = "simulator-2.0"

# (min, max) for the starting value of each room; the walk keeps values in these bounds.
PROFILE_RANGES = {
    "temperature": (20.0, 29.0),
    "humidity": (38.0, 68.0),
    "light": (200.0, 900.0),
    "noise": (35.0, 65.0),
    "air_quality": (400.0, 1400.0),
    "pm25": (5.0, 30.0),
    "voc_index": (50.0, 200.0),
}

# Max change per cycle for each measurement.
STEP = {
    "temperature": 0.3,
    "humidity": 1.0,
    "light": 40.0,
    "noise": 3.0,
    "air_quality": 40.0,
    "pm25": 1.0,
    "voc_index": 6.0,
}

START_TIME = time.time()


def make_profile(room_code: str) -> dict:
    """Stable starting values for a room, so each room differs from the others."""
    rng = random.Random(room_code)
    return {k: rng.uniform(lo, hi) for k, (lo, hi) in PROFILE_RANGES.items()}


def walk(state: dict) -> dict:
    """Move each value a little, staying inside its allowed range."""
    new = {}
    for key, value in state.items():
        lo, hi = PROFILE_RANGES[key]
        value += random.uniform(-STEP[key], STEP[key])
        new[key] = min(hi, max(lo, value))
    return new


def build_payload(room_code: str, values: dict) -> dict:
    return {
        "classroom": room_code,
        "source": "simulator",
        "temperature": round(values["temperature"], 1),
        "humidity": round(values["humidity"], 1),
        "light": round(values["light"]),
        "noise": round(values["noise"], 1),
        "air_quality": round(values["air_quality"]),
        "pm25": round(values["pm25"], 1),
        "pm10": round(values["pm25"] * 1.6, 1),
        "voc_index": round(values["voc_index"]),
        "occupied": random.random() < 0.6,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "device": {
            "id": f"simulator-{socket.gethostname()}",
            "fw": FIRMWARE,
            "uptime": int(time.time() - START_TIME),
        },
    }


def local_ip_address() -> str:
    """The IP address this computer uses on the network (no data is actually sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            return probe.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "unknown"


def fetch_rooms(base_url: str) -> list:
    """Return the room codes currently on the site (public endpoint, no key needed)."""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/api/classrooms/", timeout=30) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
        return [item["code"] for item in data.get("classrooms", []) if item.get("code")]
    except (urllib.error.URLError, ValueError, KeyError) as error:
        print(f"Could not read room list ({error}); using the rooms given on the command line.")
        return []


def post_reading(base_url: str, api_key: str, payload: dict) -> tuple[int, str]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/readings/",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-API-KEY": api_key,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except urllib.error.URLError as error:
        return 0, str(error.reason)


def describe(payload: dict) -> str:
    """One readable line per room: every value the reading carries."""
    return (
        f"T={payload['temperature']}C H={payload['humidity']}% "
        f"light={payload['light']} noise={payload['noise']}dB "
        f"CO2/air={payload['air_quality']} PM2.5={payload['pm25']} PM10={payload['pm10']} "
        f"VOC={payload['voc_index']} occupied={'yes' if payload['occupied'] else 'no'} "
        f"uptime={payload['device']['uptime']}s"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate classroom sensor readings.")
    parser.add_argument("rooms", nargs="*", help="Optional extra room codes, for example LAB-101")
    parser.add_argument("--url", default=DEFAULT_URL, help="Site URL")
    parser.add_argument("--interval", type=int, default=30, help="Seconds between cycles")
    parser.add_argument("--once", action="store_true", help="Send one cycle and exit")
    args = parser.parse_args()

    api_key = os.environ.get("SENSOR_API_KEY", "").strip()
    if not api_key:
        print("Set the SENSOR_API_KEY environment variable first (copy it from Render).")
        return 1

    states = {}
    print(f"Computer name: {socket.gethostname()}")
    print(f"IP address on this network: {local_ip_address()}")
    print(f"Firmware: {FIRMWARE}")
    print(f"Simulating rooms on {args.url} (refreshing the room list every cycle)")

    try:
        while True:
            rooms = sorted(set(args.rooms) | set(fetch_rooms(args.url)))
            if not rooms:
                print("No rooms found yet. Create a room on the site, or pass codes on the command line.")
            for room in rooms:
                if room not in states:
                    states[room] = make_profile(room)
                    print(f"New room picked up: {room}")
                states[room] = walk(states[room])
                payload = build_payload(room, states[room])
                status, text = post_reading(args.url, api_key, payload)
                if status == 201:
                    print(f"[{room}] sent: {describe(payload)}")
                else:
                    print(f"[{room}] FAILED ({status}): {text[:200]}")
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
