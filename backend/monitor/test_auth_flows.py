from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import AccessRequest

TOKEN = 'test-setup-token-123'


class LoginLinksTests(TestCase):
    @override_settings(SETUP_TOKEN=TOKEN)
    def test_login_shows_all_three_links_while_no_superuser(self):
        response = self.client.get(reverse('login'))
        self.assertContains(response, 'Forgot password?')
        self.assertContains(response, 'Create account')
        self.assertContains(response, 'Create superuser')

    @override_settings(SETUP_TOKEN='')
    def test_superuser_link_hidden_when_setup_token_not_configured(self):
        response = self.client.get(reverse('login'))
        self.assertNotContains(response, 'Create superuser')
        self.assertContains(response, 'Forgot password?')

    @override_settings(SETUP_TOKEN=TOKEN)
    def test_superuser_link_hidden_once_an_admin_exists(self):
        get_user_model().objects.create_superuser('admin', 'admin@example.com', 'a-strong-pass-9731')
        response = self.client.get(reverse('login'))
        self.assertNotContains(response, 'Create superuser')


class RequestAccessTests(TestCase):
    def test_request_is_saved_as_pending(self):
        response = self.client.post(reverse('request_access'), {
            'full_name': 'Test Person', 'email': 'person@example.com',
            'role': 'lecturer', 'reason': 'Teaching Year 3',
        })
        self.assertContains(response, 'Thank you')
        request = AccessRequest.objects.get()
        self.assertEqual(request.status, 'pending')
        self.assertEqual(request.email, 'person@example.com')

    def test_invalid_email_is_rejected(self):
        self.client.post(reverse('request_access'), {
            'full_name': 'Test Person', 'email': 'not-an-email', 'role': 'staff',
        })
        self.assertFalse(AccessRequest.objects.exists())


@override_settings(SETUP_TOKEN=TOKEN)
class SuperuserSetupTests(TestCase):
    def payload(self, **overrides):
        data = {
            'setup_token': TOKEN, 'username': 'chief', 'email': 'chief@example.com',
            'password': 'Very-strong-pass-2026', 'password_confirm': 'Very-strong-pass-2026',
        }
        data.update(overrides)
        return data

    def test_creates_superuser_with_correct_token(self):
        response = self.client.post(reverse('create_superuser'), self.payload())
        self.assertContains(response, 'The administrator account was created')
        user = get_user_model().objects.get(username='chief')
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.check_password('Very-strong-pass-2026'))

    def test_wrong_token_creates_nothing(self):
        response = self.client.post(reverse('create_superuser'), self.payload(setup_token='wrong'))
        self.assertContains(response, 'The setup token is not correct.')
        self.assertFalse(get_user_model().objects.filter(username='chief').exists())

    def test_page_switches_off_after_first_superuser(self):
        self.client.post(reverse('create_superuser'), self.payload())
        response = self.client.get(reverse('create_superuser'))
        self.assertEqual(response.status_code, 404)

    @override_settings(SETUP_TOKEN='')
    def test_page_is_404_without_configured_token(self):
        response = self.client.get(reverse('create_superuser'))
        self.assertEqual(response.status_code, 404)


class PasswordResetTests(TestCase):
    def test_reset_email_is_sent_to_existing_user(self):
        get_user_model().objects.create_user('teacher', 'teacher@example.com', 'old-pass-12345')
        response = self.client.post(reverse('password_reset'), {'email': 'teacher@example.com'})
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('/reset/', mail.outbox[0].body)

    def test_unknown_email_gives_same_response_and_no_mail(self):
        response = self.client.post(reverse('password_reset'), {'email': 'nobody@example.com'})
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 0)
