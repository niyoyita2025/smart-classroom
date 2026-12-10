"""Forms for entering measurements by hand (staff only)."""
from datetime import timedelta

from django import forms
from django.core.validators import FileExtensionValidator
from .models import MaintenanceRequest, UserProfile


class AttachmentField(forms.FileField):
    """Photo or document up to 5 MB. Only images and PDF files are accepted."""

    max_size = 5 * 1024 * 1024

    def clean(self, data, initial=None):
        uploaded = super().clean(data, initial)
        if uploaded:
            if uploaded.size > self.max_size:
                raise forms.ValidationError('The file is larger than 5 MB.')
            FileExtensionValidator(['png', 'jpg', 'jpeg', 'webp', 'pdf'])(uploaded)
        return uploaded
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from .models import Classroom, Incident, SystemSettings, ThresholdSetting

# Accepted ranges: anything outside is a broken sensor, not a real classroom.
# Shared by the HTTP API (views.py) and the manual entry form.
VALID_RANGES = {
    'temperature': (-20, 60),
    'humidity': (0, 100),
    'light': (0, 200000),
    'noise': (0, 140),
    'air_quality': (0, 10000),   # SCD41 measures 400-5000 ppm
    'pm25': (0, 1000),           # PMS5003 range 0-500 µg/m³ (effective)
    'pm10': (0, 1000),
    'voc_index': (0, 500),       # SGP40 VOC index 1-500
}

# Fields shown on the form: (name, label, unit, required, help text)
MEASUREMENT_FIELDS = [
    ('temperature', 'Temperature', '°C', True, 'Room air temperature (SCD41)'),
    ('humidity', 'Humidity', '%RH', True, 'Relative humidity (SCD41)'),
    ('light', 'Light', 'lux', True, 'Illuminance (BH1750)'),
    ('noise', 'Noise', 'dB(A)', True, 'Sound level (INMP441)'),
    ('air_quality', 'CO₂', 'ppm', True, 'Carbon dioxide (SCD41)'),
    ('pm25', 'PM2.5', 'µg/m³', False, 'Fine dust (PMS5003), optional'),
    ('pm10', 'PM10', 'µg/m³', False, 'Coarse dust (PMS5003), optional'),
    ('voc_index', 'VOC index', 'index', False, 'Chemicals and odours (SGP40), optional'),
]


class MeasurementForm(forms.Form):
    classroom = forms.ModelChoiceField(
        queryset=Classroom.objects.none(), label='Laboratory / room',
        empty_label='Choose a room', help_text='Rooms are managed in the admin panel.')
    measured_at = forms.DateTimeField(
        required=False, label='Measured at',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S'],
        help_text='Leave empty to use the current time.')
    occupied = forms.NullBooleanField(
        required=False, label='People present',
        widget=forms.Select(choices=[('', 'Not recorded'), ('true', 'Yes'), ('false', 'No')]),
        help_text='Optional occupancy (LD2410 / PIR).')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['classroom'].queryset = Classroom.objects.all()
        for name, label, unit, required, help_text in MEASUREMENT_FIELDS:
            low, high = VALID_RANGES[name]
            self.fields[name] = forms.FloatField(
                required=required, min_value=low, max_value=high,
                label=f'{label} ({unit})', help_text=f'{help_text}. Allowed {low:g} to {high:g}.',
                widget=forms.NumberInput(attrs={'step': 'any', 'inputmode': 'decimal'}),
            )
        for name, field in self.fields.items():
            css = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'
            field.widget.attrs['class'] = css

    def clean_measured_at(self):
        when = self.cleaned_data.get('measured_at')
        if when is None:
            return None
        if timezone.is_naive(when):
            when = timezone.make_aware(when)
        now = timezone.now()
        if when > now + timedelta(minutes=2):
            raise forms.ValidationError('The measurement time cannot be in the future.')
        return when

    def measurement_values(self):
        """The sensor values as a dict, with optional fields set to None when empty."""
        data = self.cleaned_data
        return {name: data.get(name) for name, *_ in MEASUREMENT_FIELDS}


# ------------------------------------------------------------------ system settings (staff)
MAX_UPLOAD_BYTES = 2 * 1024 * 1024   # 2 MB limit for logos and favicons


def _check_upload(upload):
    if upload and upload.size > MAX_UPLOAD_BYTES:
        raise forms.ValidationError('The file is larger than 2 MB.')
    return upload


class SystemSettingsForm(forms.ModelForm):
    class Meta:
        model = SystemSettings
        exclude = ['updated_at']
        widgets = {
            'organisation': forms.TextInput(),
            'voice_name': forms.TextInput(attrs={'list': 'voice-options', 'autocomplete': 'off'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            else:
                field.widget.attrs.setdefault('class', 'form-control')

    def clean_logo(self):
        return _check_upload(self.cleaned_data.get('logo'))

    def clean_favicon(self):
        return _check_upload(self.cleaned_data.get('favicon'))


# ------------------------------------------------------------------ incidents (staff)
class IncidentFilterForm(forms.Form):
    q = forms.CharField(required=False, label='Search', max_length=100,
                        widget=forms.TextInput(attrs={'placeholder': 'Code, room, sensor or problem'}))
    room = forms.ModelChoiceField(queryset=Classroom.objects.none(), required=False, empty_label='All rooms')
    status = forms.ChoiceField(required=False, choices=[('', 'Any status')] + list(Incident.STATUS))
    severity = forms.ChoiceField(required=False, choices=[('', 'Any severity')] + list(Incident.SEVERITY))
    source = forms.ChoiceField(required=False, label='Data source',
                               choices=[('', 'Real and simulated'), ('simulator', 'Simulated only'),
                                        ('esp32', 'Real sensors only'), ('manual', 'Entered by hand')])
    date_from = forms.DateField(required=False, label='From', widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(required=False, label='To', widget=forms.DateInput(attrs={'type': 'date'}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['room'].queryset = Classroom.objects.all()
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-select' if isinstance(field.widget, forms.Select) else 'form-control')


class IncidentActionForm(forms.Form):
    ACTIONS = [('acknowledge', 'Acknowledge'), ('respond', 'Responding'),
               ('investigate', 'Save investigation notes'), ('resolve', 'Resolve')]
    action = forms.ChoiceField(choices=ACTIONS)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 4}), label='Investigation notes')
    resolution_note = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 3}),
                                      label='Resolution note (what was done)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('notes', 'resolution_note'):
            self.fields[name].widget.attrs['class'] = 'form-control'

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('action') == 'resolve' and not (cleaned.get('resolution_note') or '').strip():
            self.add_error('resolution_note', 'Describe what was done before resolving the incident.')
        if cleaned.get('action') == 'investigate' and not (cleaned.get('notes') or '').strip():
            self.add_error('notes', 'Enter the investigation notes.')
        return cleaned


# ------------------------------------------------------------------ manual emergency (staff)
class EmergencyAlertForm(forms.Form):
    classroom = forms.ModelChoiceField(queryset=Classroom.objects.all(), label='Laboratory', empty_label='Choose a room')
    category = forms.ChoiceField(choices=Incident.CATEGORIES, label='Emergency type')
    severity = forms.ChoiceField(choices=Incident.SEVERITY, label='Severity')
    description = forms.CharField(max_length=200, label='What is happening',
                                  widget=forms.Textarea(attrs={'rows': 3}),
                                  help_text='Be specific: people affected, location in the room, what is visible or heard.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'


# ------------------------------------------------------------------ reports and downloads (staff)
class ReportForm(forms.Form):
    REPORT_CHOICES = [
        ('incidents', 'Emergency and incident records (response report)'),
        ('readings', 'Sensor measurement report'),
        ('devices', 'IoT device connection status (offline devices)'),
        ('connections', 'IoT connection and offline events'),
        ('maintenance', 'Room maintenance requests and resolution'),
    ]
    report = forms.ChoiceField(choices=REPORT_CHOICES, label='Report')
    file_format = forms.ChoiceField(choices=[('xlsx', 'Excel (.xlsx)'), ('pdf', 'PDF')], label='Format', initial='xlsx')
    room = forms.ModelChoiceField(queryset=Classroom.objects.none(), required=False, empty_label='All rooms')
    date_from = forms.DateField(required=False, label='From', widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(required=False, label='To', widget=forms.DateInput(attrs={'type': 'date'}))
    category = forms.ChoiceField(required=False, label='Emergency type',
                                 choices=[('', 'All types')] + list(Incident.CATEGORIES))
    severity = forms.ChoiceField(required=False, choices=[('', 'All severities')] + list(Incident.SEVERITY))
    source = forms.ChoiceField(required=False, label='Data source',
                               choices=[('', 'Real and simulated'), ('esp32', 'Real sensors only'),
                                        ('simulator', 'Simulated only'), ('manual', 'Entered by hand')])
    parameter = forms.ChoiceField(required=False, label='Sensor measurement',
                                  choices=[('', 'All measurements')] + list(ThresholdSetting.PARAMETERS))
    device_status = forms.ChoiceField(required=False, label='Device status',
                                      choices=[('', 'Online and offline'), ('online', 'Online only'),
                                               ('offline', 'Offline only')])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['room'].queryset = Classroom.objects.all()
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-select' if isinstance(field.widget, forms.Select) else 'form-control')

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get('date_from'), cleaned.get('date_to')
        if start and end and start > end:
            self.add_error('date_to', 'The end date must be after the start date.')
        return cleaned


class RoomAccountForm(forms.Form):
    code = forms.CharField(max_length=30, label='Room ID')
    name = forms.CharField(max_length=100, label='Room name')
    building = forms.CharField(max_length=100, required=False)
    department = forms.CharField(max_length=100)
    capacity = forms.IntegerField(required=False, min_value=1)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 3}))
    responsible_name = forms.CharField(max_length=120, required=False, label='Responsible staff member')
    responsible_email = forms.EmailField(required=False, label='Staff email')
    username = forms.CharField(max_length=150)
    password = forms.CharField(
        required=False, widget=forms.PasswordInput, label='Password',
        help_text='Required for new accounts. Leave blank to keep the current password.',
    )
    account_active = forms.BooleanField(required=False, initial=True, label='Room account active')

    def __init__(self, *args, account=None, classroom=None, **kwargs):
        self.account = account
        self.classroom = account.classroom if account else classroom
        super().__init__(*args, **kwargs)
        if self.classroom and not self.is_bound:
            room = self.classroom
            self.initial.update({
                'code': room.code, 'name': room.name, 'building': room.building,
                'department': room.department, 'capacity': room.capacity,
                'description': room.description,
                'responsible_name': room.responsible.name if room.responsible else '',
                'responsible_email': room.responsible.email if room.responsible else '',
            })
            if account:
                self.initial.update({'username': account.user.get_username(), 'account_active': account.active})
        for field in self.fields.values():
            field.widget.attrs.setdefault(
                'class', 'form-check-input' if isinstance(field.widget, forms.CheckboxInput) else 'form-control')

    def clean_code(self):
        code = self.cleaned_data['code'].strip()
        rooms = Classroom.objects.filter(code__iexact=code)
        if self.classroom:
            rooms = rooms.exclude(pk=self.classroom.pk)
        if rooms.exists():
            raise forms.ValidationError('A room with this ID already exists.')
        return code

    def clean_username(self):
        username = self.cleaned_data['username'].strip()
        users = get_user_model().objects.filter(username__iexact=username)
        if self.account:
            users = users.exclude(pk=self.account.user_id)
        if users.exists():
            raise forms.ValidationError('This username is already in use.')
        return username

    def clean_password(self):
        password = self.cleaned_data.get('password')
        if not password and self.account is None:
            raise forms.ValidationError('A password is required when creating a room account.')
        if password:
            validate_password(password, self.account.user if self.account else None)
        return password


class RoomStatusForm(forms.Form):
    status = forms.ChoiceField(
        choices=[('active', 'Active'), ('normal', 'Normal'), ('warning', 'Warning'), ('critical', 'Critical')],
    )
    note = forms.CharField(max_length=300, required=False, label='Update note')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'


class RoomIncidentForm(forms.Form):
    category = forms.ChoiceField(choices=Incident.CATEGORIES)
    severity = forms.ChoiceField(choices=Incident.SEVERITY)
    description = forms.CharField(
        max_length=200, widget=forms.Textarea(attrs={'rows': 4}),
        help_text='Describe what happened, where it occurred, and any immediate safety concerns.',
    )
    attachment = AttachmentField(required=False, label='Photo or document (optional)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'


class MaintenanceRequestForm(forms.Form):
    title = forms.CharField(max_length=120, label='Request title')
    description = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}))
    maintenance_type = forms.ChoiceField(choices=MaintenanceRequest.TYPES, label='Maintenance type')
    priority = forms.ChoiceField(choices=[('low', 'Low'), ('normal', 'Normal'), ('high', 'High'), ('urgent', 'Urgent')])
    attachment = AttachmentField(required=False, label='Photo or document (optional)')
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}), label='Preferred date')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'


class MaintenanceActionForm(forms.Form):
    status = forms.ChoiceField(choices=MaintenanceRequest.STATUSES)
    assigned_to = forms.CharField(max_length=120, required=False, label='Assigned staff member')
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    resolution = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('status') == 'completed' and not cleaned.get('resolution', '').strip():
            self.add_error('resolution', 'Describe the work completed before closing this request.')
        if cleaned.get('status') == 'rejected' and not cleaned.get('resolution', '').strip():
            self.add_error('resolution', 'Give the reason for rejecting this request.')
        return cleaned


class AccountProfileForm(forms.Form):
    """Personal details for the signed-in user (any role)."""

    first_name = forms.CharField(max_length=150, required=False, label='First name')
    last_name = forms.CharField(max_length=150, required=False, label='Last name')
    email = forms.EmailField(required=False, label='Email address')
    phone = forms.CharField(max_length=30, required=False, label='Phone number')
    photo = forms.ImageField(required=False, label='Profile picture (PNG, JPG or WebP)')
    remove_photo = forms.BooleanField(required=False, label='Remove current picture')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            else:
                field.widget.attrs['class'] = 'form-control'


class AccountSettingsForm(forms.ModelForm):
    """Personal notification and refresh preferences."""

    class Meta:
        model = UserProfile
        fields = ['refresh_seconds', 'browser_alerts', 'sound_alerts', 'email_alerts', 'sms_alerts']
        labels = {
            'refresh_seconds': 'Dashboard refresh (seconds)',
            'browser_alerts': 'Browser notifications',
            'sound_alerts': 'Alarm sound for critical alerts',
            'email_alerts': 'Email alerts',
            'sms_alerts': 'SMS alerts',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            else:
                field.widget.attrs['class'] = 'form-control'
