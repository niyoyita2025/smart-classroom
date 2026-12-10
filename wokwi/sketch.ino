/*
 * Smart Classroom Environment Detector - ESP32 firmware (professional edition)
 * University of Rwanda, Nyarugenge Campus
 *
 * ONE program, TWO modes:
 *   SIMULATION 1  -> runs in Wokwi with stand-in parts (DHT22, LDR, potentiometers, PIR)
 *   SIMULATION 0  -> runs on a real ESP32 with professional market sensors:
 *
 *   Measurement        Professional sensor (real)      Wokwi stand-in (simulation)
 *   -----------------  ------------------------------  ---------------------------
 *   CO2 + temp + RH    Sensirion SCD41 (I2C, NDIR)      DHT22 + potentiometer (CO2)
 *   Light (lux)        ROHM BH1750 (I2C, digital lux)   Photoresistor (LDR) module
 *   Noise (dB)         INMP441 I2S MEMS microphone      Potentiometer
 *   Dust PM2.5/PM10    Plantower PMS5003 (UART, laser)  Potentiometer (PM2.5)
 *   VOC index          Sensirion SGP40 (I2C)            Potentiometer
 *   People present     HLK-LD2410 mmWave radar (OUT)    PIR motion sensor
 *   Local display      SSD1306 0.96" OLED (I2C)         SSD1306 OLED
 *   Status lights      Green + red LEDs                 Green + red LEDs
 *   Fan / ventilation  Relay module -> fan               Blue LED
 *   Classroom lights   Relay module -> lights            Yellow LED
 *   Alarm              Active buzzer                     Buzzer
 *
 * IoT features
 *   - Every 10 s: read sensors -> OLED -> POST JSON to Django (X-API-KEY auth)
 *   - Heartbeat: device id, firmware, Wi-Fi RSSI, uptime and free RAM in every message
 *   - Closed loop: the server's AI answers with {fan, lights, alarm}; the ESP32 drives
 *     the relays / LEDs and buzzer
 *   - Edge fallback: if the server cannot be reached, simple local rules control the
 *     fan and alarm so the room is still protected
 *   - Store and forward: readings taken while Wi-Fi is down are kept in RAM (with NTP
 *     time) and re-sent, oldest first, when the connection returns
 */

#define SIMULATION 1        // 1 = Wokwi, 0 = real hardware
#define FW_VERSION "2.1.0"

#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <time.h>
#include <ArduinoJson.h>           // library: "ArduinoJson" by Benoit Blanchon (v7)
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

#if SIMULATION
  #include "DHTesp.h"
#else
  #include <SensirionI2cScd4x.h>     // library: "Sensirion I2C SCD4x"
  #include <BH1750.h>                // library: "BH1750" by Christopher Laws
  #include <Adafruit_SGP40.h>        // library: "Adafruit SGP40 Sensor"
  #include <PMS.h>                   // library: "PMS Library" by Mariusz Kacki
  #include <driver/i2s.h>            // built into the ESP32 core (INMP441)
#endif

// ---------------- Settings: change these ----------------
#if SIMULATION
const char* WIFI_SSID     = "Wokwi-GUEST";   // Wokwi's virtual Wi-Fi (no password)
const char* WIFI_PASSWORD = "";
#else
const char* WIFI_SSID     = "YOUR-WIFI-NAME";
const char* WIFI_PASSWORD = "YOUR-WIFI-PASSWORD";
#endif

// Django API address. With ngrok: https://abcd-1234.ngrok-free.app/api/readings/
// On the same Wi-Fi as your PC:   http://192.168.1.20:8000/api/readings/
const char* SERVER_URL = "https://upcoming-sixth-operation.ngrok-free.dev/api/readings/";
const char* API_KEY    = "classroom-demo-key";   // must match SENSOR_API_KEY in Django
const char* CLASSROOM  = "NYA-A101";             // classroom code shown on the dashboard

const unsigned long SAMPLE_INTERVAL_MS = 2000;   // read the sensors every 2 seconds
const unsigned long SEND_INTERVAL_MS = 10000;    // send at least every 10 seconds...
// ...and send AT ONCE when the detector sees a real change (thresholds below)
const float CHANGE_TEMP = 0.5, CHANGE_HUM = 3, CHANGE_LUX_PCT = 0.25, CHANGE_NOISE = 8, CHANGE_CO2 = 100;
// --------------------------------------------------------

// Pins (same for simulation and real hardware where possible)
const int I2C_SDA      = 21;   // SCD41, BH1750, SGP40, OLED share the I2C bus
const int I2C_SCL      = 22;
const int PRESENCE_PIN = 27;   // LD2410 OUT pin  /  PIR in Wokwi
const int LED_GREEN    = 4;
const int LED_RED      = 2;
const int FAN_PIN      = 18;   // relay IN (fan)    /  blue LED in Wokwi
const int LIGHTS_PIN   = 19;   // relay IN (lights) /  yellow LED in Wokwi
const int BUZZER_PIN   = 5;    // active buzzer

#if SIMULATION
const int DHT_PIN   = 15;
const int LDR_PIN   = 34;      // analog inputs (ADC1 pins work with Wi-Fi on)
const int NOISE_PIN = 35;
const int CO2_PIN   = 32;
const int PM25_PIN  = 33;
const int VOC_PIN   = 36;      // "VP" pin on the board
#else
const int PMS_RX = 16;         // ESP32 RX2 <- PMS5003 TX
const int PMS_TX = 17;         // ESP32 TX2 -> PMS5003 RX
const int I2S_WS  = 25;        // INMP441 WS
const int I2S_SCK = 26;        // INMP441 SCK
const int I2S_SD  = 33;        // INMP441 SD
#endif

// Comfort limits for the local LEDs (Django has the full AI analysis)
const float TEMP_MIN = 18, TEMP_MAX = 29;
const float HUM_MIN = 30, HUM_MAX = 70;
const float LUX_MIN = 200, NOISE_MAX = 70, CO2_MAX = 1500, PM25_MAX = 35, VOC_MAX = 250;

struct Reading {
  float temperature, humidity, lux, noise, co2, pm25, pm10, voc;
  bool occupied;
  bool ok;        // false if a sensor failed
  time_t when;    // NTP time (0 = clock not set yet)
};

// Answer from the server's AI
struct ServerReply {
  bool valid = false;
  int score = -1;
  char status[10] = "?";
  bool fan = false, lights = false, alarm = false;
  float co2Forecast = NAN;
};

Adafruit_SSD1306 display(128, 64, &Wire, -1);
bool displayOk = false;
unsigned long lastSend = 0;
String deviceId;
ServerReply lastReply;

// Store-and-forward buffer for Wi-Fi outages
const int BUFFER_SIZE = 20;
Reading buffer[BUFFER_SIZE];
int bufferCount = 0;

// ============================================================ SIMULATION
#if SIMULATION
DHTesp dht;

float potMap(int pin, float low, float high) {
  return low + (analogRead(pin) / 4095.0) * (high - low);
}

// LDR module analog value -> lux (formula from Wokwi docs, 3.3 V version)
float ldrLux() {
  const float GAMMA = 0.7, RL10 = 50;
  float voltage = analogRead(LDR_PIN) / 4095.0 * 3.3;
  if (voltage >= 3.29) voltage = 3.29;
  if (voltage <= 0.01) return 100000;
  float resistance = 2000 * voltage / (1 - voltage / 3.3);
  return pow(RL10 * 1e3 * pow(10, GAMMA) / resistance, (1 / GAMMA));
}

void sensorsBegin() {
  analogReadResolution(12);
  dht.setup(DHT_PIN, DHTesp::DHT22);
  pinMode(PRESENCE_PIN, INPUT);
}

Reading readSensors() {
  Reading r;
  TempAndHumidity th = dht.getTempAndHumidity();
  r.ok = dht.getStatus() == 0;
  r.temperature = th.temperature;
  r.humidity    = th.humidity;
  r.lux         = ldrLux();
  r.noise       = potMap(NOISE_PIN, 30, 100);    // dB
  r.co2         = potMap(CO2_PIN, 400, 2500);    // ppm
  r.pm25        = potMap(PM25_PIN, 0, 100);      // µg/m³
  r.pm10        = r.pm25 * 1.6;
  r.voc         = potMap(VOC_PIN, 1, 500);       // VOC index
  r.occupied    = digitalRead(PRESENCE_PIN) == HIGH;
  return r;
}

// ============================================================ REAL HARDWARE
#else
SensirionI2cScd4x scd4x;
BH1750 lightMeter;
Adafruit_SGP40 sgp;
PMS pms(Serial2);
PMS::DATA pmsData;
float lastPm25 = NAN, lastPm10 = NAN;

void micBegin() {
  i2s_config_t config = {
    .mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX),
    .sample_rate = 16000,
    .bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT,
    .channel_format = I2S_CHANNEL_FMT_ONLY_LEFT,     // INMP441 L/R pin to GND
    .communication_format = I2S_COMM_FORMAT_STAND_I2S,
    .intr_alloc_flags = ESP_INTR_FLAG_LEVEL1,
    .dma_buf_count = 4,
    .dma_buf_len = 256,
    .use_apll = false,
  };
  i2s_pin_config_t pins = {
    .bck_io_num = I2S_SCK, .ws_io_num = I2S_WS,
    .data_out_num = I2S_PIN_NO_CHANGE, .data_in_num = I2S_SD,
  };
  i2s_driver_install(I2S_NUM_0, &config, 0, NULL);
  i2s_set_pin(I2S_NUM_0, &pins);
}

// RMS of 1 second of audio -> dB SPL.
// INMP441 sensitivity: -26 dBFS at 94 dB SPL. Not A-weighted: calibrate the
// CALIBRATION_DB offset against a real sound-level meter for accurate results.
float micDb() {
  const float CALIBRATION_DB = 0.0;
  static int32_t buffer[256];
  double sumSquares = 0;
  long count = 0;
  for (int i = 0; i < 62; i++) {                 // ~1 second at 16 kHz
    size_t bytesRead = 0;
    i2s_read(I2S_NUM_0, buffer, sizeof(buffer), &bytesRead, portMAX_DELAY);
    int n = bytesRead / 4;
    for (int j = 0; j < n; j++) {
      double s = (buffer[j] >> 8) / 8388608.0;   // 24-bit sample -> -1..1
      sumSquares += s * s;
    }
    count += n;
  }
  double rms = sqrt(sumSquares / max(count, 1L));
  if (rms <= 0) return 30;
  return 94.0 + 26.0 + 20.0 * log10(rms) + CALIBRATION_DB;
}

void sensorsBegin() {
  pinMode(PRESENCE_PIN, INPUT);
  scd4x.begin(Wire, SCD41_I2C_ADDR_62);
  scd4x.stopPeriodicMeasurement();
  delay(500);
  scd4x.startPeriodicMeasurement();              // new value every 5 s
  lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE);
  if (!sgp.begin()) Serial.println("SGP40 not found");
  Serial2.begin(9600, SERIAL_8N1, PMS_RX, PMS_TX);
  micBegin();
}

Reading readSensors() {
  Reading r;
  r.ok = true;

  // SCD41 gives a new value every 5 s; between updates keep the last one
  static float lastCo2 = NAN, lastT = NAN, lastRh = NAN;
  uint16_t co2 = 0;
  float t = NAN, rh = NAN;
  bool ready = false;
  scd4x.getDataReadyStatus(ready);
  if (ready && scd4x.readMeasurement(co2, t, rh) == 0 && co2 != 0) {
    lastCo2 = co2; lastT = t; lastRh = rh;
  }
  r.co2 = lastCo2; r.temperature = lastT; r.humidity = lastRh;
  if (isnan(lastCo2)) r.ok = false;               // no measurement yet since power-on
  t = lastT; rh = lastRh;

  r.lux = lightMeter.readLightLevel();
  r.noise = micDb();
  // SGP40 uses temperature and humidity to compensate the VOC index
  r.voc = sgp.measureVocIndex(isnan(t) ? 25 : t, isnan(rh) ? 50 : rh);

  if (pms.readUntil(pmsData, 2000)) {
    lastPm25 = pmsData.PM_AE_UG_2_5;
    lastPm10 = pmsData.PM_AE_UG_10_0;
  }
  r.pm25 = lastPm25;
  r.pm10 = lastPm10;
  r.occupied = digitalRead(PRESENCE_PIN) == HIGH;
  return r;
}
#endif

// ============================================================ COMMON
void connectWiFi() {
  Serial.print("Connecting to Wi-Fi");
#if SIMULATION
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD, 6);
#else
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
#endif
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    delay(250);
    Serial.print(".");
  }
  Serial.println(WiFi.status() == WL_CONNECTED ? " connected!" : " failed (will retry)");
}

bool hasProblem(const Reading& r) {
  return r.temperature < TEMP_MIN || r.temperature > TEMP_MAX ||
         r.humidity < HUM_MIN || r.humidity > HUM_MAX ||
         r.lux < LUX_MIN || r.noise > NOISE_MAX || r.co2 > CO2_MAX ||
         (!isnan(r.pm25) && r.pm25 > PM25_MAX) || r.voc > VOC_MAX;
}

// ---------------- Time (NTP) ----------------
void startClock() {
  configTime(0, 0, "pool.ntp.org", "time.google.com");   // UTC; Django converts to Kigali time
}

time_t nowEpoch() {
  time_t t = time(nullptr);
  return t > 1700000000 ? t : 0;     // 0 until NTP has synchronised
}

// ---------------- Actuators ----------------
void applyActions(bool fan, bool lights, bool alarm) {
  digitalWrite(FAN_PIN, fan ? HIGH : LOW);
  digitalWrite(LIGHTS_PIN, lights ? HIGH : LOW);
  if (alarm) tone(BUZZER_PIN, 2000, 300);   // short beep every cycle while critical
  else noTone(BUZZER_PIN);
}

// Edge intelligence: used only when the server is unreachable
void localFallback(const Reading& r) {
  bool fan = r.temperature > TEMP_MAX || r.co2 > CO2_MAX;
  bool alarm = r.occupied && (r.co2 > CO2_MAX || (!isnan(r.pm25) && r.pm25 > PM25_MAX) || r.voc > VOC_MAX);
  bool lights = r.occupied && r.lux < LUX_MIN;
  applyActions(fan, lights, alarm);
  Serial.printf("  [edge] server offline -> local rules: fan %s, lights %s, alarm %s\n",
                fan ? "ON" : "off", lights ? "ON" : "off", alarm ? "ON" : "off");
}

// Air quality in one word, from CO2, dust and VOC (same idea as the dashboard tile)
const char* airQualityWord(const Reading& r) {
  bool poor = r.co2 > CO2_MAX || (!isnan(r.pm25) && r.pm25 > PM25_MAX) || r.voc > VOC_MAX;
  bool moderate = r.co2 > 1000 || (!isnan(r.pm25) && r.pm25 > 15) || r.voc > 150;
  return poor ? "Poor" : moderate ? "Moderate" : "Good";
}

// Device screen: the same five values the dashboard shows at the top
void showOnDisplay(const Reading& r, bool problem, int httpCode) {
  if (!displayOk) return;
  display.clearDisplay();
  display.setTextSize(1);
  display.setTextColor(SSD1306_WHITE);
  display.setCursor(0, 0);
  display.printf("Temp:  %.1f C\n", r.temperature);
  display.printf("Hum:   %.0f %%\n", r.humidity);
  display.printf("Light: %.0f lux\n", r.lux);
  display.printf("Noise: %.0f dB\n", r.noise);
  display.printf("Air Quality: %s\n", airQualityWord(r));
  display.drawFastHLine(0, 42, 128, SSD1306_WHITE);
  display.setCursor(0, 46);
  if (lastReply.valid) display.printf("%s %s %d/100\n", CLASSROOM, lastReply.status, lastReply.score);
  else display.printf("%s %s\n", CLASSROOM, problem ? "CHECK!" : "GOOD");
  if (httpCode > 0) display.printf("Sent OK  Fan %s", digitalRead(FAN_PIN) ? "ON" : "off");
  else display.printf("OFFLINE buf %d", bufferCount);
  display.display();
}

// Has the detector seen something worth sending right now?
bool changedEnough(const Reading& a, const Reading& b) {
  return fabs(a.temperature - b.temperature) >= CHANGE_TEMP ||
         fabs(a.humidity - b.humidity) >= CHANGE_HUM ||
         fabs(a.lux - b.lux) >= max(20.0f, b.lux * CHANGE_LUX_PCT) ||
         fabs(a.noise - b.noise) >= CHANGE_NOISE ||
         fabs(a.co2 - b.co2) >= CHANGE_CO2 ||
         a.occupied != b.occupied ||
         hasProblem(a) != hasProblem(b) ||
         strcmp(airQualityWord(a), airQualityWord(b)) != 0;
}

// ---------------- Network ----------------
String buildJson(const Reading& r, bool buffered) {
  JsonDocument doc;
  doc["classroom"] = CLASSROOM;
  doc["source"] = "esp32";
  doc["temperature"] = serialized(String(r.temperature, 1));
  doc["humidity"] = serialized(String(r.humidity, 1));
  doc["light"] = (int)round(r.lux);
  doc["noise"] = serialized(String(r.noise, 1));
  doc["air_quality"] = (int)round(r.co2);
  if (isnan(r.pm25)) { doc["pm25"] = nullptr; doc["pm10"] = nullptr; }
  else { doc["pm25"] = serialized(String(r.pm25, 1)); doc["pm10"] = serialized(String(r.pm10, 1)); }
  doc["voc_index"] = (int)round(r.voc);
  doc["occupied"] = r.occupied;
  if (r.when) doc["timestamp"] = (long)r.when;
  if (buffered) doc["buffered"] = true;
  JsonObject dev = doc["device"].to<JsonObject>();
  dev["id"] = deviceId;
  dev["fw"] = FW_VERSION;
  dev["rssi"] = WiFi.RSSI();
  dev["uptime"] = millis() / 1000;
  dev["heap"] = ESP.getFreeHeap();
  String body;
  serializeJson(doc, body);
  return body;
}

void parseReply(const String& payload) {
  JsonDocument doc;
  if (deserializeJson(doc, payload)) return;   // not JSON: keep the previous reply
  lastReply.valid = true;
  lastReply.score = doc["score"] | -1;
  strlcpy(lastReply.status, doc["status"] | "?", sizeof(lastReply.status));
  lastReply.fan = doc["actions"]["fan"] | false;
  lastReply.lights = doc["actions"]["lights"] | false;
  lastReply.alarm = doc["actions"]["alarm"] | false;
  lastReply.co2Forecast = doc["co2_30min"].isNull() ? NAN : doc["co2_30min"].as<float>();
}

int postJson(const String& body, bool applyReply) {
  HTTPClient http;
  WiFiClientSecure secureClient;
  bool started;
  if (String(SERVER_URL).startsWith("https")) {
    secureClient.setInsecure();               // demo only: skip certificate check
    started = http.begin(secureClient, SERVER_URL);
  } else {
    started = http.begin(SERVER_URL);
  }
  if (!started) return -1;

  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-API-KEY", API_KEY);
  http.addHeader("X-Compact", "1");                       // small JSON reply for the ESP32
  http.addHeader("ngrok-skip-browser-warning", "true");
  http.setTimeout(8000);
  int code = http.POST(body);
  Serial.printf("POST %s\n  -> HTTP %d\n", body.c_str(), code);
  if (code > 0) {
    String reply = http.getString();
    Serial.println("  " + reply);
    if (code == 201 && applyReply) parseReply(reply);
  }
  http.end();
  return code;
}

void bufferReading(const Reading& r) {
  if (bufferCount == BUFFER_SIZE) {                     // full: drop the oldest
    for (int i = 1; i < BUFFER_SIZE; i++) buffer[i - 1] = buffer[i];
    bufferCount--;
  }
  buffer[bufferCount++] = r;
  Serial.printf("  stored offline (%d in buffer)\n", bufferCount);
}

void flushBuffer() {
  while (bufferCount > 0) {
    int code = postJson(buildJson(buffer[0], true), false);
    if (code != 201 && code != 400) return;             // still failing: try next time (400 = drop bad row)
    for (int i = 1; i < bufferCount; i++) buffer[i - 1] = buffer[i];
    bufferCount--;
  }
}

int sendReading(const Reading& r) {
  if (WiFi.status() != WL_CONNECTED) connectWiFi();
  if (WiFi.status() != WL_CONNECTED) {
    if (r.when) bufferReading(r);                      // only readings with a real time can be replayed
    return -1;
  }
  flushBuffer();
  int code = postJson(buildJson(r, false), true);
  if (code <= 0 && r.when) bufferReading(r);
  return code;
}

void setup() {
  Serial.begin(115200);
  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_RED, OUTPUT);
  pinMode(FAN_PIN, OUTPUT);
  pinMode(LIGHTS_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  uint8_t mac[6];
  WiFi.macAddress(mac);
  char id[24];
  snprintf(id, sizeof(id), "esp32-%02x%02x%02x", mac[3], mac[4], mac[5]);
  deviceId = id;
  Wire.begin(I2C_SDA, I2C_SCL);
  displayOk = display.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  if (displayOk) {
    display.clearDisplay();
    display.setTextColor(SSD1306_WHITE);
    display.setCursor(0, 0);
    display.println("Smart Classroom");
    display.println("Starting...");
    display.display();
  }
  Serial.println(SIMULATION ? "Smart Classroom - SIMULATION mode" : "Smart Classroom - REAL sensors");
  Serial.printf("Device %s  firmware %s\n", deviceId.c_str(), FW_VERSION);
  sensorsBegin();
  connectWiFi();
  startClock();
}

unsigned long lastSample = 0;
Reading lastSent;
bool haveSent = false;
int lastHttpCode = 0;

void loop() {
  if (lastSample != 0 && millis() - lastSample < SAMPLE_INTERVAL_MS) return;
  lastSample = millis();

  Reading r = readSensors();
  if (!r.ok) {
    Serial.println("Sensor error - skipping this reading");
    return;
  }
  r.when = nowEpoch();

  // Detect -> send automatically: right away on a real change, otherwise every SEND_INTERVAL_MS
  bool due = !haveSent || millis() - lastSend >= SEND_INTERVAL_MS;
  bool changed = haveSent && changedEnough(r, lastSent);
  if (!due && !changed) {
    showOnDisplay(r, hasProblem(r), lastHttpCode);   // keep the local screen live between sends
    return;
  }
  if (changed && !due) Serial.println("Change detected -> sending now");
  lastSend = millis();
  lastSent = r;
  haveSent = true;
  Serial.printf("T %.1fC | RH %.0f%% | %.0f lux | %.0f dB | CO2 %.0f | PM2.5 %.0f | VOC %.0f | %s\n",
                r.temperature, r.humidity, r.lux, r.noise, r.co2, r.pm25, r.voc,
                r.occupied ? "occupied" : "empty");

  bool problem = hasProblem(r);
  digitalWrite(LED_RED, problem ? HIGH : LOW);
  digitalWrite(LED_GREEN, problem ? LOW : HIGH);

  int code = sendReading(r);
  lastHttpCode = code;
  if (code == 201 && lastReply.valid) {
    applyActions(lastReply.fan, lastReply.lights, lastReply.alarm);   // AI decision from the server
  } else if (code <= 0) {
    localFallback(r);                                                 // edge decision
  }
  showOnDisplay(r, problem, code);
}
