import json
from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

import io

from . import anomaly, control, forecast, incidents
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import ProtectedError
from django.test import override_settings

from .forms import SystemSettingsForm
from .models import (Alert, AuditLog, Classroom, Device, DeviceConnectionLog, Incident,
                     MaintenanceRequest, MeasurementStandard, ResponsiblePerson, RoomAccount, RoomActivity,
                     RoomThreshold, Sensor, SensorCalibration, SensorReading, SystemSettings, ThresholdSetting)
from .rules import DEFAULT_THRESHOLDS, PARAMETER_ORDER, analyze, get_thresholds
from .services import reading_to_dict, save_reading

GOOD = {'temperature': 23, 'humidity': 50, 'light': 500, 'noise': 45, 'air_quality': 700}
BAD = {'temperature': 31, 'humidity': 75, 'light': 120, 'noise': 78, 'air_quality': 1800}


class RulesTests(TestCase):
    def test_comfortable_room_is_good(self):
        a = analyze(GOOD)
        self.assertEqual(a.status, 'Good')
        self.assertEqual(a.score, 100)
        self.assertEqual(a.problems, [])

    def test_slightly_warm_is_moderate(self):
        a = analyze({**GOOD, 'temperature': 27.5})
        self.assertEqual(a.status, 'Moderate')
        self.assertEqual(a.results['temperature'].status, 'warning')
        self.assertEqual(a.score, 90)

    def test_bad_room_is_poor_with_recommendations(self):
        a = analyze(BAD)
        self.assertEqual(a.status, 'Poor')
        self.assertEqual(len(a.problems), 5)
        self.assertTrue(any('lights' in r for r in a.recommendations))
        self.assertTrue(any('fresh air' in r for r in a.recommendations))


class ProfessionalSensorTests(TestCase):
    def test_dust_and_voc_are_checked(self):
        a = analyze({**GOOD, 'pm25': 50, 'voc_index': 320})
        self.assertEqual(a.results['pm25'].status, 'critical')
        self.assertEqual(a.results['voc_index'].status, 'critical')
        self.assertEqual(a.status, 'Poor')

    def test_missing_extras_are_skipped(self):
        a = analyze({**GOOD, 'pm25': None})
        self.assertNotIn('pm25', a.results)
        self.assertEqual(a.status, 'Good')

    def test_empty_room_with_lights_on_gives_energy_tip(self):
        a = analyze({**GOOD, 'light': 600}, occupied=False)
        self.assertTrue(any('save energy' in r for r in a.recommendations))
        self.assertEqual(a.score, 100)   # a tip is not a problem


@override_settings(SENSOR_API_KEY='test-key')
class ApiTests(TestCase):
    url = '/api/readings/'

    def post(self, data, key='test-key'):
        return self.client.post(self.url, json.dumps(data), content_type='application/json',
                                HTTP_X_API_KEY=key)

    def test_rejects_missing_key(self):
        res = self.post({'classroom': 'R1', **GOOD}, key='wrong')
        self.assertEqual(res.status_code, 401)
        self.assertEqual(SensorReading.objects.count(), 0)

    def test_rejects_invalid_values(self):
        res = self.post({'classroom': 'R1', **GOOD, 'humidity': 150, 'noise': 'loud'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('humidity', res.json()['fields'])
        self.assertIn('noise', res.json()['fields'])

    def test_stores_reading_and_creates_alerts(self):
        res = self.post({'classroom': 'R1', **BAD})
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertEqual(body['rule_status'], 'Poor')
        self.assertTrue(Classroom.objects.filter(code='R1').exists())
        self.assertEqual(Alert.objects.exclude(parameter__in=['forecast', 'anomaly', 'sensor']).count(), 5)
        self.assertIn('ai', body)
        self.assertIn('summary', body['ai'])

    def test_professional_kit_reading(self):
        res = self.post({'classroom': 'R1', **GOOD, 'pm25': 9.5, 'pm10': 15, 'voc_index': 110, 'occupied': True})
        self.assertEqual(res.status_code, 201)
        r = SensorReading.objects.get()
        self.assertEqual((r.pm25, r.pm10, r.voc_index, r.occupied), (9.5, 15, 110, True))
        self.assertEqual(res.json()['rule_status'], 'Good')

    def test_rejects_bad_occupied_value(self):
        res = self.post({'classroom': 'R1', **GOOD, 'occupied': 'maybe'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('occupied', res.json()['fields'])

    def test_latest_and_list(self):
        self.client.force_login(get_user_model().objects.create_user('api_staff', password='pw-12345', is_staff=True))
        self.post({'classroom': 'R1', **GOOD})
        self.post({'classroom': 'R1', **BAD})
        latest = self.client.get('/api/latest/?classroom=R1').json()
        self.assertEqual(latest['rule_status'], 'Poor')
        listing = self.client.get('/api/readings/?classroom=R1').json()
        self.assertEqual(listing['count'], 2)


@override_settings(SENSOR_API_KEY='test-key')
class IoTTests(TestCase):
    url = '/api/readings/'

    def setUp(self):
        user = get_user_model().objects.create_user('control-admin', password='pw-12345', is_staff=True)
        self.client.force_login(user)

    def post(self, data, compact=False):
        extra = {'HTTP_X_COMPACT': '1'} if compact else {}
        return self.client.post(self.url, json.dumps(data), content_type='application/json',
                                HTTP_X_API_KEY='test-key', **extra)

    def test_device_heartbeat_is_registered(self):
        dev = {'id': 'esp32-abc123', 'fw': '2.1.0', 'rssi': -61, 'uptime': 120, 'heap': 200000}
        self.post({'classroom': 'R1', **GOOD, 'device': dev})
        self.post({'classroom': 'R1', **GOOD, 'device': dev})
        d = Device.objects.get(device_id='esp32-abc123')
        self.assertEqual((d.firmware, d.rssi, d.readings_count), ('2.1.0', -61, 2))
        self.assertTrue(d.online)
        self.assertEqual(d.classroom.code, 'R1')
        self.assertEqual(SensorReading.objects.filter(device=d).count(), 2)

    def test_compact_reply_has_actuator_commands(self):
        res = self.post({'classroom': 'R1', **BAD, 'pm25': 60, 'occupied': True}, compact=True)
        body = res.json()
        self.assertEqual(res.status_code, 201)
        self.assertEqual(set(body['actions']), {'fan', 'lights', 'alarm'})
        self.assertTrue(body['actions']['fan'])       # hot + stuffy
        self.assertTrue(body['actions']['lights'])    # dark and occupied
        self.assertTrue(body['actions']['alarm'])     # critical air while occupied
        self.assertNotIn('parameters', body)          # small payload

    def test_buffered_reading_keeps_device_time(self):
        when = timezone.now() - timedelta(minutes=20)
        res = self.post({'classroom': 'R1', **GOOD, 'timestamp': int(when.timestamp()), 'buffered': True})
        self.assertEqual(res.status_code, 201)
        r = SensorReading.objects.get()
        self.assertTrue(r.buffered)
        self.assertLess(abs((r.timestamp - when).total_seconds()), 1)

    def test_rejects_timestamp_in_future(self):
        res = self.post({'classroom': 'R1', **GOOD, 'timestamp': (timezone.now() + timedelta(hours=1)).isoformat()})
        self.assertEqual(res.status_code, 400)
        self.assertIn('timestamp', res.json()['fields'])

    def test_manual_override_from_dashboard(self):
        Classroom.objects.create(code='R1', name='Room 1')
        res = self.client.post('/api/control/', {'classroom': 'R1', 'actuator': 'fan', 'mode': 'on'})
        self.assertEqual(res.status_code, 200)
        body = self.post({'classroom': 'R1', **GOOD}, compact=True).json()
        self.assertTrue(body['actions']['fan'])       # forced on although the room is fine
        self.client.post('/api/control/', {'classroom': 'R1', 'actuator': 'fan', 'mode': 'auto'})
        body = self.post({'classroom': 'R1', **GOOD}, compact=True).json()
        self.assertFalse(body['actions']['fan'])

    def test_control_rejects_bad_input(self):
        res = self.client.post('/api/control/', {'classroom': 'R1', 'actuator': 'door', 'mode': 'on'})
        self.assertEqual(res.status_code, 400)

    def test_control_requires_administrator_login(self):
        self.client.logout()
        res = self.client.post('/api/control/', {'classroom': 'R1', 'actuator': 'fan', 'mode': 'on'})
        self.assertEqual(res.status_code, 403)


class ControlTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='R1', name='Room 1')
        self.limits = get_thresholds()

    def decide(self, values, occupied=True, fc=None):
        return control.decide(self.room, values, analyze(values, self.limits), occupied, fc, self.limits)

    def test_fan_hysteresis(self):
        self.assertTrue(self.decide({**GOOD, 'temperature': 27})['fan'])
        self.assertTrue(self.decide({**GOOD, 'temperature': 25.5})['fan'])   # still on: not clearly cool
        self.assertFalse(self.decide({**GOOD, 'temperature': 24})['fan'])

    def test_fan_starts_early_from_forecast(self):
        fc = {'horizon_min': 30, 'targets': {'air_quality': {'predicted': 1300}}}
        a = self.decide(GOOD, fc=fc)
        self.assertTrue(a['fan'])
        self.assertTrue(any('forecast' in r for r in a['reasons']))

    def test_lights_off_when_room_empty(self):
        self.room.lights_on = True
        self.assertFalse(self.decide({**GOOD, 'light': 150}, occupied=False)['lights'])


class SensorHealthTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='R1', name='Room 1')

    def add(self, seconds_ago, **changes):
        return SensorReading.objects.create(classroom=self.room, source='esp32',
                                            timestamp=timezone.now() - timedelta(seconds=seconds_ago),
                                            **{**GOOD, **changes})

    def test_stuck_sensor(self):
        for i in range(anomaly.STUCK_READINGS, 0, -1):
            last = self.add(i * 10, noise=45 + i * 0.7)
        problems = anomaly.sensor_health(last)
        self.assertTrue(any('Temperature sensor is stuck' in p for p in problems))
        self.assertFalse(any('Noise' in p for p in problems))

    def test_impossible_jump(self):
        self.add(20)
        last = self.add(10, temperature=45)
        self.assertTrue(any('jumped' in p for p in anomaly.sensor_health(last)))


class ForecastTests(TestCase):
    def test_slope(self):
        times = [0, 60, 120, 180]
        self.assertAlmostEqual(forecast._slope_per_min(times, [400, 410, 420, 430]), 10)
        self.assertEqual(forecast._slope_per_min([0], [400]), 0)

    def test_training_set_pairs_readings_30_min_apart(self):
        room = Classroom.objects.create(code='R1', name='Room 1')
        start = timezone.now() - timedelta(hours=3)
        rows = [SensorReading(classroom=room, timestamp=start + timedelta(minutes=10 * i), occupied=True,
                              **{**GOOD, 'air_quality': 500 + 20 * i}) for i in range(10)]
        data = forecast.make_training_set(rows)
        X, y, base = data['air_quality']
        self.assertEqual(len(X), 7)                   # the last 3 have no "30 minutes later"
        self.assertEqual(y[0] - base[0], 60)          # 3 steps x 20 ppm
        self.assertAlmostEqual(X[3][1], 2.0)          # 10-minute trend = 2 ppm/min


class RoomModeTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='R1', name='Room 1')
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_user('room-mode-admin', password='pw-12345', is_staff=True))

    def control(self, **data):
        return self.client.post('/api/control/', {'classroom': 'R1', **data})

    def test_room_automatic_and_manual(self):
        res = self.control(actuator='all', mode='auto')
        self.assertEqual(res.json()['room_mode'], 'auto')
        self.room.refresh_from_db()
        self.assertEqual((self.room.fan_mode, self.room.lights_mode), ('auto', 'auto'))

        self.room.fan_on, self.room.lights_on = True, False
        self.room.save()
        res = self.control(actuator='all', mode='manual')   # freeze each device in its current state
        self.assertEqual(res.json()['room_mode'], 'manual')
        self.room.refresh_from_db()
        self.assertEqual((self.room.fan_mode, self.room.lights_mode), ('on', 'off'))

    def test_room_mode_rejects_device_modes(self):
        self.assertEqual(self.control(actuator='all', mode='on').status_code, 400)


class ThresholdSettingsTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.staff = User.objects.create_user('admin_t', password='x', is_staff=True)

    def form(self, **override):
        from .rules import DEFAULT_THRESHOLDS, PARAMETER_ORDER
        data = {}
        for p in PARAMETER_ORDER:
            d = DEFAULT_THRESHOLDS[p]
            data[f'{p}__ideal_min'] = d['ideal_min']
            data[f'{p}__ideal_max'] = d['ideal_max']
            data[f'{p}__acceptable_min'] = d['acceptable_min']
            data[f'{p}__acceptable_max'] = d['acceptable_max']
        data.update(override)
        return data

    def test_thresholds_page_needs_staff(self):
        res = self.client.get('/thresholds/')
        self.assertEqual(res.status_code, 302)

    def test_invalid_limits_are_not_saved(self):
        self.client.force_login(self.staff)
        res = self.client.post('/thresholds/', self.form(**{'temperature__acceptable_min': 25}))
        self.assertEqual(res.status_code, 200)            # form shown again with the error
        self.assertFalse(ThresholdSetting.objects.exists())

    def test_valid_limits_are_saved_and_used(self):
        self.client.force_login(self.staff)
        res = self.client.post('/thresholds/', self.form(**{'temperature__ideal_max': 22,
                                                            'temperature__acceptable_max': 24}))
        self.assertRedirects(res, '/thresholds/', fetch_redirect_response=False)
        self.assertEqual(get_thresholds()['temperature']['ideal_max'], 22)
        self.assertEqual(ThresholdSetting.objects.count(), 7)

    def test_reset_removes_custom_limits(self):
        self.client.force_login(self.staff)
        ThresholdSetting.objects.create(parameter='noise', unit='dB', ideal_min=0, ideal_max=40,
                                        acceptable_min=0, acceptable_max=60)
        self.client.post('/thresholds/', {'action': 'reset'})
        self.assertFalse(ThresholdSetting.objects.exists())


class SimulationTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.room = Classroom.objects.create(code='R1', name='Room 1')
        self.staff = User.objects.create_user('sim_staff', password='x', is_staff=True)

    def test_simulation_needs_staff(self):
        res = self.client.post('/api/simulate/', {'classroom': 'R1', 'scenario': 'bad'})
        self.assertEqual(res.status_code, 403)
        self.assertFalse(SensorReading.objects.exists())

    def test_simulated_bad_room_runs_the_pipeline(self):
        self.client.force_login(self.staff)
        res = self.client.post('/api/simulate/', {'classroom': 'R1', 'scenario': 'bad'})
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertEqual(body['source'], 'simulator')
        self.assertEqual(body['rule_status'], 'Poor')
        self.assertTrue(body['actions']['alarm'] or body['actions']['fan'])
        self.assertTrue(Alert.objects.filter(classroom=self.room, parameter='temperature').exists())

    def test_dashboard_shows_simulation_only_to_staff(self):
        self.assertEqual(self.client.get('/?room=R1').status_code, 200)
        self.assertNotContains(self.client.get('/?room=R1'), 'data-scenario="bad"')
        self.client.force_login(self.staff)
        self.assertContains(self.client.get('/?room=R1'), 'data-scenario="bad"')

    def test_unknown_scenario_is_rejected(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post('/api/simulate/', {'classroom': 'R1', 'scenario': 'nope'}).status_code, 400)


class PageTests(TestCase):
    def test_pages_load(self):
        self.client.force_login(get_user_model().objects.create_user('pages_staff', password='pw-12345', is_staff=True))
        room = Classroom.objects.create(code='R1', name='Room 1')
        from .services import save_reading
        save_reading(room, BAD)
        for name in ['dashboard', 'history', 'alerts', 'reports', 'devices']:
            res = self.client.get(reverse(name))
            self.assertEqual(res.status_code, 200, name)
        self.assertEqual(self.client.get('/history/?format=csv').status_code, 200)

    def test_live_stream_pushes_new_reading(self):
        self.client.force_login(get_user_model().objects.create_user('stream_staff', password='pw-12345', is_staff=True))
        room = Classroom.objects.create(code='R1', name='Room 1')
        from .services import save_reading
        reading, _, _ = save_reading(room, GOOD)
        res = self.client.get('/api/stream/?classroom=R1&last_id=0')
        self.assertEqual(res['Content-Type'], 'text/event-stream')
        chunks = iter(res.streaming_content)
        self.assertIn(b'retry', next(chunks))
        event = next(chunks).decode()
        self.assertIn(f'id: {reading.id}', event)
        self.assertIn('event: reading', event)
        data = json.loads(event.split('data: ', 1)[1])
        self.assertEqual(data['rule_status'], 'Good')
        self.assertIn('open_alerts', data)
        res.close()

    def test_resolve_alerts(self):
        self.client.force_login(get_user_model().objects.create_user('alerts_staff', password='pw-12345', is_staff=True))
        room = Classroom.objects.create(code='R1', name='Room 1')
        from .services import save_reading
        save_reading(room, BAD)
        self.client.post(reverse('resolve_alerts'), {'room': 'R1'})
        self.assertFalse(Alert.objects.filter(resolved=False).exists())


class ManualEntryTests(TestCase):
    """Staff type measurements into the form; they go through the same AI pipeline."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.staff = get_user_model().objects.create_user('staff', password='pw-12345', is_staff=True)
        self.url = reverse('measurement_entry')
        self.payload = {'classroom': self.room.pk, 'temperature': '23', 'humidity': '50',
                        'light': '500', 'noise': '45', 'air_quality': '700'}

    def test_non_staff_is_sent_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response['Location'])

    def test_staff_sees_the_form(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="air_quality"')

    def test_valid_entry_is_saved_as_manual_and_analysed(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, self.payload)
        self.assertRedirects(response, self.url)
        reading = SensorReading.objects.get()
        self.assertEqual(reading.source, 'manual')
        self.assertEqual(reading.classroom, self.room)
        self.assertEqual(reading.rule_status, 'Good')
        self.assertIsNone(reading.pm25)

    def test_optional_sensors_are_stored_when_given(self):
        self.client.force_login(self.staff)
        self.client.post(self.url, {**self.payload, 'pm25': '12', 'voc_index': '150', 'pm10': '20'})
        reading = SensorReading.objects.get()
        self.assertEqual(reading.pm25, 12)
        self.assertEqual(reading.voc_index, 150)
        self.assertEqual(reading.pm10, 20)

    def test_bad_room_creates_alerts(self):
        self.client.force_login(self.staff)
        self.client.post(self.url, {**self.payload, 'temperature': '31', 'humidity': '75',
                                    'light': '120', 'noise': '78', 'air_quality': '1800'})
        reading = SensorReading.objects.get()
        self.assertEqual(reading.rule_status, 'Poor')
        self.assertTrue(Alert.objects.filter(reading=reading).exists())

    def test_out_of_range_value_is_rejected(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, {**self.payload, 'humidity': '140'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SensorReading.objects.exists())
        self.assertIn('humidity', response.context['form'].errors)

    def test_missing_required_value_is_rejected(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, {**self.payload, 'noise': ''})
        self.assertFalse(SensorReading.objects.exists())
        self.assertIn('noise', response.context['form'].errors)

    def test_future_time_is_rejected(self):
        self.client.force_login(self.staff)
        future = (timezone.now() + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M')
        response = self.client.post(self.url, {**self.payload, 'measured_at': future})
        self.assertFalse(SensorReading.objects.exists())
        self.assertIn('measured_at', response.context['form'].errors)

    def test_past_time_is_used_as_the_measurement_time(self):
        self.client.force_login(self.staff)
        past = timezone.localtime(timezone.now() - timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M')
        self.client.post(self.url, {**self.payload, 'measured_at': past})
        reading = SensorReading.objects.get()
        self.assertEqual(timezone.localtime(reading.timestamp).strftime('%Y-%m-%dT%H:%M'), past)


class IncidentTests(TestCase):
    """Incidents open, escalate and close from the same readings the sensors send."""

    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        SystemSettings.load()   # default: 2 normal readings close an incident

    def reading(self, **changes):
        return save_reading(self.room, {**GOOD, **changes})[0]

    def test_continuing_warning_is_one_incident(self):
        self.reading(temperature=27.5)
        self.reading(temperature=27.8)
        self.reading(temperature=27.6)
        inc = Incident.objects.get()
        self.assertEqual((inc.parameter, inc.severity, inc.status), ('temperature', 'warning', 'open'))
        self.assertAlmostEqual(inc.actual_value, 27.6)
        self.assertEqual(inc.sensor_name, 'SCD41')
        self.assertEqual(inc.code, f'INC-{inc.pk:06d}')
        self.assertEqual(inc.source, 'esp32')

    def test_warning_escalates_to_critical(self):
        self.reading(temperature=27.5)
        self.reading(temperature=31)
        inc = Incident.objects.get()
        self.assertEqual(inc.severity, 'critical')
        self.assertIsNotNone(inc.escalated_at)

    def test_closes_automatically_after_normal_readings(self):
        self.reading(temperature=27.5)
        self.reading()
        self.assertEqual(Incident.objects.get().status, 'open')
        self.reading()
        inc = Incident.objects.get()
        self.assertEqual(inc.status, 'resolved')
        self.assertTrue(inc.resolved_automatically)
        self.assertIsNotNone(inc.resolved_at)

    def test_problem_during_recovery_restarts_the_count(self):
        self.reading(temperature=27.5)
        self.reading()
        self.reading(temperature=27.5)
        self.reading()
        self.assertEqual(Incident.objects.get().status, 'open')

    def test_missing_optional_value_is_not_zero_and_not_normal(self):
        self.reading(pm25=20)     # warning: above the 15 µg/m³ ideal maximum
        self.reading(pm25=None)   # sensor not sending pm25: must not count as normal
        self.reading(pm25=None)
        inc = Incident.objects.get(parameter='pm25')
        self.assertEqual(inc.status, 'open')
        self.assertEqual(inc.good_streak, 0)
        self.assertEqual(inc.actual_value, 20)

    def test_incidents_cannot_be_deleted_with_their_room(self):
        self.reading(temperature=27.5)
        with self.assertRaises(ProtectedError):
            self.room.delete()
        self.assertEqual(Incident.objects.count(), 1)

    def test_dashboard_payload_lists_open_incidents(self):
        reading, analysis, ai = save_reading(self.room, {**GOOD, 'temperature': 27.5})
        payload = reading_to_dict(reading, analysis, ai)
        self.assertEqual(len(payload['incidents']), 1)
        self.assertEqual(payload['incidents'][0]['severity'], 'warning')


class RoomThresholdTests(TestCase):
    def test_room_limits_apply_only_to_that_room(self):
        room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        other = Classroom.objects.create(code='NYA-B202', name='Lab B202')
        RoomThreshold.objects.create(classroom=room, parameter='temperature', unit='°C', ideal_min=18,
                                     ideal_max=22, acceptable_min=16, acceptable_max=26)
        save_reading(room, {**GOOD, 'temperature': 23})     # warning for this room
        save_reading(other, {**GOOD, 'temperature': 23})    # still good for the other room
        self.assertEqual(Incident.objects.get().classroom, room)
        self.assertEqual(get_thresholds(room)['temperature']['ideal_max'], 22)
        self.assertEqual(get_thresholds(other)['temperature']['ideal_max'],
                         DEFAULT_THRESHOLDS['temperature']['ideal_max'])


class SystemSettingsTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user('admin2', password='pw-12345', is_staff=True)
        self.url = reverse('settings')
        self.data = {'project_name': 'Lab Monitor Pro', 'organisation': 'Test Org',
                     'notifications_enabled': 'on', 'alarm_sound': 'on', 'voice_enabled': 'on',
                     'voice_lang': 'en-US', 'voice_name': '', 'volume': 70, 'repeat_minutes': 5,
                     'escalation_minutes': 2, 'critical_priority': 'on', 'announce_recovery': 'on',
                     'recovery_readings': 3, 'theme': 'light', 'description': 'Test'}

    def test_settings_page_is_staff_only(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response['Location'])

    def test_name_change_is_saved_audited_and_shown(self):
        self.client.force_login(self.staff)
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        self.assertEqual(SystemSettings.load().project_name, 'Lab Monitor Pro')
        self.assertTrue(AuditLog.objects.filter(action='settings.saved', user=self.staff).exists())
        self.assertContains(self.client.get(self.url), 'Lab Monitor Pro')

    def test_volume_out_of_range_is_rejected(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, {**self.data, 'volume': 150})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(SystemSettings.load().volume, 150)

    def test_logo_that_is_not_an_image_is_rejected(self):
        upload = SimpleUploadedFile('logo.png', b'this is not a picture', content_type='image/png')
        form = SystemSettingsForm(self.data, {'logo': upload}, instance=SystemSettings.load())
        self.assertFalse(form.is_valid())
        self.assertIn('logo', form.errors)

    def test_logo_over_two_megabytes_is_rejected(self):
        upload = SimpleUploadedFile('logo.png', b'0' * (2 * 1024 * 1024 + 1), content_type='image/png')
        form = SystemSettingsForm(self.data, {'logo': upload}, instance=SystemSettings.load())
        self.assertFalse(form.is_valid())
        self.assertIn('logo', form.errors)

    def test_only_one_settings_row_exists(self):
        SystemSettings.load()
        SystemSettings.load()
        self.assertEqual(SystemSettings.objects.count(), 1)


class IncidentPagesTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.staff = get_user_model().objects.create_user('staff3', password='pw-12345', is_staff=True)
        save_reading(self.room, {**GOOD, 'temperature': 27.5})
        self.inc = Incident.objects.get()
        self.url = reverse('incident_detail', args=[self.inc.code])
        self.client.force_login(self.staff)

    def test_list_filters_by_status(self):
        open_page = self.client.get(reverse('incidents') + '?status=open')
        self.assertContains(open_page, self.inc.code)
        resolved_page = self.client.get(reverse('incidents') + '?status=resolved')
        self.assertContains(resolved_page, 'No incidents match these filters')

    def test_csv_export_contains_the_incident(self):
        response = self.client.get(reverse('incidents') + '?format=csv')
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertContains(response, self.inc.code)

    def test_acknowledge_then_resolve_with_a_note(self):
        self.client.post(self.url, {'action': 'acknowledge'})
        self.inc.refresh_from_db()
        self.assertEqual(self.inc.status, 'acknowledged')
        self.assertEqual(self.inc.acknowledged_by, self.staff)

        self.client.post(self.url, {'action': 'resolve', 'resolution_note': ''})
        self.inc.refresh_from_db()
        self.assertNotEqual(self.inc.status, 'resolved')   # a resolution needs a note

        self.client.post(self.url, {'action': 'resolve', 'resolution_note': 'Opened the windows'})
        self.inc.refresh_from_db()
        self.assertEqual(self.inc.status, 'resolved')
        self.assertEqual(self.inc.resolved_by, self.staff)
        self.assertFalse(self.inc.resolved_automatically)
        self.assertEqual(self.inc.resolution_note, 'Opened the windows')
        self.assertTrue(AuditLog.objects.filter(action='incident.resolve', target=self.inc.code).exists())

    def test_investigation_notes_are_kept_in_order(self):
        self.client.post(self.url, {'action': 'investigate', 'notes': 'Checked the HVAC'})
        self.client.post(self.url, {'action': 'investigate', 'notes': 'Sensor reads correctly'})
        self.inc.refresh_from_db()
        self.assertEqual(self.inc.status, 'investigating')
        self.assertIn('Checked the HVAC', self.inc.notes)
        self.assertLess(self.inc.notes.index('Checked'), self.inc.notes.index('Sensor reads'))

    def test_resolved_incident_cannot_be_acknowledged_again(self):
        self.client.post(self.url, {'action': 'resolve', 'resolution_note': 'Done'})
        self.client.post(self.url, {'action': 'acknowledge'})
        self.inc.refresh_from_db()
        self.assertEqual(self.inc.status, 'resolved')

    def test_incident_pages_are_staff_only(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.get(reverse('incidents')).status_code, 302)


class RoomStandardPageTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.standard = MeasurementStandard.objects.create(name='WHO Air Quality Guidelines',
                                                           issuing_body='WHO', version='2021')
        self.staff = get_user_model().objects.create_user('staff4', password='pw-12345', is_staff=True)
        self.client.force_login(self.staff)
        self.url = reverse('thresholds') + '?room=NYA-A101'

    def _form(self):
        data = {'room': 'NYA-A101', 'standard': self.standard.pk}
        for p in PARAMETER_ORDER:
            data.update({f'{p}__ideal_min': 10, f'{p}__ideal_max': 20,
                         f'{p}__acceptable_min': 5, f'{p}__acceptable_max': 30})
        return data

    def test_room_limits_and_standard_are_saved_and_audited(self):
        self.assertRedirects(self.client.post(self.url, self._form()), self.url)
        self.room.refresh_from_db()
        self.assertEqual(self.room.standard, self.standard)
        self.assertEqual(RoomThreshold.objects.filter(classroom=self.room).count(), len(PARAMETER_ORDER))
        self.assertEqual(ThresholdSetting.objects.count(), 0)   # global settings untouched
        self.assertTrue(AuditLog.objects.filter(action='thresholds.saved').exists())

    def test_reset_removes_only_this_rooms_limits(self):
        self.client.post(self.url, self._form())
        self.client.post(self.url, {'action': 'reset', 'room': 'NYA-A101'})
        self.assertEqual(RoomThreshold.objects.filter(classroom=self.room).count(), 0)


class CalibrationTests(TestCase):
    def test_offset_is_reference_minus_measured(self):
        device = Device.objects.create(device_id='esp32-cal')
        cal = SensorCalibration.objects.create(device=device, parameter='temperature',
                                               reference_value=22.0, measured_value=23.5)
        self.assertAlmostEqual(cal.offset, -1.5)


class LogoUploadTests(TestCase):
    def test_valid_png_logo_is_accepted_and_stored(self):
        import io
        import tempfile
        from PIL import Image

        buf = io.BytesIO()
        Image.new('RGB', (20, 20), 'blue').save(buf, format='PNG')
        upload = SimpleUploadedFile('logo.png', buf.getvalue(), content_type='image/png')
        data = {'project_name': 'Campus Monitor', 'organisation': '', 'voice_lang': 'en-US', 'volume': 80,
                'repeat_minutes': 5, 'escalation_minutes': 2, 'recovery_readings': 2, 'theme': 'light'}
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            form = SystemSettingsForm(data, {'logo': upload}, instance=SystemSettings.load())
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            self.assertTrue(SystemSettings.load().logo.name.startswith('branding/'))


class SignInTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('clerk', password='pw-12345', is_staff=True)

    def test_sign_in_page_renders(self):
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Sign in')

    def test_wrong_password_shows_message(self):
        response = self.client.post(reverse('login'), {'username': 'clerk', 'password': 'wrong'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'not correct')

    def test_correct_password_signs_in_and_redirects_to_overview(self):
        response = self.client.post(reverse('login'), {'username': 'clerk', 'password': 'pw-12345'})
        self.assertRedirects(response, reverse('dashboard'))

    def test_sign_out_requires_post(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        self.assertEqual(self.client.post(reverse('logout')).status_code, 302)

    def test_admin_sign_in_uses_the_same_design(self):
        response = self.client.get('/admin/login/')
        self.assertContains(response, 'New accounts are approved by an administrator')


class OverviewTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        self.client.force_login(get_user_model().objects.create_user('overview_staff', password='pw-12345', is_staff=True))
        self.warm = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.good = Classroom.objects.create(code='NYA-B202', name='Lab B202')
        self.empty = Classroom.objects.create(code='NYA-C303', name='Lab C303')
        save_reading(self.warm, {**GOOD, 'temperature': 27.5})
        save_reading(self.good, GOOD)
        self.online = Device.objects.create(device_id='esp-on', classroom=self.good, last_seen=timezone.now())
        self.offline = Device.objects.create(device_id='esp-off', classroom=self.empty,
                                             last_seen=timezone.now() - timedelta(hours=3))

    def test_overview_counts_come_from_the_database(self):
        response = self.client.get(reverse('dashboard'), {'room': 'NYA-A101'})
        overview = response.context['overview']
        self.assertEqual(overview['rooms_total'], 3)
        # The empty room's device has been silent for hours, so it has an open device incident: a warning,
        # not 'no data'. The warm room has an open temperature warning.
        self.assertEqual(overview['status_counts'], {'normal': 1, 'warning': 2, 'critical': 0, 'no_data': 0})
        self.assertEqual(overview['devices_online'], 1)
        self.assertEqual(overview['devices_offline'], 1)
        self.assertEqual(overview['open_incidents'], 2)   # temperature warning + offline device

    def test_open_critical_incident_makes_room_critical(self):
        save_reading(self.good, {**GOOD, 'temperature': 31})
        from .overview import room_rows
        status = {row['room'].code: row['status'] for row in room_rows()}
        self.assertEqual(status['NYA-B202'], 'critical')

    def test_room_without_readings_is_not_shown_as_normal(self):
        from .overview import room_rows
        status = {row['room'].code: row['status'] for row in room_rows()}
        self.assertEqual(status['NYA-C303'], 'no_data')


class EnvironmentPageTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.staff = get_user_model().objects.create_user('staff5', password='pw-12345', is_staff=True)
        self.client.force_login(self.staff)

    def test_unknown_measurement_is_not_found(self):
        self.assertEqual(self.client.get('/environment/unknown/').status_code, 404)

    def test_room_limit_decides_the_status_shown(self):
        RoomThreshold.objects.create(classroom=self.room, parameter='humidity', unit='%', ideal_min=30,
                                     ideal_max=50, acceptable_min=20, acceptable_max=70)
        save_reading(self.room, {**GOOD, 'humidity': 55})   # above this room's ideal maximum of 50
        response = self.client.get(reverse('environment', args=['humidity']))
        self.assertEqual(response.status_code, 200)
        row = response.context['table'][0]
        self.assertEqual(row['status'], 'warning')
        self.assertContains(response, 'Latest value by laboratory')

    def test_laboratories_page_lists_rooms(self):
        response = self.client.get(reverse('laboratories'))
        self.assertContains(response, 'Lab A101')


class SearchAndThemeTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.staff = get_user_model().objects.create_user('staff6', password='pw-12345', is_staff=True)
        save_reading(self.room, {**GOOD, 'temperature': 27.5})
        self.incident = Incident.objects.get()

    def test_staff_search_finds_incidents(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('search'), {'q': self.incident.code})
        self.assertContains(response, self.incident.code)

    def test_public_search_does_not_expose_incidents(self):
        response = self.client.get(reverse('search'), {'q': self.incident.code})
        self.assertEqual(response.status_code, 302)          # anonymous: sent to sign-in, no results
        self.assertIn(reverse('login'), response['Location'])

    def test_theme_setting_is_applied_to_every_page(self):
        settings_row = SystemSettings.load()
        settings_row.theme = 'dark'
        settings_row.save()
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('laboratories')), 'data-theme="dark"')


class EmergencyResponseTests(TestCase):
    def setUp(self):
        self.responsible = ResponsiblePerson.objects.create(name='Ms Uwase', role='teacher', phone='+250700000000')
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101', responsible=self.responsible)
        self.staff = get_user_model().objects.create_user('responder', password='pw-12345', is_staff=True)
        self.client.force_login(self.staff)

    def test_measurement_incident_records_the_responsible_person(self):
        save_reading(self.room, {**GOOD, 'temperature': 27.5})
        self.assertEqual(Incident.objects.get().responsible, self.responsible)

    def test_responsible_person_is_shown_on_laboratories_page(self):
        response = self.client.get(reverse('laboratories'))
        self.assertContains(response, 'Ms Uwase')

    def test_manual_emergency_is_saved_announced_and_attributed(self):
        response = self.client.post(reverse('emergency_new'), {
            'classroom': self.room.pk, 'category': 'fire', 'severity': 'critical',
            'description': 'Smoke near the sockets at the back bench'})
        incident = Incident.objects.get()
        self.assertRedirects(response, reverse('incident_detail', args=[incident.code]))
        self.assertEqual((incident.category, incident.severity, incident.source), ('fire', 'critical', 'manual'))
        self.assertEqual(incident.issued_by, self.staff)
        self.assertEqual(incident.responsible, self.responsible)
        self.assertIsNone(incident.actual_value)          # no measurement: nothing printed as zero
        self.assertTrue(AuditLog.objects.filter(action='emergency.raised', target=incident.code).exists())
        overview_payload = incidents.open_payload(self.room)
        self.assertEqual(overview_payload[0]['category_label'], 'Fire or smoke')
        self.assertIsNone(overview_payload[0]['actual'])

    def test_responding_records_who_and_when(self):
        incident = incidents.raise_manual(self.room, 'manual', 'warning', 'Water on the floor', self.staff)
        self.client.post(reverse('incident_detail', args=[incident.code]), {'action': 'respond'})
        incident.refresh_from_db()
        self.assertEqual(incident.responded_by, self.staff)
        self.assertIsNotNone(incident.responded_at)
        self.assertEqual(incident.status, 'investigating')

    def test_manual_emergency_is_not_closed_by_normal_readings(self):
        incident = incidents.raise_manual(self.room, 'manual', 'warning', 'Water on the floor', self.staff)
        for _ in range(3):
            save_reading(self.room, GOOD)
        incident.refresh_from_db()
        self.assertEqual(incident.status, 'open')

    def test_notification_count_includes_manual_emergencies(self):
        incidents.raise_manual(self.room, 'manual', 'warning', 'Water on the floor', self.staff)
        response = self.client.get(reverse('laboratories'))
        self.assertEqual(response.context['open_incident_count'], 1)


class DeviceConnectionTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.device = Device.objects.create(device_id='esp-lab1', classroom=self.room,
                                            last_seen=timezone.now() - timedelta(hours=1))

    def test_silent_device_opens_an_incident_and_logs_it(self):
        opened = incidents.sync_device(self.device)
        self.assertEqual(opened.category, 'device')
        self.assertEqual(opened.device, self.device)
        self.assertEqual(opened.status, 'open')
        self.assertTrue(DeviceConnectionLog.objects.filter(device=self.device, event='offline').exists())

    def test_device_that_reports_again_closes_its_incident(self):
        incidents.sync_device(self.device)
        self.device.last_seen = timezone.now()
        self.device.save()
        incidents.sync_device(self.device)
        inc = Incident.objects.get(device=self.device)
        self.assertEqual(inc.status, 'resolved')
        self.assertTrue(inc.resolved_automatically)
        self.assertTrue(DeviceConnectionLog.objects.filter(device=self.device, event='reconnected').exists())

    def test_device_never_seen_opens_nothing(self):
        Device.objects.create(device_id='esp-new', classroom=self.room)
        self.assertEqual(Incident.objects.filter(category='device').count(), 0)
        incidents.sync_devices()
        self.assertEqual(Incident.objects.filter(category='device', device__device_id='esp-new').count(), 0)

    def test_heartbeat_stores_network_details_and_logs_changes(self):
        from django.conf import settings as dj_settings
        body = {'classroom': 'NYA-A101', 'temperature': 23, 'humidity': 50, 'light': 500, 'noise': 45,
                'air_quality': 700,
                'device': {'id': 'esp-net', 'fw': '1.2', 'rssi': -61, 'ssid': 'LabNet', 'mac': 'aa:bb:cc:dd:ee:ff',
                           'ip': '192.168.1.50'}}
        url = reverse('api_readings')
        headers = {'HTTP_X_API_KEY': dj_settings.SENSOR_API_KEY}
        self.assertEqual(self.client.post(url, body, content_type='application/json', **headers).status_code, 201)
        device = Device.objects.get(device_id='esp-net')
        self.assertEqual(device.ssid, 'LabNet')
        self.assertEqual(device.mac_address, 'AA:BB:CC:DD:EE:FF')
        self.assertEqual(device.ip_address, '192.168.1.50')
        body['device']['ssid'] = 'OtherNet'
        self.client.post(url, body, content_type='application/json', **headers)
        self.assertTrue(DeviceConnectionLog.objects.filter(device=device, event='wifi_changed').exists())

    def test_check_devices_command_runs(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command('check_devices', stdout=out)
        self.assertIn('Device check complete', out.getvalue())


class ReportDownloadTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.other = Classroom.objects.create(code='NYA-B202', name='Lab B202')
        self.staff = get_user_model().objects.create_user('reporter', password='pw-12345', is_staff=True)
        self.client.force_login(self.staff)
        incidents.raise_manual(self.room, 'fire', 'critical', 'Smoke near the sockets', self.staff)
        save_reading(self.room, GOOD)
        save_reading(self.other, GOOD)
        self.url = reverse('report_downloads')

    def _excel_rows(self, response):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(response.content))
        return list(wb.active.iter_rows(values_only=True))

    def test_excel_incident_report_has_headings_and_data(self):
        response = self.client.get(self.url, {'download': 1, 'report': 'incidents', 'file_format': 'xlsx'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'])
        rows = self._excel_rows(response)
        self.assertEqual(rows[3][0], 'Reference')
        self.assertIn('Fire or smoke', [c for r in rows[4:] for c in r])
        self.assertIsNone(rows[4][10])   # the manual emergency has no measurement: blank, not zero

    def test_room_filter_limits_readings_report(self):
        response = self.client.get(self.url, {'download': 1, 'report': 'readings', 'file_format': 'xlsx',
                                              'room': self.room.pk})
        rows = self._excel_rows(response)
        data_rows = [r for r in rows[4:] if r[1]]
        self.assertEqual(len(data_rows), 1)
        self.assertEqual(data_rows[0][1], 'NYA-A101')

    def test_pdf_report_is_a_pdf_file(self):
        response = self.client.get(self.url, {'download': 1, 'report': 'devices', 'file_format': 'pdf'})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_pdf_incident_report_with_chart(self):
        response = self.client.get(self.url, {'download': 1, 'report': 'incidents', 'file_format': 'pdf'})
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_excel_maintenance_report(self):
        MaintenanceRequest.objects.create(
            classroom=self.room, title='Fume hood inspection', description='Check extraction fan.',
        )
        response = self.client.get(self.url, {
            'download': 1, 'report': 'maintenance', 'file_format': 'xlsx',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'])

    def test_invalid_date_range_is_refused(self):
        response = self.client.get(self.url, {'download': 1, 'report': 'incidents', 'file_format': 'xlsx',
                                              'date_from': '2026-05-10', 'date_to': '2026-05-01'})
        self.assertEqual(response.status_code, 200)   # form error on the page, no file
        self.assertNotIn('spreadsheetml', response.get('Content-Type', ''))

    def test_downloads_are_staff_only(self):
        self.client.logout()
        response = self.client.get(self.url, {'download': 1, 'report': 'incidents', 'file_format': 'xlsx'})
        self.assertEqual(response.status_code, 302)

    def test_devices_page_shows_network_columns(self):
        response = self.client.get(reverse('devices'))
        self.assertContains(response, 'Wi-Fi network')
        self.assertContains(response, 'MAC address')


class SensorRegistrationTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.other = Classroom.objects.create(code='NYA-B202', name='Lab B202')
        self.device = Device.objects.create(device_id='esp-101', classroom=self.room)
        self.staff = get_user_model().objects.create_user('sensoradmin', password='pw-12345', is_staff=True,
                                                          is_superuser=True)
        self.client.force_login(self.staff)

    def _data(self, **changes):
        data = {'sensor_id': 'SHT31-01', 'name': 'Bench humidity', 'sensor_type': 'temp_humidity',
                'classroom': self.room.pk, 'device': self.device.pk, 'status': 'active',
                'manufacturer': 'Sensirion', 'model_number': 'SHT31', 'unit': '%RH',
                'min_limit': 0, 'max_limit': 100, 'warning_threshold': '', 'critical_threshold': '',
                'calibration_info': '', 'installed_on': '', 'description': ''}
        data.update(changes)
        return data

    def test_sensor_is_saved_to_its_room(self):
        response = self.client.post(reverse('admin:monitor_sensor_add'), self._data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Sensor.objects.get().classroom, self.room)

    def test_minimum_must_be_below_maximum(self):
        response = self.client.post(reverse('admin:monitor_sensor_add'), self._data(min_limit=50, max_limit=10))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Sensor.objects.exists())

    def test_device_from_another_room_is_refused(self):
        foreign = Device.objects.create(device_id='esp-202', classroom=self.other)
        response = self.client.post(reverse('admin:monitor_sensor_add'), self._data(device=foreign.pk))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Sensor.objects.exists())

    def test_room_page_lists_its_sensors_and_laboratories_count_them(self):
        Sensor.objects.create(sensor_id='LUX-01', name='Light', sensor_type='light', classroom=self.room)
        response = self.client.get(reverse('admin:monitor_classroom_change', args=[self.room.pk]))
        self.assertContains(response, 'LUX-01')
        labs = self.client.get(reverse('laboratories'))
        self.assertContains(labs, '1 active of 1')


class RoomAccountWorkflowTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='LAB-101', name='Chemistry laboratory', department='Chemistry')
        self.other = Classroom.objects.create(code='LAB-202', name='Physics laboratory')
        self.room_user = get_user_model().objects.create_user('chem-room', password='Room-login-2468')
        self.account = RoomAccount.objects.create(classroom=self.room, user=self.room_user)
        self.admin = get_user_model().objects.create_user('lab-admin', password='Admin-login-2468', is_staff=True)

    def test_room_login_is_restricted_to_its_own_portal(self):
        self.client.force_login(self.room_user)
        portal = self.client.get(reverse('room_dashboard'))
        self.assertEqual(portal.status_code, 200)
        self.assertContains(portal, 'Chemistry laboratory')
        self.assertNotContains(portal, 'Physics laboratory')
        self.assertRedirects(self.client.get(reverse('dashboard')), reverse('room_dashboard'))
        self.assertRedirects(self.client.get(reverse('api_latest')), reverse('room_dashboard'))

    def test_room_can_report_problem_and_update_status(self):
        self.client.force_login(self.room_user)
        response = self.client.post(reverse('room_incident_report'), {
            'category': 'fire', 'severity': 'critical', 'description': 'Smoke near the fume hood',
        })
        self.assertRedirects(response, reverse('room_dashboard'))
        incident = Incident.objects.get()
        self.assertEqual(incident.classroom, self.room)
        self.assertEqual(incident.issued_by, self.room_user)
        self.assertTrue(RoomActivity.objects.filter(classroom=self.room, activity_type='incident').exists())

        self.client.post(reverse('room_status_update'), {'status': 'warning', 'note': 'Ventilation needs review'})
        self.room.refresh_from_db()
        self.assertEqual(self.room.management_status, 'warning')
        self.assertEqual(RoomActivity.objects.filter(classroom=self.room, activity_type='status').count(), 1)

    def test_room_maintenance_request_is_assigned_to_its_room(self):
        self.client.force_login(self.room_user)
        response = self.client.post(reverse('room_maintenance_request'), {
            'title': 'Fume hood inspection', 'description': 'Extraction fan is noisy.',
            'priority': 'high', 'due_date': '', 'maintenance_type': 'equipment',
        })
        self.assertRedirects(response, reverse('room_dashboard'))
        request = MaintenanceRequest.objects.get()
        self.assertEqual(request.classroom, self.room)
        self.assertEqual(request.requested_by, self.room_user)

    def test_administrator_can_create_room_login_with_hashed_password(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('room_account_create'), {
            'code': 'LAB-303', 'name': 'Microbiology laboratory', 'department': 'Biology',
            'building': 'Science block', 'capacity': 24, 'description': '',
            'responsible_name': '', 'responsible_email': '',
            'username': 'micro-room', 'password': 'Violet-Cellar-92!Stone',
            'account_active': 'on',
        })
        self.assertRedirects(response, reverse('room_management'))
        account = RoomAccount.objects.get(classroom__code='LAB-303')
        self.assertTrue(account.user.check_password('Violet-Cellar-92!Stone'))
        self.assertNotEqual(account.user.password, 'Violet-Cellar-92!Stone')

    def test_admin_incident_stream_includes_room_incidents(self):
        incidents.raise_manual(self.room, 'fire', 'critical', 'Smoke detected', self.room_user)
        self.client.force_login(self.admin)
        response = self.client.get(reverse('api_incidents_stream'))
        first_event = next(iter(response.streaming_content))
        self.assertIn(b'event: snapshot', first_event)
        self.assertIn(b'LAB-101', first_event)

