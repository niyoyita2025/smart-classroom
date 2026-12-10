"""Alarm sound: the placeholder file ships with the app and the administrator pages loop it for critical incidents."""
import os
import wave

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse

from .models import Classroom, RoomAccount

PASSWORD = 'pw-12345'


class AlarmSoundFileTests(TestCase):
    def test_placeholder_siren_is_shipped_with_the_app(self):
        path = finders.find('monitor/sounds/alarm.wav')
        self.assertIsNotNone(path)
        self.assertGreater(os.path.getsize(path), 10_000)

    def test_placeholder_siren_is_a_valid_wave_file(self):
        path = finders.find('monitor/sounds/alarm.wav')
        with wave.open(path, 'rb') as wav:
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertGreater(wav.getnframes(), 0)


class AdministratorAlarmLoopTests(TestCase):
    """The administrator page loops the alarm while a critical incident is open."""

    def setUp(self):
        self.staff = get_user_model().objects.create_user('alarm_admin', password=PASSWORD, is_staff=True)
        self.client.force_login(self.staff)

    def test_dashboard_loads_the_alarm_sources_in_order(self):
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ALARM_SOURCES')
        html = response.content.decode()
        self.assertIn('monitor/sounds/alarm.mp3', html)
        self.assertIn('monitor/sounds/alarm.wav', html)
        self.assertLess(html.index('monitor/sounds/alarm.mp3'), html.index('monitor/sounds/alarm.wav'))

    def test_alarm_loop_controls_are_on_the_banner(self):
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, 'id="emergency-banner"')
        self.assertContains(response, 'id="banner-silence"')
        self.assertContains(response, 'syncCriticalAlarm(Boolean(bannerIncident))')
        self.assertContains(response, "if (highest === 'critical') silenced = false;")

    def test_room_clients_do_not_get_the_administrator_alarm_script(self):
        room = Classroom.objects.create(code='NYA-C303', name='Lab C303')
        user = get_user_model().objects.create_user('alarm_room_client', password=PASSWORD)
        RoomAccount.objects.create(classroom=room, user=user)
        self.client.force_login(user)
        response = self.client.get(reverse('room_dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'ALARM_SOURCES')
