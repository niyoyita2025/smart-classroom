#!/usr/bin/env python3
"""Forward Arduino Uno sensor lines to the Smart Classroom server.

The Uno sketch in wokwi/arduino/sketch.ino prints one line every 2 seconds:
    classroom=NYA-A101 temp=25.0 humidity=50.0 light=244 noise=30.0 co2=400 pm25=0.0 voc=0 occupied=0 fan=0 alarm=0

This bridge reads those lines from a serial port and POSTs them to /api/readings/
with the same X-API-KEY header the ESP32 uses.

Setup:
    pip install pyserial requests
    export SENSOR_API_KEY=<SENSOR_API_KEY value from Render>   (PowerShell: $env:SENSOR_API_KEY="...")
    python tools/arduino_serial_bridge.py --port COM5 --baud 9600

Keep the API key in an environment variable. Do not put it in this file.
"""
import argparse
import os
import re
import sys
import time

import requests
import serial

DEFAULT_URL = "https://smart-classroom-r9x9.onrender.com/api/readings/"
FIELD_RE = re.compile(r"(\w+)=(\S+)")


def parse_line(line):
    """Return the key=value fields of one sketch line, or None if it is not a reading."""
    fields = dict(FIELD_RE.findall(line))
    if "classroom" not in fields or "temp" not in fields:
        return None
    return fields


def to_payload(f):
    """Map the Uno's fields to the same JSON names the ESP32 sends."""
    payload = {
        "classroom": f["classroom"],
        "source": "arduino-uno",
        "temperature": float(f["temp"]),
        "light": round(float(f["light"])),
        "noise": float(f["noise"]),
        "air_quality": round(float(f["co2"])),
        "pm25": float(f["pm25"]),
        "voc_index": round(float(f["voc"])),
        "occupied": f.get("occupied", "0").lower() in ("1", "true", "yes"),
        "device": {"id": "arduino-uno", "fw": "uno-sketch"},
    }
    if "humidity" in f:  # the DHT22 in the newer sketch
        payload["humidity"] = float(f["humidity"])
    return payload


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True, help="serial port, e.g. COM5 or /dev/ttyACM0")
    ap.add_argument("--baud", type=int, default=9600, help="must match Serial.begin() in the sketch")
    ap.add_argument("--url", default=DEFAULT_URL)
    args = ap.parse_args()

    api_key = os.environ.get("SENSOR_API_KEY")
    if not api_key:
        sys.exit("Set the SENSOR_API_KEY environment variable first (value from Render).")

    session = requests.Session()
    session.headers.update({"X-API-KEY": api_key, "Content-Type": "application/json"})

    print(f"Reading {args.port} at {args.baud} baud -> {args.url}")
    with serial.Serial(args.port, args.baud, timeout=5) as port:
        while True:
            raw = port.readline().decode(errors="ignore").strip()
            if not raw:
                continue
            fields = parse_line(raw)
            if fields is None:
                print(raw)  # keep other sketch messages visible
                continue
            try:
                payload = to_payload(fields)
            except (KeyError, ValueError):
                print("Skipped unreadable line:", raw)
                continue
            try:
                resp = session.post(args.url, json=payload, timeout=10)
                print(f"HTTP {resp.status_code}: {resp.text[:200]}")
            except requests.RequestException as exc:
                print("Server not reachable, will try the next line:", exc)
                time.sleep(2)


if __name__ == "__main__":
    main()
