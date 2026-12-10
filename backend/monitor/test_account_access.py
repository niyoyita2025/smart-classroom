"""Access rules, room isolation, client live data, attachments, maintenance decisions and account pages."""
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import (AuditLog, Classroom, Incident, MaintenanceRequest, RoomAccount, RoomActivity,
                     SensorReading, UserProfile)
from .services import save_reading

GOOD = {'temperature': 23, 'humidity': 50, 'light': 500, 'noise': 45, 'air_quality': 700}
BAD = {'temperature': 31, 'humidity': 75, 'light': 120, 'noise': 78, 'air_quality': 1800}
PASSWORD = 'pw-12345'
MEDIA = tempfile.mkdtemp(prefix='smartclassroom-test-media-')


def make_user(username, **extra):
    return get_user_model().objects.create_user(username, password=PASSWORD, **extra)


@override_settings(MEDIA_ROOT=MEDIA)
class AccessControlTests(TestCase):
    """Only administrators see the rooms; room clients see only their own room."""

    def setUp(self):
        self.room_a = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.room_b = Classroom.objects.create(code='NYA-B202', name='Lab B202')
        self.staff = make_user('admin_one', is_staff=True)
        self.client_a = make_user('room_a_client')
        self.client_b = make_user('room_b_client')
        RoomAccount.objects.create(classroom=self.room_a, user=self.client_a)
        RoomAccount.objects.create(classroom=self.room_b, user=self.client_b)
        save_reading(self.room_a, GOOD)
        save_reading(self.room_b, BAD)

    def test_anonymous_visitors_are_sent_to_sign_in(self):
        for url in ['/history/', '/alerts/', '/reports/', '/devices/', '/laboratories/',
                    '/environment/humidity/', '/search/?q=NYA', '/settings/', '/room/', '/account/profile/']:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn(reverse('login'), response['Location'], url)

    def test_anonymous_api_reads_are_refused_as_json(self):
        for url in ['/api/devices/']:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403, url)
            self.assertIn('administrator login required', response.json()['error'])

    def test_dashboard_and_live_reads_are_public_but_controls_are_not(self):
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/api/latest/?classroom=NYA-A101').status_code, 200)
        self.assertEqual(self.client.get('/api/classrooms/').status_code, 200)
        self.assertEqual(self.client.get('/api/readings/?classroom=NYA-A101').status_code, 200)
        response = self.client.post('/api/control/', {'classroom': 'NYA-A101', 'actuator': 'fan', 'mode': 'on'})
        self.assertEqual(response.status_code, 403)

    def test_device_posts_still_need_only_the_api_key(self):
        response = self.client.post('/api/readings/', {'x': 1}, content_type='application/json')
        self.assertEqual(response.status_code, 401)

    def test_room_client_cannot_open_administrator_pages(self):
        self.client.force_login(self.client_a)
        for url in ['/laboratories/', '/reports/', '/history/', '/api/latest/?classroom=NYA-B202']:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertEqual(response['Location'], reverse('room_dashboard'), url)

    def test_administrator_can_open_the_pages(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get('/laboratories/').status_code, 200)
        self.assertEqual(self.client.get('/reports/').status_code, 200)
        self.assertEqual(self.client.get('/api/latest/?classroom=NYA-B202').status_code, 200)

    def test_administrator_dashboard_counts_active_and_offline_rooms(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('dashboard'))
        overview = response.context['overview']
        self.assertEqual(overview['rooms_total'], 2)
        self.assertEqual(overview['rooms_active'] + overview['rooms_offline'], 2)
        self.assertContains(response, 'Active rooms')
        self.assertContains(response, 'Offline rooms')
        self.assertContains(response, 'EMERGENCY ALERT')           # the banner exists for administrators
        self.assertContains(response, 'Edit / account')            # room table actions


@override_settings(MEDIA_ROOT=MEDIA)
class RoomClientIsolationTests(TestCase):
    def setUp(self):
        self.room_a = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.room_b = Classroom.objects.create(code='NYA-B202', name='Lab B202')
        self.client_a = make_user('room_a_client')
        self.client_b = make_user('room_b_client')
        RoomAccount.objects.create(classroom=self.room_a, user=self.client_a)
        RoomAccount.objects.create(classroom=self.room_b, user=self.client_b)
        save_reading(self.room_a, GOOD)
        save_reading(self.room_b, GOOD)                 # room B's critical state comes from its own incident below
        RoomActivity.objects.create(classroom=self.room_b, activity_type='note', message='Secret from room B')
        Incident.objects.create(classroom=self.room_b, category='temperature', severity='critical',
                                problem='Room B overheating', detected_at=self.room_b.created_at,
                                last_seen_at=self.room_b.created_at)

    def test_state_contains_only_the_clients_own_room(self):
        self.client.force_login(self.client_a)
        state = self.client.get(reverse('room_state')).json()
        self.assertEqual(state['room']['code'], 'NYA-A101')
        self.assertEqual(state['status'], 'normal')
        self.assertEqual(state['open_incidents'], [])
        self.assertEqual(state['activities'], [])
        self.assertNotIn('NYA-B202', str(state))
        self.assertNotIn('Room B overheating', str(state))

    def test_room_b_client_sees_room_b(self):
        self.client.force_login(self.client_b)
        state = self.client.get(reverse('room_state')).json()
        self.assertEqual(state['room']['code'], 'NYA-B202')
        self.assertEqual(state['status'], 'critical')
        self.assertEqual(state['open_incidents'][0]['problem'], 'Room B overheating')

    def test_dashboard_page_is_scoped_to_the_room(self):
        self.client.force_login(self.client_a)
        response = self.client.get(reverse('room_dashboard'))
        self.assertContains(response, 'NYA-A101')
        self.assertNotContains(response, 'NYA-B202')
        self.assertNotContains(response, 'Room B overheating')

    def test_state_updates_when_a_new_reading_arrives(self):
        self.client.force_login(self.client_a)
        before = self.client.get(reverse('room_state')).json()
        save_reading(self.room_a, {**GOOD, 'temperature': 27.5})
        after = self.client.get(reverse('room_state')).json()
        self.assertEqual(before['latest']['temperature'], 23)
        self.assertEqual(after['latest']['temperature'], 27.5)
        self.assertEqual(len(after['recent_readings']), len(before['recent_readings']) + 1)

    def test_state_needs_a_room_account(self):
        self.client.force_login(make_user('plain_user'))
        response = self.client.get(reverse('room_state'))
        self.assertEqual(response.status_code, 403)

    def test_state_for_anonymous_visitors_redirects_to_sign_in(self):
        response = self.client.get(reverse('room_state'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response['Location'])

    def test_disabled_room_account_gets_no_state(self):
        RoomAccount.objects.filter(user=self.client_a).update(active=False)
        self.client.force_login(self.client_a)
        self.assertEqual(self.client.get(reverse('room_state')).status_code, 403)

    def test_room_report_counts_only_this_room(self):
        self.client.force_login(self.client_b)
        report = self.client.get(reverse('room_dashboard')).context['report']
        self.assertEqual(report['readings'], 1)
        self.assertEqual(report['incidents_critical'], 1)
        self.client.force_login(self.client_a)
        report = self.client.get(reverse('room_dashboard')).context['report']
        self.assertEqual(report['readings'], 1)
        self.assertEqual(report['incidents_critical'], 0)


@override_settings(MEDIA_ROOT=MEDIA)
class AttachmentAndMaintenanceTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.user = make_user('room_a_client')
        RoomAccount.objects.create(classroom=self.room, user=self.user)
        self.staff = make_user('admin_two', is_staff=True)
        self.client.force_login(self.user)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def incident_form(self, **extra):
        return {'category': 'other', 'severity': 'critical', 'description': 'Gas smell near the sink', **extra}

    def test_incident_with_a_photo_is_saved_to_the_room(self):
        photo = SimpleUploadedFile('smell.png', b'\x89PNG\r\n\x1a\nfake', content_type='image/png')
        self.client.post(reverse('room_incident_report'), self.incident_form(attachment=photo))
        incident = Incident.objects.get()
        self.assertEqual(incident.classroom, self.room)
        self.assertTrue(incident.attachment.name.endswith('.png'))
        self.assertEqual(incident.code, f'INC-{incident.pk:06d}')

    def test_incident_rejects_an_executable(self):
        bad = SimpleUploadedFile('virus.exe', b'MZ', content_type='application/octet-stream')
        self.client.post(reverse('room_incident_report'), self.incident_form(attachment=bad))
        self.assertFalse(Incident.objects.exists())

    def test_incident_rejects_a_file_over_5_mb(self):
        big = SimpleUploadedFile('big.png', b'0' * (5 * 1024 * 1024 + 1), content_type='image/png')
        self.client.post(reverse('room_incident_report'), self.incident_form(attachment=big))
        self.assertFalse(Incident.objects.exists())

    def test_maintenance_request_keeps_its_type(self):
        self.client.post(reverse('room_maintenance_request'), {
            'title': 'Fan not spinning', 'description': 'The ceiling fan stopped.', 'priority': 'high',
            'maintenance_type': 'electrical'})
        task = MaintenanceRequest.objects.get()
        self.assertEqual(task.maintenance_type, 'electrical')
        self.assertEqual(task.get_maintenance_type_display(), 'Electrical repair')

    def test_administrator_must_give_a_reason_to_reject(self):
        task = MaintenanceRequest.objects.create(classroom=self.room, title='Sink', description='Leaks')
        self.client.force_login(self.staff)
        self.client.post(reverse('maintenance_update', args=[task.pk]),
                         {'status': 'rejected', 'assigned_to': '', 'resolution': ''})
        task.refresh_from_db()
        self.assertEqual(task.status, 'pending')
        self.client.post(reverse('maintenance_update', args=[task.pk]),
                         {'status': 'rejected', 'assigned_to': '', 'resolution': 'Duplicate of an open request'})
        task.refresh_from_db()
        self.assertEqual(task.status, 'rejected')
        self.assertEqual(task.get_status_display(), 'Rejected')

    def test_spec_status_names_are_used(self):
        self.assertEqual(dict(MaintenanceRequest.STATUSES)['assigned'], 'Approved')
        self.assertEqual(dict(Incident.STATUS)['open'], 'Pending')
        self.assertEqual(dict(Incident.STATUS)['investigating'], 'In progress')
        self.assertIn('equipment', dict(Incident.CATEGORIES))
        self.assertIn('electrical', dict(Incident.CATEGORIES))
        self.assertIn('management', dict(Incident.CATEGORIES))


@override_settings(MEDIA_ROOT=MEDIA)
class AccountPageTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-A101', name='Lab A101')
        self.user = make_user('room_a_client')
        RoomAccount.objects.create(classroom=self.room, user=self.user)

    def test_room_client_can_open_profile_and_settings(self):
        self.client.force_login(self.user)
        profile = self.client.get(reverse('account_profile'))
        self.assertEqual(profile.status_code, 200)
        self.assertContains(profile, 'Room Client')
        self.assertContains(profile, 'NYA-A101')
        self.assertEqual(self.client.get(reverse('account_settings')).status_code, 200)
        self.assertEqual(self.client.get(reverse('account_password')).status_code, 200)

    def test_profile_details_are_saved_and_audited(self):
        self.client.force_login(self.user)
        self.client.post(reverse('account_profile'), {
            'first_name': 'Aline', 'last_name': 'Mukamana', 'email': 'aline@example.com', 'phone': '+250 788 000 000'})
        self.user.refresh_from_db()
        self.assertEqual(self.user.get_full_name(), 'Aline Mukamana')
        self.assertEqual(self.user.email, 'aline@example.com')
        self.assertEqual(UserProfile.for_user(self.user).phone, '+250 788 000 000')
        self.assertTrue(AuditLog.objects.filter(action='account.profile.updated').exists())

    def test_password_change_keeps_the_session_signed_in(self):
        self.client.force_login(self.user)
        self.client.post(reverse('account_password'), {
            'old_password': PASSWORD, 'new_password1': 'a-much-newer-pass-99', 'new_password2': 'a-much-newer-pass-99'})
        self.assertEqual(self.client.get(reverse('account_profile')).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('a-much-newer-pass-99'))

    def test_settings_are_saved_and_used_by_the_dashboard(self):
        self.client.force_login(self.user)
        self.client.post(reverse('account_settings'), {
            'refresh_seconds': 10, 'browser_alerts': 'on', 'email_alerts': 'on'})
        profile = UserProfile.for_user(self.user)
        self.assertEqual(profile.refresh_seconds, 10)
        self.assertFalse(profile.sound_alerts)                   # unticked boxes are saved as off
        self.assertTrue(profile.email_alerts)
        response = self.client.get(reverse('room_dashboard'))
        self.assertEqual(response.context['refresh_seconds'], 10)

    def test_refresh_rate_must_be_sensible(self):
        self.client.force_login(self.user)
        self.client.post(reverse('account_settings'), {'refresh_seconds': 1})
        self.assertEqual(UserProfile.for_user(self.user).refresh_seconds, 5)

    def test_account_pages_need_sign_in(self):
        for name in ['account_profile', 'account_settings', 'account_password']:
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302, name)
            self.assertIn(reverse('login'), response['Location'], name)

    def test_admin_nav_has_my_account_and_system_settings(self):
        admin = make_user('admin_three', is_staff=True)
        self.client.force_login(admin)
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, 'System settings')
        self.assertContains(response, 'My account')
        self.assertContains(response, reverse('account_profile'))
