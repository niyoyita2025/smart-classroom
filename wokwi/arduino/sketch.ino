// Smart Classroom - Arduino Uno sensor node (Wokwi simulation)
// Stand-ins: LDR = light, pot A1 = noise, A2 = CO2, A3 = PM2.5, A4 = VOC, A5 = temperature
#include <LiquidCrystal.h>

const int PIR_PIN = 2;
const int LED_GREEN = 3;
const int LED_RED = 4;
const int FAN_LED = 5;
const int LIGHTS_LED = 6;
const int BUZZER_PIN = 7;
const char* CLASSROOM = "NYA-A101";

LiquidCrystal lcd(8, 9, 10, 11, 12, 13);

void setup() {
pinMode(PIR_PIN, INPUT);
pinMode(LED_GREEN, OUTPUT);
pinMode(LED_RED, OUTPUT);
pinMode(FAN_LED, OUTPUT);
pinMode(LIGHTS_LED, OUTPUT);
pinMode(BUZZER_PIN, OUTPUT);
Serial.begin(9600);
lcd.begin(16, 2);
lcd.print("Smart Classroom");
lcd.setCursor(0, 1);
lcd.print("Starting...");
delay(1500);
}

void loop() {
float temperature = 15.0 + analogRead(A5) * 25.0 / 1023.0;
float light = analogRead(A0) * 1000.0 / 1023.0;
float noise = 30.0 + analogRead(A1) * 70.0 / 1023.0;
float co2 = 400.0 + analogRead(A2) * 2100.0 / 1023.0;
float pm25 = analogRead(A3) * 100.0 / 1023.0;
float voc = analogRead(A4) * 500.0 / 1023.0;
bool occupied = digitalRead(PIR_PIN) == HIGH;

bool problem = temperature > 29 || co2 > 1500 || pm25 > 35 || voc > 250 || noise > 70;
bool fan = temperature > 29 || co2 > 1500;
bool alarm = occupied && (co2 > 1500 || pm25 > 35 || voc > 250);
bool lights = occupied && light < 200;

digitalWrite(FAN_LED, fan ? HIGH : LOW);
digitalWrite(LIGHTS_LED, lights ? HIGH : LOW);
digitalWrite(LED_RED, problem ? HIGH : LOW);
digitalWrite(LED_GREEN, problem ? LOW : HIGH);
if (alarm) tone(BUZZER_PIN, 2000, 300);
else noTone(BUZZER_PIN);

lcd.clear();
lcd.setCursor(0, 0);
lcd.print("T:");
lcd.print(temperature, 1);
lcd.print("C CO2:");
lcd.print((int)co2);
lcd.setCursor(0, 1);
lcd.print(problem ? "Air: CHECK " : "Air: GOOD  ");
lcd.print(occupied ? "Occ" : "Empty");

Serial.print("classroom=");
Serial.print(CLASSROOM);
Serial.print(" temp=");
Serial.print(temperature, 1);
Serial.print(" light=");
Serial.print((int)light);
Serial.print(" noise=");
Serial.print(noise, 1);
Serial.print(" co2=");
Serial.print((int)co2);
Serial.print(" pm25=");
Serial.print(pm25, 1);
Serial.print(" voc=");
Serial.print((int)voc);
Serial.print(" occupied=");
Serial.print(occupied ? 1 : 0);
Serial.print(" fan=");
Serial.print(fan ? 1 : 0);
Serial.print(" alarm=");
Serial.println(alarm ? 1 : 0);

delay(2000);
}
