"""Sign-in helpers: login page links, account requests, the one-time superuser setup page and the email-code password reset."""
import hmac
import secrets
from datetime import datetime, timedelta

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth import views as auth_views
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import AccessRequest, AuditLog

RESET_SESSION_KEY = 'password_reset'
RESET_EMAIL_KEY = 'password_reset_email'
RESET_CODE_MINUTES = 10
RESET_MAX_ATTEMPTS = 5


def setup_available():
    """The superuser page works only while a setup token is configured and no superuser exists yet."""
    return bool(settings.SETUP_TOKEN) and not get_user_model().objects.filter(is_superuser=True).exists()


class LoginPageView(auth_views.LoginView):
    template_name = 'monitor/login.html'
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['setup_available'] = setup_available()
        return context


class AccessRequestForm(forms.ModelForm):
    class Meta:
        model = AccessRequest
        fields = ['full_name', 'email', 'role', 'reason']
        widgets = {'reason': forms.Textarea(attrs={'rows': 3})}


def request_access(request):
    if request.method == 'POST':
        form = AccessRequestForm(request.POST)
        if form.is_valid():
            form.save()
            return render(request, 'monitor/request_access.html', {'submitted': True})
    else:
        form = AccessRequestForm()
    return render(request, 'monitor/request_access.html', {'form': form})


class SuperuserSetupForm(forms.Form):
    setup_token = forms.CharField(label='Setup token', widget=forms.PasswordInput)
    username = forms.CharField(max_length=150)
    email = forms.EmailField(required=False)
    password = forms.CharField(label='Password', widget=forms.PasswordInput)
    password_confirm = forms.CharField(label='Confirm password', widget=forms.PasswordInput)

    def clean(self):
        cleaned = super().clean()
        token = cleaned.get('setup_token', '')
        if not hmac.compare_digest(token.encode(), settings.SETUP_TOKEN.encode()):
            raise ValidationError('The setup token is not correct.')
        password = cleaned.get('password')
        if password and password != cleaned.get('password_confirm'):
            raise ValidationError('The two passwords do not match.')
        if password:
            candidate = get_user_model()(username=cleaned.get('username', ''), email=cleaned.get('email', ''))
            try:
                validate_password(password, user=candidate)
            except ValidationError as exc:
                raise ValidationError(exc.messages)
        return cleaned


def create_superuser(request):
    if not setup_available():
        raise Http404('Not available.')
    done = False
    if request.method == 'POST':
        form = SuperuserSetupForm(request.POST)
        if form.is_valid():
            get_user_model().objects.create_superuser(
                username=form.cleaned_data['username'],
                email=form.cleaned_data['email'],
                password=form.cleaned_data['password'],
            )
            done = True
            form = None
    else:
        form = SuperuserSetupForm()
    return render(request, 'monitor/create_superuser.html', {'form': form, 'done': done})


# ---- Forgot password: email code, then a new password ----


class ResetEmailForm(forms.Form):
    email = forms.EmailField(
        label='Gmail or email address',
        widget=forms.EmailInput(attrs={'class': 'form-control form-control-lg', 'autocomplete': 'email', 'autofocus': True}),
    )


class ResetCodeForm(forms.Form):
    code = forms.CharField(
        label='6-digit code', min_length=6, max_length=6,
        widget=forms.TextInput(attrs={
            'class': 'form-control form-control-lg text-center', 'inputmode': 'numeric',
            'autocomplete': 'one-time-code', 'autofocus': True,
        }),
    )


class SetNewPasswordForm(forms.Form):
    password = forms.CharField(
        label='New password',
        widget=forms.PasswordInput(attrs={'class': 'form-control form-control-lg', 'autocomplete': 'new-password', 'autofocus': True}),
    )
    password_confirm = forms.CharField(
        label='Confirm new password',
        widget=forms.PasswordInput(attrs={'class': 'form-control form-control-lg', 'autocomplete': 'new-password'}),
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get('password')
        if password and password != cleaned.get('password_confirm'):
            raise ValidationError('The two passwords do not match.')
        if password:
            try:
                validate_password(password, user=self.user)
            except ValidationError as exc:
                raise ValidationError(exc.messages)
        return cleaned


def _reset_code_hash(user_id, code):
    return salted_hmac('monitor.password-reset', f'{user_id}:{code}').hexdigest()


def forgot_password(request):
    """Step 1: the user gives an email. A 6-digit code is sent if an active account uses it."""
    form = ResetEmailForm(request.POST or None)
    error = None
    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email'].strip()
        user = get_user_model().objects.filter(email__iexact=email, is_active=True).first()
        request.session[RESET_EMAIL_KEY] = email
        request.session.pop(RESET_SESSION_KEY, None)
        if user:
            code = f'{secrets.randbelow(900000) + 100000}'
            try:
                send_mail(
                    subject='Your password reset code',
                    message=(f'Hello {user.get_username()},\n\n'
                             f'Your password reset code is: {code}\n\n'
                             f'It expires in {RESET_CODE_MINUTES} minutes. If you did not ask for it, you can ignore this email.'),
                    from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None),
                    recipient_list=[user.email],
                    fail_silently=False,
                )
            except Exception:
                error = 'The code could not be sent right now. Please try again in a few minutes.'
            else:
                request.session[RESET_SESSION_KEY] = {
                    'uid': user.pk,
                    'hash': _reset_code_hash(user.pk, code),
                    'expires': (timezone.now() + timedelta(minutes=RESET_CODE_MINUTES)).isoformat(),
                    'attempts': 0,
                    'verified': False,
                }
        if not error:
            return redirect('password_reset_code')
    return render(request, 'monitor/password_reset_email.html', {'form': form, 'error': error})


def reset_code(request):
    """Step 2: the user types the code that was emailed to them."""
    state = request.session.get(RESET_SESSION_KEY)
    email = request.session.get(RESET_EMAIL_KEY, '')
    form = ResetCodeForm(request.POST or None)
    error = None
    if request.method == 'POST' and state and form.is_valid():
        if timezone.now() > datetime.fromisoformat(state['expires']):
            request.session.pop(RESET_SESSION_KEY, None)
            state = None
            error = 'This code has expired. Request a new one.'
        elif state['attempts'] >= RESET_MAX_ATTEMPTS:
            request.session.pop(RESET_SESSION_KEY, None)
            state = None
            error = 'Too many wrong attempts. Request a new code.'
        else:
            code = form.cleaned_data['code'].strip()
            if hmac.compare_digest(_reset_code_hash(state['uid'], code), state['hash']):
                state['verified'] = True
                request.session[RESET_SESSION_KEY] = state
                return redirect('password_reset_new')
            state['attempts'] += 1
            request.session[RESET_SESSION_KEY] = state
            error = 'The code is not correct. Check the email and try again.'
    elif request.method == 'POST':
        error = 'Request a new code first.'
    return render(request, 'monitor/password_reset_code.html', {
        'form': form, 'error': error, 'email': email, 'has_state': bool(state),
    })


def reset_new_password(request):
    """Step 3: after a correct code, the user sets a new password and confirms it."""
    state = request.session.get(RESET_SESSION_KEY)
    if not state or not state.get('verified'):
        return redirect('password_reset')
    user = get_user_model().objects.filter(pk=state['uid'], is_active=True).first()
    if not user:
        request.session.pop(RESET_SESSION_KEY, None)
        return redirect('password_reset')
    form = SetNewPasswordForm(request.POST or None, user=user)
    if request.method == 'POST' and form.is_valid():
        user.set_password(form.cleaned_data['password'])
        user.save(update_fields=['password'])
        AuditLog.record(user, 'password_reset', user.get_username(), 'Password reset with an email code')
        request.session.pop(RESET_SESSION_KEY, None)
        request.session.pop(RESET_EMAIL_KEY, None)
        return render(request, 'monitor/password_reset_new.html', {'done': True})
    return render(request, 'monitor/password_reset_new.html', {'form': form, 'done': False})
