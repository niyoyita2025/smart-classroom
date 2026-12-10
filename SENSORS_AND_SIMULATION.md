# Professional Sensors, IoT, AI/ML and Simulation Guide

Smart Classroom Environment Detector — University of Rwanda, Nyarugenge Campus

---

## 1. The project in simple words

A small box on the classroom wall **measures the room** every 10 seconds, **sends the numbers over Wi-Fi**
to a website, and the website's **AI decides if the room is good for learning** and tells staff what to do.

```
 ┌──────────── SENSOR BOX (on the wall) ─────────────┐        ┌──────── SERVER (Django) ────────┐
 │ SCD41  → CO₂, temperature, humidity               │        │ 1. API checks the key + values  │
 │ BH1750 → light (lux)                              │  Wi-Fi │ 2. Saves in the database        │
 │ INMP441 → noise (dB)                              │ ─────► │ 3. AI rules → score + alerts    │
 │ PMS5003 → dust PM2.5 / PM10                       │  JSON  │ 4. ML model → comfort predicted │
 │ SGP40  → VOC (chemical smells)                    │        │ 5. Patterns → reports           │
 │ LD2410 → people present (radar)                   │        └───────────────┬─────────────────┘
 │ ESP32 brain + OLED screen + green/red LEDs        │                        │
 └───────────────────────────────────────────────────┘                        ▼
                                                            Dashboard · History · Alerts · Reports
```

| Layer | Technology | Job |
|---|---|---|
| **Sensing** | 6 professional sensors | Measure 9 values in the room |
| **IoT** | ESP32 + Wi-Fi + HTTP/JSON + API key | Collect and send data securely |
| **Edge display** | OLED + LEDs | Show values and green/red status in the room itself |
| **Cloud / backend** | Python + Django + database | Receive, validate, timestamp, store |
| **AI (rules)** | Expert rules + thresholds | Score 0–100, alerts, recommendations |
| **AI (ML)** | Random Forest (scikit-learn) | Predict how comfortable students feel |
| **AI (analytics)** | Pattern analysis | Worst hours, frequent problems, energy waste |
| **Interface** | Bootstrap + Chart.js | Live dashboard, charts, reports, CSV export |

---

## 2. Basic sensors vs professional sensors

Cheap student sensors only give *estimates*. The professional kit gives **real calibrated units** that are
used in commercial smart-building products.

| What we measure | Basic (old) | **Professional (new)** | Why the professional one is better |
|---|---|---|---|
| CO₂ (air freshness) | MQ-135 | **Sensirion SCD41** | True NDIR CO₂ in ppm (±50 ppm). MQ-135 cannot measure CO₂. |
| Temperature + humidity | DHT22 | **SCD41** (built in) | Same chip, digital, factory calibrated |
| Light | LDR | **ROHM BH1750** | Digital, real lux (1–65535 lx), no calibration needed |
| Noise | KY-038 | **INMP441** I2S microphone | Real audio samples → dB level; KY-038 only detects "loud / not loud" |
| Dust | — | **Plantower PMS5003** | Laser counter for PM2.5 and PM10 in µg/m³ |
| Chemicals / odours | — | **Sensirion SGP40** | VOC index 1–500 (100 = normal) from cleaning products, paint, markers |
| People present | — | **HLK-LD2410** mmWave radar | Detects people even when sitting still (PIR misses still people) |
| Local display | — | **SSD1306 OLED 0.96"** | Shows readings in the classroom |

### Shopping list (approximate prices — check shops in Kigali or online)

| Part | Qty | Approx. price (USD) |
|---|---|---|
| ESP32 DevKit V1 / DevKitC | 1 | 6 – 10 |
| Sensirion SCD41 module | 1 | 25 – 45 |
| BH1750 (GY-302) module | 1 | 2 – 4 |
| INMP441 I2S microphone | 1 | 3 – 5 |
| Plantower PMS5003 + cable | 1 | 15 – 25 |
| SGP40 module | 1 | 8 – 15 |
| HLK-LD2410 radar | 1 | 4 – 7 |
| SSD1306 OLED 128×64 I2C | 1 | 3 – 5 |
| LEDs (green, red) + 2× 220 Ω resistors | 1 set | 1 |
| 2-channel 5 V relay module (fan + lights) | 1 | 2 – 4 |
| Active buzzer 3.3–5 V (alarm) | 1 | 0.5 – 1 |
| Breadboard + jumper wires | 1 set | 4 – 6 |
| 5 V 2 A USB power supply | 1 | 4 – 6 |
| **Total** | | **≈ 75 – 130** |

---

## 3. Wiring the real hardware

All I2C sensors share **two wires** (SDA, SCL). That is why adding sensors is easy.

| Sensor | Sensor pin → ESP32 pin |
|---|---|
| **SCD41** | VCC→3V3, GND→GND, SDA→GPIO 21, SCL→GPIO 22 |
| **BH1750** | VCC→3V3, GND→GND, SDA→GPIO 21, SCL→GPIO 22, ADDR→GND |
| **SGP40** | VCC→3V3, GND→GND, SDA→GPIO 21, SCL→GPIO 22 |
| **OLED SSD1306** | VCC→3V3, GND→GND, SDA→GPIO 21, SCL→GPIO 22 |
| **PMS5003** | VCC→**5V**, GND→GND, TX→GPIO 16, RX→GPIO 17 |
| **INMP441** | VDD→3V3, GND→GND, L/R→GND, WS→GPIO 25, SCK→GPIO 26, SD→GPIO 33 |
| **LD2410** | VCC→**5V**, GND→GND, OUT→GPIO 27 |
| Green LED | GPIO 4 → 220 Ω → LED → GND |
| Red LED | GPIO 2 → 220 Ω → LED → GND |
| Relay module IN1 (fan / ventilation) | GPIO 18 (Wokwi: blue LED) |
| Relay module IN2 (classroom lights) | GPIO 19 (Wokwi: yellow LED) |
| Active buzzer (alarm) | + → GPIO 5, − → GND |

> **Safety:** the relay switches mains (230 V) devices. Let a qualified electrician wire the mains side,
> use a relay module with opto-isolation, and keep mains wiring inside a closed box.

Installation tips:
- Mount the box at **head height of seated students (1.1–1.5 m)**, away from windows, doors and direct sun.
- Keep the **PMS5003 fan away from the microphone** (fan noise) and give it open air holes.
- The SCD41 calibrates itself automatically if the room gets fresh air (≈420 ppm) at least once a week.
- The INMP441 gives raw dB. Compare once with a phone sound-meter app or a real meter and set `CALIBRATION_DB` in the code.

---

## 4. How to simulate the project (3 levels)

You can show the **whole project without buying anything**.

### Level 1 — Python simulator (easiest, no internet needed)

Pretends to be the ESP32 with all the professional sensors.

```powershell
cd "$HOME\Desktop\Smart Classroom Project\smart-classroom"
```
```powershell
.\.venv\Scripts\python.exe tools\simulate_esp32.py --scenario cycle --interval 3
```

| Scenario | What it simulates | What the AI should do |
|---|---|---|
| `normal` | Comfortable room | Score 100, Good |
| `hot` | Hot, humid afternoon | Temperature critical, ventilate |
| `cold` | Cold morning | Temperature low |
| `humid` | Rainy day | Humidity critical |
| `dark` | Lights off | Light critical, switch on lights |
| `noisy` | Group discussion | Noise critical |
| `stuffy` | Crowded room, windows closed | CO₂ critical, open windows |
| `dusty` | Dusty wind / construction | PM2.5 critical, close road-side windows |
| `chemical` | Cleaning products / paint | VOC critical, ventilate |
| `empty` | Nobody there, lights on | Energy tip: switch off lights |
| `bad` | Everything wrong | Poor, many alerts, alarm buzzer ON |
| `lesson` | Full class breathing: CO₂ keeps rising | Fan switches ON, CO₂ falls, fan switches OFF (closed loop) |
| `stuck` | Temperature/humidity sensor frozen | Sensor-health alert "sensor is stuck" |
| `spike` | One impossible reading (48 °C) | Sensor-health alert "jumped … faster than a real room" |
| `cycle` | Changes scenario every 8 readings | Good for a live demo |
| `--history 90` | 90 minutes of real-speed past readings first | Gives the 30-min forecast a true trend |
| `--outage 5` | Wi-Fi lost for readings 5–9 | Readings buffered, then replayed with original time |
| `--rooms A,B` | Several devices at once | Each appears on the IoT devices page |
| `--basic` | Old 5-sensor device | Dashboard shows "No sensor" for extras |

### Level 2 — Wokwi (simulated ESP32 circuit in the browser)

Wokwi does not have SCD41, BH1750, PMS5003, SGP40 or LD2410 parts, so the **same firmware** runs with
**stand-in parts** when `#define SIMULATION 1`:

| Real sensor | Wokwi stand-in | How to change the value during simulation |
|---|---|---|
| SCD41 temp/humidity | DHT22 | Click the DHT22, drag the sliders |
| SCD41 CO₂ | Potentiometer 2 (from left) | Turn the knob: 400 → 2500 ppm |
| BH1750 | Photoresistor (LDR) module | Click it, drag the lux slider |
| INMP441 | Potentiometer 1 | Turn the knob: 30 → 100 dB |
| PMS5003 | Potentiometer 3 | Turn the knob: 0 → 100 µg/m³ |
| SGP40 | Potentiometer 4 | Turn the knob: VOC 1 → 500 |
| LD2410 | PIR motion sensor | Click it → "Simulate motion" |
| OLED | SSD1306 | Shows the readings live, the AI score, CO₂ forecast and fan/light state |
| Fan relay | Blue LED (GPIO 18) | Lights when the server's AI turns the fan on |
| Lights relay | Yellow LED (GPIO 19) | Lights when the AI turns the classroom lights on |
| Alarm | Buzzer (GPIO 5) | Beeps while air quality is critical and people are present |

Steps:
1. Start Django: `cd backend` then `python manage.py runserver`.
2. In another PowerShell: `ngrok http 8000` → copy the `https://…ngrok-free.app` address.
3. Open https://wokwi.com → **New project → ESP32**.
4. Paste `wokwi/sketch.ino`, `wokwi/diagram.json`, and create `libraries.txt` with the content of `wokwi/libraries.txt`.
5. In `sketch.ino` set `SERVER_URL` to your ngrok address + `/api/readings/`.
6. Press **▶ Start**. The Serial Monitor shows `HTTP 201`, the OLED shows values, and the dashboard updates.
7. Turn the knobs → the red LED lights, an alert appears on the dashboard with a recommendation.
8. Turn the CO₂ knob up → the **blue fan LED** switches on (AI command from the server).
   Make the LDR dark with motion on the PIR → the **yellow lights LED** switches on.
   Turn CO₂ or PM2.5 to maximum → the **buzzer** beeps.
9. Change the `SERVER_URL` to a wrong address → the Serial Monitor shows `[edge] server offline -> local rules`
   and readings are stored in the buffer; fix it and they are re-sent (Wokwi gets real NTP time).
10. On the dashboard, set **Fan → On** or **Off**: on the next reading the blue LED obeys the manual override.

### Level 1b — Simulation and automatic control on the dashboard (no hardware)

Log in to the admin site once (`python manage.py createsuperuser`), then open the dashboard:

- **Simulation panel** (staff only): each button sends one simulated reading through the full AI pipeline.
  Use it to test thresholds, automatic device control, alerts and sound alerts.
- **Thresholds page** (staff only, menu → Thresholds): set the ideal and acceptable minimum and maximum for every
  sensor. Invalid limits are refused with a message next to the field. **Reset to defaults** restores the recommended values.
- **Room mode**: **Automatic** lets the AI control the fan/ventilation and lights. **Manual** freezes each device in its
  current state, and you then switch each one on or off with its own buttons.
- **Sound alerts**: the 🔊 button in the header turns on a beep. A new out-of-range reading gives one beep (warning)
  or three high beeps (critical), and the banner names the parameter that is outside its limits. An alert that stays
  open beeps again every 20 seconds. Browsers allow sound only after one click on the page.

### Level 3 — Real hardware

1. In `sketch.ino` set `#define SIMULATION 0`, your Wi-Fi name and password, and
   `SERVER_URL = "http://<your-PC-IP>:8000/api/readings/"` (find your IP with `ipconfig`).
2. Arduino IDE → Boards Manager → install **esp32 by Espressif**.
3. Library Manager → install: **Sensirion I2C SCD4x**, **BH1750** (Christopher Laws), **Adafruit SGP40 Sensor**,
   **PMS Library** (Mariusz Kacki), **Adafruit SSD1306**, **Adafruit GFX Library**.
4. Start Django so other devices can reach it: `python manage.py runserver 0.0.0.0:8000`.
5. Upload to the ESP32 and open the Serial Monitor (115200 baud).

---

## 5. How the AI and ML use the sensors

**Rules (expert system)** — limits used (editable in Admin → Threshold settings):

| Parameter | Ideal | Warning | Critical | Source of the limit |
|---|---|---|---|---|
| Temperature | 20–26 °C | 18–29 °C | outside | Thermal comfort guidance |
| Humidity | 40–60 % | 30–70 % | outside | Indoor comfort guidance |
| Light | 300–1000 lux | 200–2000 lux | outside | Classroom lighting guidance (≈300–500 lx on desks) |
| Noise | ≤ 55 dB | ≤ 70 dB | > 70 dB | Classroom acoustics guidance |
| CO₂ | ≤ 1000 ppm | ≤ 1500 ppm | > 1500 ppm | Ventilation guidance |
| PM2.5 | ≤ 15 µg/m³ | ≤ 35 µg/m³ | > 35 µg/m³ | WHO 2021 (24-hour guideline 15) |
| VOC index | ≤ 150 | ≤ 250 | > 250 | Sensirion VOC index scale |

**Smart context tips (presence sensor):**
- Room empty + lights on → "switch off the lights to save energy".
- Room empty + loud → "the noise comes from outside".
- Room occupied + warm + CO₂ rising → "plan a ventilation break".

**Machine learning** — a Random Forest uses all **7 measurements** to predict how students feel
(Good / Moderate / Poor). Current accuracy on test data: about **89 %**. Feature importance on the Reports page
shows which sensor matters most. If a basic device has no PM2.5/VOC sensor, the model uses normal clean-room values.

**Analytics** — the Reports page finds: worst and best hours, hottest hour, highest CO₂ and dust hours,
the most frequent problem, % of time occupied, and **% of empty time with lights left on** (energy waste).

---

## 6. Limitations to write in your report

- Simulation values come from knobs and scripts, not a real classroom.
- The INMP441 gives an unweighted dB level; for official dB(A) use a calibrated sound-level meter.
- The ML model is trained on simulated survey answers until real student surveys are collected
  (`python manage.py train_model --csv survey.csv`).
- Recommendations are based on sensor data; they are not medical or safety certifications.
