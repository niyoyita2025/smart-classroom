from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase

from .models import Classroom, Incident, SystemSettings, UserProfile
from .services import save_reading

GOOD = {'temperature': 22, 'humidity': 50, 'light': 500, 'noise': 40, 'air_quality': 800}


def make_user(username, email, staff=True, email_alerts=True):
    user = get_user_model().objects.create_user(username, email=email, password='x-test-pass-4', is_staff=staff)
    UserProfile.objects.update_or_create(user=user, defaults={'email_alerts': email_alerts})
    return user


class EmailAlertTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='TST-01', name='Test room')
        SystemSettings.load()
        self.admin = make_user('admin1', 'admin@example.com')

    def reading(self, **changes):
        return save_reading(self.room, {**GOOD, **changes})[0]

    def test_only_staff_with_email_alerts_on_get_mail(self):
        make_user('no_switch', 'off@example.com', email_alerts=False)
        make_user('not_staff', 'user@example.com', staff=False)
        make_user('no_email', '', email_alerts=True)
        self.reading(temperature=27.5)
        self.assertEqual(mail.outbox[0].to, ['admin@example.com'])

    def test_no_mail_when_nobody_is_subscribed(self):
        self.admin.profile.email_alerts = False
        self.admin.profile.save()
        self.reading(temperature=27.5)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(Incident.objects.count(), 1)

    def test_warning_opens_one_email_and_continuing_warning_sends_no_more(self):
        self.reading(temperature=27.5)
        self.reading(temperature=27.8)
        self.reading(temperature=27.6)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Warning', mail.outbox[0].subject)
        self.assertIn('Temperature is slightly high', mail.outbox[0].body)

    def test_escalation_sends_a_critical_email(self):
        self.reading(temperature=27.5)
        self.reading(temperature=31)
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('Critical', mail.outbox[1].subject)
        self.assertIn('escalated to critical', mail.outbox[1].body)

    def test_normal_readings_send_nothing(self):
        self.reading()
        self.reading()
        self.assertEqual(len(mail.outbox), 0)

    def test_mail_failure_does_not_stop_the_reading_being_saved(self):
        with mock.patch('monitor.notify.send_mail', side_effect=OSError('mail server down')):
            reading = self.reading(temperature=27.5)
        self.assertIsNotNone(reading.pk)
        self.assertEqual(Incident.objects.count(), 1)
