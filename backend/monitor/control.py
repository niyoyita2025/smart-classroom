"""IoT closed loop: decide what the ESP32 should switch on or off.

Every response to a device contains `actions` = {fan, lights, alarm}.
The ESP32 drives a relay for the fan / ventilation, a relay for the lights
and a buzzer (in Wokwi: a blue LED, a yellow LED and a buzzer).

Each actuator has a mode set on the dashboard:
  auto -> the AI decides (rules + forecast + presence sensor)
  on   -> always on (manual override)
  off  -> always off (manual override)

Hysteresis (different on/off limits) stops relays from clicking on and off
when a value hovers around a limit.
"""

from django.core.cache import cache

AIR_SAFETY = ('air_quality', 'pm25', 'voc_index')


def _fan_auto(was_on, values, limits, forecast, reasons):
    t, co2, rh = values['temperature'], values['air_quality'], values['humidity']
    t_max, co2_max, rh_max = (limits['temperature']['ideal_max'], limits['air_quality']['ideal_max'],
                              limits['humidity']['ideal_max'])
    co2_future = None
    if forecast and 'air_quality' in forecast['targets']:
        co2_future = forecast['targets']['air_quality']['predicted']

    if not was_on:
        if t > t_max:
            reasons.append(f'Fan ON: temperature {t:.1f} °C is above {t_max:g} °C.')
            return True
        if co2 > co2_max:
            reasons.append(f'Fan ON: CO₂ {co2:.0f} ppm is above {co2_max:g} ppm.')
            return True
        if co2_future is not None and co2_future > co2_max:
            reasons.append(f'Fan ON early: CO₂ is forecast to reach {co2_future:.0f} ppm in '
                           f'{forecast["horizon_min"]} min.')
            return True
        if rh > rh_max + 5:
            reasons.append(f'Fan ON: humidity {rh:.0f} % is high.')
            return True
        return False
    # Already on: switch off only when clearly back to normal
    calm = (t < t_max - 1 and co2 < co2_max - 150 and rh < rh_max
            and (co2_future is None or co2_future < co2_max - 100))
    if calm:
        reasons.append('Fan OFF: temperature and CO₂ are back to normal.')
        return False
    return True


def _lights_auto(was_on, values, limits, occupied, reasons):
    light = values['light']
    low = limits['light']['ideal_min']
    if occupied is False:
        if was_on:
            reasons.append('Lights OFF: the room is empty (presence sensor) — saving energy.')
        return False
    if not was_on and light < low:
        reasons.append(f'Lights ON: only {light:.0f} lux, below {low:g} lux.')
        return True
    # When the lights are on, the sensor sees their light too, so only switch
    # off when there is plenty of daylight.
    if was_on and light > limits['light']['ideal_max']:
        reasons.append('Lights OFF: enough daylight.')
        return False
    return was_on


def decide(classroom, values, analysis, occupied, forecast, limits):
    """Return the commands for the device and update the classroom's stored state."""
    reasons = []
    fan_auto = _fan_auto(classroom.fan_on, values, limits, forecast, reasons)
    lights_auto = _lights_auto(classroom.lights_on, values, limits, occupied, reasons)

    fan = fan_auto if classroom.fan_mode == 'auto' else classroom.fan_mode == 'on'
    lights = lights_auto if classroom.lights_mode == 'auto' else classroom.lights_mode == 'on'
    if classroom.fan_mode != 'auto':
        reasons = [r for r in reasons if not r.startswith('Fan')] + [f'Fan manually set {classroom.fan_mode.upper()}.']
    if classroom.lights_mode != 'auto':
        reasons = [r for r in reasons if not r.startswith('Lights')] + [
            f'Lights manually set {classroom.lights_mode.upper()}.']

    alarm_params = [p for p in AIR_SAFETY if p in analysis.results and analysis.results[p].status == 'critical']
    alarm = bool(alarm_params) and occupied is not False
    if alarm:
        reasons.append('Alarm: air quality is critical while people are in the room.')

    if (fan, lights) != (classroom.fan_on, classroom.lights_on):
        classroom.fan_on, classroom.lights_on = fan, lights
        classroom.save(update_fields=['fan_on', 'lights_on'])

    if not reasons:
        reasons.append('No change needed: conditions are within the limits.')
    cache.set(_cache_key(classroom), {'alarm': alarm, 'reasons': reasons}, 3600)
    return {
        'fan': fan, 'lights': lights, 'alarm': alarm,
        'fan_mode': classroom.fan_mode, 'lights_mode': classroom.lights_mode,
        'reasons': reasons,
    }


def _cache_key(classroom):
    return f'actuator-decision:{classroom.pk}'


def current_state(classroom):
    """Actuator state for pages that only read (no new reading)."""
    last = cache.get(_cache_key(classroom)) or {'alarm': False, 'reasons': []}
    reasons = list(last['reasons'])
    if classroom.fan_mode != 'auto':
        reasons = [r for r in reasons if not r.startswith('Fan')] + [f'Fan manually set {classroom.fan_mode.upper()}.']
    if classroom.lights_mode != 'auto':
        reasons = [r for r in reasons if not r.startswith('Lights')] + [
            f'Lights manually set {classroom.lights_mode.upper()}.']
    return {'fan': classroom.fan_on, 'lights': classroom.lights_on, 'alarm': last['alarm'],
            'fan_mode': classroom.fan_mode, 'lights_mode': classroom.lights_mode, 'reasons': reasons}
