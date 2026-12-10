"""Sign-in helpers: login page links, account requests and the one-time superuser setup page."""
import hmac

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth import views as auth_views
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import render

from .models import AccessRequest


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
