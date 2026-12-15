# Arduino Uno sensor node (Wokwi)

Circuit and sketch for the Arduino Uno sensor node. It runs in the Wokwi simulator and prints one reading every 2 seconds over serial.

## Where everything is

| Item | Location |
|------|----------|
| Live Wokwi simulation | https://wokwi.com/projects/483506144757097473 |
| Sketch (this repo) | [sketch.ino](sketch.ino) |
| Circuit (this repo) | [diagram.json](diagram.json) |
| Serial bridge to the server | [../../tools/arduino_serial_bridge.py](../../tools/arduino_serial_bridge.py) |

## Run it

1. Open the Wokwi link above and press play.
2. Open the serial monitor. Each line looks like:

   classroom=NYA-A101 temp=15.0 light=244 noise=30.0 co2=400 pm25=0.0 voc=0 occupied=0 fan=0 alarm=0

3. To send these readings to the live site, run the bridge on a PC connected to the Arduino over USB. The API key comes from an environment variable, not from this repo.

## Keep the two in sync

When you change the sketch, paste the same code into the Wokwi project and into sketch.ino, then commit. Keep diagram.json matching the circuit in Wokwi.
