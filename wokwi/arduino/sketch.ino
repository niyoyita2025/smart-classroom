// Smart Classroom - Arduino Uno sensor node (Wokwi simulation)
// DHT22 (A5) = temperature + humidity
// LDR (A0) = light, pot A1 = noise, pot A2 = CO2, pot A3 = PM2.5, pot A4 = VOC
// PIR (D2) = people present
#include <LiquidCrystal.h>
#include <DHT.h>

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

void setup() {
  Serial.begin(9600);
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
  lcd.print("Starting...");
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

  float light = analogRead(A0) * 1000.0 / 1023.0;      // lux, 0-1000
  float noise = 30.0 + analogRead(A1) * 70.0 / 1023.0;  // dB, 30-100
  float co2 = 400.0 + analogRead(A2) * 2100.0 / 1023.0; // ppm, 400-2500
  float pm25 = analogRead(A3) * 100.0 / 1023.0;         // ug/m3, 0-100
  float voc = analogRead(A4) * 500.0 / 1023.0;          // VOC index, 0-500
  bool occupied = digitalRead(PIR_PIN) == HIGH;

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
  lcd.print("T:");
  lcd.print(temp, 1);
  lcd.print("C H:");
  lcd.print((int)hum);
  lcd.print("%");
  lcd.setCursor(0, 1);
  lcd.print("CO2:");
  lcd.print((int)co2);
  lcd.print(" Air:");
  lcd.print(air);

  Serial.print("classroom="); Serial.print(CLASSROOM);
  Serial.print(" temp="); Serial.print(temp, 1);
  Serial.print(" humidity="); Serial.print(hum, 1);
  Serial.print(" light="); Serial.print(light, 0);
  Serial.print(" noise="); Serial.print(noise, 1);
  Serial.print(" co2="); Serial.print(co2, 0);
  Serial.print(" pm25="); Serial.print(pm25, 1);
  Serial.print(" voc="); Serial.print(voc, 0);
  Serial.print(" occupied="); Serial.print(occupied ? 1 : 0);
  Serial.print(" fan="); Serial.print(fan ? 1 : 0);
  Serial.print(" alarm="); Serial.println(alarm ? 1 : 0);

  delay(2000);
}
