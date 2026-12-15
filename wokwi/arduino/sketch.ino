// Smart Classroom - Arduino Uno sensor node (Wokwi simulation)
// AUTO_SIMULATE = true : light, noise, CO2, PM2.5, VOC and presence change by themselves
// AUTO_SIMULATE = false: they follow the sliders/potentiometers and the PIR sensor
// Temperature and humidity always come from the DHT22 (click it in Wokwi to change them)
// LCD cycles through 3 pages every sample.
#include <LiquidCrystal.h>
#include <DHT.h>

const bool AUTO_SIMULATE = true;

const int PIR_PIN = 2;
const int LED_GREEN = 3;
const int LED_RED = 4;
const int FAN_LED = 5;
const int LIGHTS_LED = 6;
const int BUZZER_PIN = 7;
const int DHT_PIN = A5;
#define DHTTYPE DHT22

const char* CLASSROOM = "NYA-A101";

LiquidCrystal lcd(8, 9, 10, 11, 12, 13);
DHT dht(DHT_PIN, DHTTYPE);

// State for automatic mode
float simLight = 400, simNoise = 45, simCo2 = 600, simPm25 = 10, simVoc = 80;
bool simOccupied = false;
unsigned long lastPeopleChange = 0;
int page = 0;

// Random walk: move a value a little each sample, staying inside [lo, hi]
float walk(float v, float lo, float hi, float step) {
  v += (random(-100, 101) / 100.0) * step;
  if (v < lo) v = lo;
  if (v > hi) v = hi;
  return v;
}

void setup() {
  Serial.begin(9600);
  randomSeed(micros());
  pinMode(PIR_PIN, INPUT);
  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_RED, OUTPUT);
  pinMode(FAN_LED, OUTPUT);
  pinMode(LIGHTS_LED, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  dht.begin();
  lcd.begin(16, 2);
  lcd.print("Smart Classroom");
  lcd.setCursor(0, 1);
  lcd.print(AUTO_SIMULATE ? "Auto mode" : "Manual mode");
  delay(1500);
  lcd.clear();
}

void loop() {
  float temp = dht.readTemperature();
  float hum = dht.readHumidity();
  if (isnan(temp) || isnan(hum)) {
    Serial.println("DHT22 read failed");
    delay(2000);
    return;
  }

  float light, noise, co2, pm25, voc;
  bool occupied;
  if (AUTO_SIMULATE) {
    simLight = walk(simLight, 0, 1000, 60);
    simNoise = walk(simNoise, 30, 100, 4);
    simCo2 = walk(simCo2, 400, 2500, 80);
    simPm25 = walk(simPm25, 0, 100, 3);
    simVoc = walk(simVoc, 0, 500, 15);
    if (millis() - lastPeopleChange > 20000) { // people come and go about every 20 s
      simOccupied = random(0, 100) < 60;
      lastPeopleChange = millis();
    }
    light = simLight;
    noise = simNoise;
    co2 = simCo2;
    pm25 = simPm25;
    voc = simVoc;
    occupied = simOccupied;
  } else {
    light = analogRead(A0) * 1000.0 / 1023.0;      // lux, 0-1000
    noise = 30.0 + analogRead(A1) * 70.0 / 1023.0;  // dB, 30-100
    co2 = 400.0 + analogRead(A2) * 2100.0 / 1023.0; // ppm, 400-2500
    pm25 = analogRead(A3) * 100.0 / 1023.0;         // ug/m3, 0-100
    voc = analogRead(A4) * 500.0 / 1023.0;          // VOC index, 0-500
    occupied = digitalRead(PIR_PIN) == HIGH;
  }

  bool airPoor = co2 > 1500 || pm25 > 35 || voc > 250;
  bool airModerate = co2 > 1000 || pm25 > 15 || voc > 150;
  bool problem = temp < 18 || temp > 29 || hum < 30 || hum > 70 || noise > 70 || airPoor;
  bool fan = temp > 29 || co2 > 1500;
  bool alarm = occupied && airPoor;
  bool lights = occupied && light < 200;

  digitalWrite(LED_GREEN, problem ? LOW : HIGH);
  digitalWrite(LED_RED, problem ? HIGH : LOW);
  digitalWrite(FAN_LED, fan ? HIGH : LOW);
  digitalWrite(LIGHTS_LED, lights ? HIGH : LOW);
  if (alarm) tone(BUZZER_PIN, 2000, 300);
  else noTone(BUZZER_PIN);

  const char* air = airPoor ? "POOR" : (airModerate ? "MOD" : "GOOD");
  lcd.clear();
  lcd.setCursor(0, 0);
  if (page == 0) {
    lcd.print("T:"); lcd.print(temp, 1); lcd.print("C H:"); lcd.print((int)hum); lcd.print("%");
    lcd.setCursor(0, 1);
    lcd.print("CO2:"); lcd.print((int)co2); lcd.print(" "); lcd.print(air);
  } else if (page == 1) {
    lcd.print("L:"); lcd.print((int)light); lcd.print(" N:"); lcd.print((int)noise); lcd.print("dB");
    lcd.setCursor(0, 1);
    lcd.print("PM2.5:"); lcd.print((int)pm25); lcd.print(" VOC:"); lcd.print((int)voc);
  } else {
    lcd.print("Occupied: "); lcd.print(occupied ? "YES" : "NO");
    lcd.setCursor(0, 1);
    lcd.print("Fan:"); lcd.print(fan ? "ON" : "OFF"); lcd.print(" Alm:"); lcd.print(alarm ? "ON" : "OFF");
  }
  page = (page + 1) % 3;

  Serial.print("classroom="); Serial.print(CLASSROOM);
  Serial.print(" mode="); Serial.print(AUTO_SIMULATE ? "auto" : "manual");
  Serial.print(" temp="); Serial.print(temp, 1);
  Serial.print(" humidity="); Serial.print(hum, 1);
  Serial.print(" light="); Serial.print(light, 0);
  Serial.print(" noise="); Serial.print(noise, 1);
  Serial.print(" co2="); Serial.print(co2, 0);
  Serial.print(" pm25="); Serial.print(pm25, 1);
  Serial.print(" pm10="); Serial.print(pm25 * 1.6, 1);
  Serial.print(" voc="); Serial.print(voc, 0);
  Serial.print(" occupied="); Serial.print(occupied ? 1 : 0);
  Serial.print(" fan="); Serial.print(fan ? 1 : 0);
  Serial.print(" alarm="); Serial.print(alarm ? 1 : 0);
  Serial.print(" uptime="); Serial.println(millis() / 1000);

  delay(2000);
}
