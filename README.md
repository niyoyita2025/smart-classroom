# Smart Classroom Environment Detector Using IoT and Artificial Intelligence

University of Rwanda, Nyarugenge Campus

The system measures **temperature, humidity, light, noise, CO₂, dust (PM2.5/PM10), chemical odours (VOC)
and whether people are present** in a classroom, stores the readings in a database, analyzes them with
**AI (rules + machine learning)**, and shows **live readings, charts, alerts and recommendations** on a web dashboard.

> **New:** professional sensor kit (SCD41, BH1750, INMP441, PMS5003, SGP40, LD2410, OLED).
> Read **[SENSORS_AND_SIMULATION.md](SENSORS_AND_SIMULATION.md)** for the sensor list, prices, wiring,
> and the 3 ways to simulate the project.

```
 SENSE        SCD41 · BH1750 · INMP441 · PMS5003 · SGP40 · LD2410   (Wokwi stand-ins in simulation)
                 │
 EDGE         ESP32: read → OLED → JSON + heartbeat (id, firmware, RSSI, uptime, RAM, NTP time)
              store-and-forward buffer when Wi-Fi drops · local fallback rules when server is down
                 │  HTTPS / HTTP POST, X-API-KEY                       ▲  {fan, lights, alarm}
                 ▼                                                     │
 CLOUD        Django API: validate → rules engine → ML comfort classifier → anomaly detector
                 │        → save (SQLite) → sensor health → 30-min forecast → explanation
                 │        → actuator decision (auto / manual override, hysteresis) ───┘
                 ▼
 INSIGHT      Dashboard (live, AI summary, why?, forecast, anomaly, device, controls)
              History · Alerts · Reports & ML evaluation · IoT devices · Admin
```

### What makes it a complete IoT + AI system

| Layer | Feature |
|---|---|
| **IoT** | Device registry and heartbeat (online/offline, Wi-Fi RSSI, firmware, uptime, free RAM) |
| **IoT** | Closed-loop control: AI commands a fan relay, a lights relay and an alarm buzzer; manual override on the dashboard |
| **IoT** | Store-and-forward: readings taken during Wi-Fi outages are re-sent with their NTP timestamp |
| **IoT** | Edge fallback rules on the ESP32 when the server cannot be reached; compact JSON replies for the device |
| **ML 1** | Comfort classifier: 5 algorithms compared with 5-fold cross-validation, best one kept automatically |
| **ML 2** | Time-series forecaster: CO₂ and temperature 30 minutes ahead, benchmarked against a baseline |
| **ML 3** | Unsupervised anomaly detection (Isolation Forest) |
| **AI** | Explainable AI: "why is the room Poor?" with the gain from fixing each sensor |
| **AI** | Predictive alerts ("CO₂ will pass 1000 ppm in 30 min — open windows now"), sensor-fault detection, plain-language summary |

---

## 1. What is in this folder

| Folder / file | What it is |
|---|---|
| `SENSORS_AND_SIMULATION.md` | Professional sensors, prices, wiring, how to simulate, how the AI uses each sensor |
| `wokwi/sketch.ino` | ESP32 firmware: `SIMULATION 1` = Wokwi stand-ins, `SIMULATION 0` = real sensors. OLED, LEDs, relays, buzzer, heartbeat, NTP, offline buffer, edge fallback, ArduinoJson command parsing |
| `wokwi/diagram.json` | Wokwi circuit: ESP32 + DHT22 + LDR + 4 potentiometers (noise, CO₂, PM2.5, VOC) + PIR + OLED + status LEDs + fan LED + lights LED + buzzer |
| `wokwi/libraries.txt` | Library list for Wokwi |
| `backend/` | Django website, API and database |
| `backend/monitor/rules.py` | **AI 1**: intelligent rules, comfort score, recommendations |
| `backend/monitor/ml.py` | **ML 1**: comfort classifier, algorithm comparison, explainable AI |
| `backend/monitor/forecast.py` | **ML 2**: 30-minute CO₂ / temperature forecaster |
| `backend/monitor/anomaly.py` | **ML 3**: Isolation Forest anomaly detector + sensor-health checks |
| `backend/monitor/control.py` | **IoT**: closed-loop fan / lights / alarm decisions with hysteresis and manual override |
| `backend/monitor/services.py` | The pipeline: save → analyse → forecast → explain → control → alerts; pattern reports |
| `backend/monitor/views.py` | Web pages and API |
| `backend/monitor/templates/` | Dashboard, History, Alerts, Reports, IoT devices pages (Bootstrap + Chart.js) |
| `backend/monitor/management/commands/` | Commands: `setup_demo`, `generate_demo_data`, `train_model`, `export_dataset` |
| `backend/ml_models/` | Trained models (`*.joblib`) and their evaluation results (`*metrics.json`) |
| `backend/monitor/tests.py`, `test_account_access.py` | 141 automatic tests (access rules, room isolation, attachments, maintenance, accounts) |
| `tools/simulate_esp32.py` | Virtual ESP32 node(s): realistic physics, heartbeat, obeys commands, fault injection, Wi-Fi outage |
| `notebooks/classroom_ml.ipynb` | Jupyter notebook: explore data, compare models, charts for your report |
| `requirements.txt` | Python packages |

---

## 2. Install (one time)

Open PowerShell **in the `smart-classroom` folder**.

```powershell
python -m venv .venv
```
```powershell
.\.venv\Scripts\Activate.ps1
```
```powershell
pip install -r requirements.txt
```

> If PowerShell blocks `Activate.ps1`, run once:
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

---

## 3. First run (one time)

```powershell
cd backend
```
```powershell
python manage.py migrate
```
```powershell
python manage.py setup_demo
```
```powershell
python manage.py generate_demo_data --days 14
```
```powershell
python manage.py train_model
```
```powershell
python manage.py createsuperuser
```

What each one does:
1. `migrate` creates the database (SQLite file `db.sqlite3`).
2. `setup_demo` adds comfort limits and 2 classrooms: `NYA-A101` (lecture room) and `NYA-LAB2` (computer lab).
3. `generate_demo_data` adds 14 days of realistic past readings (the forecaster and anomaly detector learn from them).
4. `train_model` trains **all three models** and prints their evaluation (takes ~30 s):
   ```
   [1/3] Comfort classifier
     Gradient Boosting (150 stages)    90.4% ±0.8%    0.851  <- selected
     Random Forest (150 trees)         88.9% ±1.5%    0.837
     ...
   [2/3] 30-minute forecaster
     air_quality  MAE 89.46  vs "no change" baseline 252.49  -> 64.6% better
     temperature  MAE  0.62  vs "no change" baseline   0.84  -> 26.8% better
   [3/3] Anomaly detector
     Isolation Forest trained on 1982 readings; 60 look unusual.
   ```
5. `createsuperuser` creates your admin login (for `/admin`).

> Run `train_model` again whenever you have more data — the models improve with real readings.

---

## 4. Start the website

```powershell
python manage.py runserver
```

Open **http://127.0.0.1:8000** in your browser.

| Page | What you see |
|---|---|
| **Dashboard** | Live sensors, comfort score, rules vs ML prediction, **AI summary**, **why this prediction** (explainable AI), **30-min forecast**, **anomaly & sensor health**, **IoT node status** and **fan / lights controls (Auto / On / Off)**, recommendations, alerts, trend chart with anomalies marked. Refreshes every 5 s. |
| **History** | All stored readings with filters (room, date, status), anomaly flag, **Download CSV** |
| **Alerts** | Rule alerts + AI alerts (predictive, anomaly, sensor health), each with a recommendation. Click **Resolve** when fixed. |
| **Reports & AI** | Patterns by hour, most frequent problems, **algorithm comparison table**, accuracy, F1, confusion matrix, permutation importance, **forecast error vs baseline**, **anomaly counts**, ML-vs-rules agreement |
| **IoT devices** | Every ESP32 node: online/offline, Wi-Fi signal, firmware, uptime, free RAM, readings, re-sent readings |
| **Room management** | Register or assign a room login, update department and staff details, enable or disable room access |
| **Room account** (`/room/`) | A room-scoped dashboard for status updates, incident reports, equipment, maintenance requests, and activity history |
| **Maintenance** | Assign and track room requests through completion; export maintenance reports as Excel or PDF |
| **Admin** (`/admin`) | Change comfort limits, classrooms, actuator modes, devices, all data |

Room accounts are created by an administrator under **Room management** and are bound to one room. Room logins are restricted to their room dashboard and cannot access other rooms, admin pages, sensor APIs, or actuator controls. Room incident reports and status changes are stored centrally and appear in the administrator dashboard's live activity and alert center. Administrators can open an incident to acknowledge or resolve it.

The administrator alert center uses a live server-sent event stream. Click **Test / enable alarm** once after signing in to unlock browser audio; the test button also verifies sound output. Critical and warning alerts use distinct tones. If audio is blocked or unavailable, the alert remains visible and the center explains how to enable sound. The incident and maintenance report downloads include Excel and PDF formats.

---

**Alarm sound.** While a critical room incident is open and unacknowledged, the administrator pages repeat an alarm sound until it is acknowledged or silenced. The sound file is `backend/monitor/static/monitor/sounds/alarm.mp3` (or `alarm.wav`). The included `alarm.wav` is an original placeholder siren; replace it with a sound you have the rights to use. Browsers allow sound only after one click on **Test / enable alarm** on each page load. If no sound file loads, a built-in tone repeats instead.

## 5. Send live readings

### Option A — Python simulator (easiest, no internet needed)

Keep `runserver` running. Open a **second** PowerShell in `smart-classroom`, activate the venv, then:

```powershell
python tools/simulate_esp32.py --scenario cycle --interval 3
```

Scenarios: `normal`, `lesson`, `hot`, `cold`, `humid`, `dark`, `noisy`, `stuffy`, `dusty`, `chemical`, `empty`, `bad`,
`stuck`, `spike`, `random`, `cycle`. Add `--basic` to send only the 5 basic sensors.

**Live demo script (5 minutes, for your presentation)** — keep the dashboard open next to the terminal:

| Step | Command | What the audience sees |
|---|---|---|
| 1. Closed loop | `python tools/simulate_esp32.py --scenario lesson --interval 3` | CO₂ climbs → fan turns **ON** → CO₂ falls → fan **OFF** (reasons listed under the controls) |
| 2. Manual override | Click **Fan → Off** on the dashboard | The next reading obeys; click **Auto** to give control back to the AI |
| 3. Forecast | `python tools/simulate_esp32.py --scenario lesson --history 90 --room NYA-LAB2` | 90 min of real-speed history, then the forecast card shows CO₂ in 30 min |
| 4. Explainable AI | `--scenario bad` | "Why this prediction?" bars show which sensors cause the discomfort; alarm buzzer ON |
| 5. Sensor fault | `--scenario stuck` (then `spike`) | Sensor-health card: "Temperature sensor is stuck…" / "jumped…" + alert |
| 6. Wi-Fi outage | `--outage 3 --count 12` | 5 readings buffered, then replayed with their original time (IoT devices page: *Re-sent*) |
| 7. Fleet | `--rooms NYA-A101,NYA-LAB2` | IoT devices page shows 2 online nodes |

> The forecaster learned the school timetable (lessons 07:00–18:00). During lesson time it predicts rising CO₂;
> in the evening it correctly predicts the room will empty and CO₂ will fall. Demo step 3 works best in school hours.

### Option B — Wokwi ESP32 simulation

The online Wokwi simulator runs on the internet, so it cannot reach `127.0.0.1` on your PC.
Use **ngrok** to give your Django site a public address:

1. Install ngrok from https://ngrok.com/download and sign in (free account).
2. Keep `runserver` running, and in another PowerShell run:
   ```powershell
   ngrok http 8000
   ```
3. Copy the `https://....ngrok-free.app` address it shows.
4. Go to https://wokwi.com → **New project → ESP32**.
5. Replace the files with ours: paste `wokwi/sketch.ino`, `wokwi/diagram.json`, and add a `libraries.txt` file with the content of `wokwi/libraries.txt`.
6. In `sketch.ino` change:
   ```cpp
   const char* SERVER_URL = "https://YOUR-ADDRESS.ngrok-free.app/api/readings/";
   ```
7. Press **▶ Start**. The Serial Monitor shows each reading and `HTTP 201` when it is saved.
8. During the simulation, click the sensors to change them:
   - **DHT22**: drag temperature / humidity sliders
   - **LDR**: change the light (lux) slider
   - **Potentiometers from left to right** = noise, CO₂, PM2.5 dust, VOC
   - **PIR sensor**: click "Simulate motion" = people present
   - The **OLED** shows all values; **green LED** = all good, **red LED** = problem.

> Wokwi has no SCD41, BH1750, INMP441, PMS5003, SGP40 or LD2410 parts, so stand-in parts are used.
> The same program runs the real sensors when you set `#define SIMULATION 0`.

### Option C — Real professional hardware

See **[SENSORS_AND_SIMULATION.md](SENSORS_AND_SIMULATION.md)** sections 3 and 4 (wiring, libraries, upload).

---

## 6. The API

**Send a reading** — `POST /api/readings/`

Header: `X-API-KEY: classroom-demo-key` · Body (JSON):
```json
{"classroom": "NYA-A101", "temperature": 31.0, "humidity": 70, "light": 150, "noise": 72, "air_quality": 1600,
 "pm25": 42.0, "pm10": 68.0, "voc_index": 180, "occupied": true,
 "device": {"id": "esp32-a1b2c3", "fw": "2.1.0", "rssi": -61, "uptime": 3600, "heap": 182000},
 "timestamp": 1763560000, "buffered": true}
```
The first 5 values are required. `pm25`, `pm10`, `voc_index`, `occupied` are optional (professional kit).
`device` is the IoT heartbeat (optional). `timestamp` (epoch seconds or ISO 8601, last 24 h) and `buffered`
are for readings re-sent after a Wi-Fi outage — buffered readings are stored but do not drive the relays.

Response `201`: full analysis — comfort score, per-parameter status, rules + ML status, recommendations,
`ai` (summary, explanation, forecast, anomaly, sensor health, predictive alerts), `actions` and `device`.
Send header **`X-Compact: 1`** (the ESP32 does) for a small reply:
```json
{"id": 2201, "score": 40, "status": "Poor", "ml": "Poor", "anomaly": true, "co2_30min": 1720,
 "actions": {"fan": true, "lights": true, "alarm": true}}
```
Wrong key → `401`. Wrong values → `400` with the field errors.

**Read data** — `GET /api/latest/?classroom=NYA-A101` · `GET /api/readings/?classroom=NYA-A101&limit=60` ·
`GET /api/classrooms/` · `GET /api/devices/`

**Control** — `POST /api/control/` (form fields `classroom`, `actuator` = `fan`|`lights`, `mode` = `auto`|`on`|`off`; CSRF-protected, used by the dashboard)

Change the API key with an environment variable before starting Django:
```powershell
$env:SENSOR_API_KEY = "my-secret-key"
```

---

## 7. How the AI works

**1. Intelligent rules** (`monitor/rules.py`) — each value is compared with comfort limits:

| Parameter | Ideal (good) | Acceptable (warning) | Outside → critical |
|---|---|---|---|
| Temperature | 20–26 °C | 18–29 °C | < 18 or > 29 |
| Humidity | 40–60 % | 30–70 % | < 30 or > 70 |
| Light | 300–1000 lux | 200–2000 lux | < 200 or > 2000 |
| Noise | ≤ 55 dB | ≤ 70 dB | > 70 |
| CO₂ | ≤ 1000 ppm | ≤ 1500 ppm | > 1500 |
| Dust PM2.5 | ≤ 15 µg/m³ | ≤ 35 µg/m³ | > 35 |
| VOC index | ≤ 150 | ≤ 250 | > 250 |

Score = 100 − 10 per warning − 25 per critical. Status: **Good** (no problems),
**Moderate** (only warnings), **Poor** (any critical). Each problem gets a recommendation.
Change the limits in **Admin → Threshold settings**.

**2. ML comfort classifier** (`monitor/ml.py`, supervised) — predicts how comfortable students
feel (Good / Moderate / Poor). Training compares **Logistic Regression, k-NN, Decision Tree, Random Forest and
Gradient Boosting** with 5-fold stratified cross-validation and keeps the best macro-F1 model, then reports
accuracy, per-class precision/recall/F1 and the confusion matrix on a held-out 25 % test set.
**Permutation importance** shows which sensors matter (works for any algorithm).
For the demo, labels are **simulated student survey answers** that include effects the rules don't capture
(hot *and* humid feels worse). With a real survey (`temperature,humidity,light,noise,air_quality,label`):
```powershell
python manage.py train_model --only comfort --csv survey.csv
```

**3. Explainable AI** (`ml.explain`) — for every prediction the model is asked: *"if only this sensor were
normal, how much more comfortable would the room be?"* (a counterfactual explanation). The dashboard shows
the sensors with the biggest gain, so a teacher knows **what to fix first**.

**4. ML forecaster** (`monitor/forecast.py`, supervised time series) — Gradient Boosting predicts CO₂ and
temperature **30 minutes ahead** from the current value, its 10- and 30-minute trends (least-squares slope,
so it works for any sending interval), time of day and occupancy. Evaluated with a **time-based split**
(train on the past, test on the most recent 20 %) against the "nothing changes" baseline.
Its forecast creates **predictive alerts** and switches the fan on **before** the air gets stuffy.

**5. Anomaly detection** (`monitor/anomaly.py`, unsupervised) — an **Isolation Forest** learns what normal
readings look like (no labels needed) and flags unusual combinations. **Sensor-health rules** catch hardware
faults: a value frozen for 8 readings (stuck sensor) or a change faster than physics allows (glitch).

**6. Smart control** (`monitor/control.py`) — fan ON when hot / stuffy / humid or when CO₂ is *forecast* to
pass the limit; OFF only when clearly back to normal (**hysteresis** stops relay chatter). Lights ON when dark
and occupied, OFF when the presence sensor says the room is empty. Alarm when CO₂, PM2.5 or VOC is critical
while people are present. Every decision comes with a written reason. Teachers can override (On / Off / Auto).

**7. Pattern analysis** (`monitor/services.py`) — the Reports page finds the worst and best hours,
the hottest and most stuffy times, the most frequent problems, ML-vs-rules agreement, anomaly counts,
and how often each value is outside its ideal range.

---

## 8. Jupyter notebook (for your report charts)

```powershell
cd backend
```
```powershell
python manage.py export_dataset ../notebooks/survey.csv --synthetic
```
```powershell
python manage.py export_dataset ../notebooks/readings.csv
```
```powershell
cd ../notebooks
```
```powershell
jupyter notebook classroom_ml.ipynb
```

It compares Decision Tree vs Random Forest, shows the confusion matrix, feature importance and hourly patterns.

---

## 9. Run the tests

```powershell
cd backend
```
```powershell
python manage.py test monitor
```

---

## 10. Testing plan (Phase 7)

| Test | How | Expected result |
|---|---|---|
| Normal classroom | `--scenario normal` | Score 100, Good, no alerts |
| Hot afternoon | `--scenario hot` | Temperature critical, humidity warning, tip to ventilate |
| Dark room | `--scenario dark` | Light critical, tip to switch on lights |
| Noisy class | `--scenario noisy` | Noise critical, tip to reduce noise |
| Stuffy room | `--scenario stuffy` | Air quality critical, tip to open windows |
| Wrong API key | change `--key` | HTTP 401, nothing saved |
| Broken sensor | send humidity 150 | HTTP 400, nothing saved |
| Data storage | check History page | Every reading saved with time |
| Closed loop | `--scenario lesson` | Fan ON above 1000 ppm, OFF below 850 ppm |
| Manual override | Dashboard Fan → Off | Next reply `"fan": false` even when hot |
| Frozen sensor | `--scenario stuck` | Sensor-health alert after 8 readings |
| Glitch | `--scenario spike` | "jumped … faster than a real room" alert |
| Wi-Fi outage | `--outage 3 --count 12` | 5 readings re-sent with original time, marked ☁ in History |
| Unusual reading | `--scenario bad` | Isolation Forest: "Unusual", red dot on the chart |
| Device offline | stop the simulator for 60 s | IoT devices page: Offline |

---

## 11. Limitations (write these in your report)

- LDR, sound sensor and MQ-135 give **estimates**, not calibrated lux, dB or CO₂ ppm.
- Comfort limits are guidelines for this project; adjust them for your campus and local standards.
- The comfort classifier is trained on simulated survey data until real student survey data is collected.
- The forecaster and anomaly detector learn from the demo history; retrain them on real readings after deployment.
  The forecaster learns the timetable it was trained on, so a new timetable needs retraining.
- The system gives recommendations from sensor data; it does not diagnose health or learning problems.
- Every monitoring page and sensor data API requires a signed-in administrator. Room clients see only their own room. Device readings are still posted with the API key.
- For real deployment: use HTTPS, a strong secret key and per-device API keys, PostgreSQL, administrator login,
  `DJANGO_DEBUG=0`, and MQTT (e.g. Mosquitto) if you have many devices. Set `WARM_UP_MODELS=1` under gunicorn
  so the models load at start-up.
