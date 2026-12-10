import json

from django.test import TestCase, override_settings

from .models import Classroom
from .services import save_reading

GOOD = {'temperature': 23, 'humidity': 50, 'light': 500, 'noise': 45, 'air_quality': 700}


class RoomOverviewTests(TestCase):
    def setUp(self):
        self.room = Classroom.objects.create(code='NYA-LAB1', name='Computer Laboratory 1')
        save_reading(self.room, GOOD)

    def test_room_page_is_public_and_shows_the_room(self):
        response = self.client.get('/rooms/NYA-LAB1/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Computer Laboratory 1')
        self.assertContains(response, 'Room status:')

    def test_latest_reading_is_shown(self):
        response = self.client.get('/rooms/NYA-LAB1/')
        self.assertContains(response, '23.0 °C')
        self.assertContains(response, '50 %')

    def test_unknown_room_is_not_found(self):
        self.assertEqual(self.client.get('/rooms/NOPE/').status_code, 404)

    def test_room_without_readings_still_renders(self):
        Classroom.objects.create(code='NYA-EMPTY', name='Empty room')
        response = self.client.get('/rooms/NYA-EMPTY/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Waiting for the first reading')


@override_settings(SENSOR_API_KEY='test-key')
class NewDeviceRoomTests(TestCase):
    def post(self, code):
        payload = {'classroom': code, 'temperature': 23, 'humidity': 50, 'light': 500,
                   'noise': 45, 'air_quality': 700, 'device_id': 'ARD-NEW-01'}
        return self.client.post('/api/readings/', json.dumps(payload), content_type='application/json',
                                HTTP_X_API_KEY='test-key')

    def test_new_device_room_is_selected_and_announced(self):
        Classroom.objects.create(code='NYA-OLD', name='Old room')
        self.assertEqual(self.post('NYA-NEW').status_code, 201)
        response = self.client.get('/')
        self.assertEqual(response.context['classroom'].code, 'NYA-NEW')
        self.assertContains(response, 'New device connected:')
