"""Dashboard design: the 7-day room performance series and the client sensor trend tabs and camera card."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Classroom, Incident, RoomAccount
from .overview import performance_week

PASSWORD = 'pw-12345'


class PerformanceWeekTests(TestCase):
    def setUp(self):
        self.room_a = Classroom.objects.create(code='NYA-P101', name='Lab P101')
        self.room_b = Classroom.objects.create(code='NYA-P202', name='Lab P202')
        self.room_c = Classroom.objects.create(code='NYA-P303', name='Lab P303')

    def test_series_has_seven_days_oldest_first(self):
        series = performance_week()
        self.assertEqual(len(series), 7)
        today = timezone.localdate()
        self.assertEqual(series[-1]['day'], today.strftime('%a'))

    def test_each_day_counts_every_room_once(self):
        for day in performance_week():
            self.assertEqual(day['normal'] + day['warning'] + day['critical'], 3, day)

    def test_todays_incidents_are_counted_by_room(self):
        now = timezone.now()
        Incident.objects.create(classroom=self.room_a, category='temperature', severity='critical',
                                problem='Overheating', detected_at=now, last_seen_at=now)
        Incident.objects.create(classroom=self.room_b, category='humidity', severity='warning',
                                problem='Humidity high', detected_at=now, last_seen_at=now)
        today = performance_week()[-1]
        self.assertEqual(today['critical'], 1)
        self.assertEqual(today['warning'], 1)
        self.assertEqual(today['normal'], 1)

    def test_room_with_critical_and_warning_counts_as_critical_only(self):
        now = timezone.now()
        Incident.objects.create(classroom=self.room_a, category='temperature', severity='warning',
                                problem='Warm', detected_at=now, last_seen_at=now)
        Incident.objects.create(classroom=self.room_a, category='temperature', severity='critical',
                                problem='Overheating', detected_at=now, last_seen_at=now)
        today = performance_week()[-1]
        self.assertEqual(today['critical'], 1)
        self.assertEqual(today['warning'], 0)

    def test_old_incidents_fall_outside_the_week(self):
        old = timezone.now() - timedelta(days=30)
        Incident.objects.create(classroom=self.room_a, category='temperature', severity='critical',
                                problem='Old', detected_at=old, last_seen_at=old)
        self.assertEqual(sum(day['critical'] for day in performance_week()), 0)


class DashboardDesignTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user('design_admin', password=PASSWORD, is_staff=True)
        self.room = Classroom.objects.create(code='NYA-D404', name='Lab D404')
        self.client_user = get_user_model().objects.create_user('design_client', password=PASSWORD)
        RoomAccount.objects.create(classroom=self.room, user=self.client_user)

    def test_admin_dashboard_has_the_performance_chart(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="performance-chart"')
        self.assertContains(response, 'id="performance-data"')
        self.assertEqual(len(response.context['overview']['performance']), 7)

    def test_client_dashboard_has_sensor_tabs_and_camera_card(self):
        self.client.force_login(self.client_user)
        response = self.client.get(reverse('room_dashboard'))
        self.assertEqual(response.status_code, 200)
        for metric in ('temperature', 'humidity', 'air_quality'):
            self.assertContains(response, f'data-metric="{metric}"')
        self.assertContains(response, 'class="card overflow-hidden mt-3 client-camera"')
        self.assertContains(response, 'No camera is connected to this room')
