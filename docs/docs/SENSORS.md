# Sensors used in Emergency Technology – Smart Class Detection

## Sensor list

| No. | Sensor model | Measures | Notes |
|---|---|---|---|
| 1 | SCD41 | Temperature (°C), humidity (% RH), CO₂ (ppm) | Main climate sensor: 3 measurements |
| 2 | BH1750 | Light intensity (lux) | |
| 3 | INMP441 | Noise (dB / dBA) | Digital microphone; value is estimated after processing and calibration |
| 4 | PMS5003 | Dust particles: PM1.0, PM2.5, PM10 (µg/m³) | Dashboard uses PM2.5 |
| 5 | SGP40 | VOC index | Detects changes in volatile organic compounds |
| 6 | LD2410 | People presence and movement | Used for occupancy and energy-saving tips |
| 7 | MQ-2 | Smoke and combustible gas | Not a certified fire alarm on its own |
| 8 | SCD30 | CO₂, temperature, humidity | Optional alternative to SCD41; not needed alongside it |

## Summary

| Sensor model | Measurement |
|---|---|
| SCD41 | Temperature, humidity, CO₂ |
| BH1750 | Light intensity |
| INMP441 | Noise |
| PMS5003 | Dust PM2.5 |
| SGP40 | VOC |
| LD2410 | People presence |
| MQ-2 | Smoke / gas |
| SCD30 | Alternative CO₂ |

## Notes

- SCD41 and SCD30 do the same job. Fit only one CO₂ sensor per room.
- MQ-2 gives a smoke or gas warning only. It must not replace a certified fire alarm.
