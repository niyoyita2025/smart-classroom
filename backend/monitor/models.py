"""Database tables for the Smart Classroom Environment Detector."""
from django.conf import settings
from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


ATTACHMENT_EXTENSIONS = ['png', 'jpg', 'jpeg', 'webp', 'pdf']
ATTACHMENT_VALIDATOR = FileExtensionValidator(ATTACHMENT_EXTENSIONS)


class ResponsiblePerson(models.Model):
    """Teacher, laboratory technician or safety officer who is responsible for a room."""

    ROLES = [('teacher', 'Teacher'), ('technician', 'Laboratory technician'),
             ('safety', 'Safety officer'), ('other', 'Other')]

    name = models.CharField(max_length=120)
    role = models.CharField(max_length=12, choices=ROLES, default='teacher')
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                             related_name='responsible_for', help_text='Login account, if they use the system')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.get_role_display()})'


class Classroom(models.Model):
    """A room that has a sensor device installed."""

    MODES = [('auto', 'Automatic (AI)'), ('on', 'Always on'), ('off', 'Always off')]

    code = models.CharField(max_length=30, unique=True, help_text='Code the ESP32 sends, e.g. NYA-A101')
    name = models.CharField(max_length=100)
    building = models.CharField(max_length=100, blank=True)
    department = models.CharField(max_length=100, blank=True)
    description = models.TextField(blank=True)
    management_status = models.CharField(
        max_length=10,
        choices=[('active', 'Active'), ('normal', 'Normal'), ('warning', 'Warning'), ('critical', 'Critical')],
        default='active',
    )
    capacity = models.PositiveIntegerField(null=True, blank=True)
    responsible = models.ForeignKey('ResponsiblePerson', on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='rooms', help_text='Person responsible for this room')
    standard = models.ForeignKey('MeasurementStandard', on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='classrooms', help_text='Reference this room is measured against')
    created_at = models.DateTimeField(auto_now_add=True)

    # IoT actuators driven by the ESP32 (relay -> fan, relay -> lights, buzzer)
    floor = models.CharField(max_length=30, blank=True)
    location = models.CharField(max_length=120, blank=True)
    installed_on = models.DateField(null=True, blank=True)
    technician = models.CharField(max_length=120, blank=True, help_text='Laboratory technician')
    fan_mode = models.CharField(max_length=4, choices=MODES, default='auto')
    lights_mode = models.CharField(max_length=4, choices=MODES, default='auto')
    fan_on = models.BooleanField(default=False, help_text='Last state sent to the device')
    lights_on = models.BooleanField(default=False, help_text='Last state sent to the device')

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} - {self.name}'


class RoomAccount(models.Model):
    """A login that is restricted to exactly one laboratory room."""

    classroom = models.OneToOneField(Classroom, on_delete=models.CASCADE, related_name='room_account')
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='room_account_profile')
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['classroom__code']

    def __str__(self):
        return f'{self.user.get_username()} · {self.classroom.code}'


class RoomActivity(models.Model):
    """Append-only room account activity for status changes and submitted reports."""

    TYPES = [('status', 'Status update'), ('incident', 'Incident report'), ('note', 'Room update')]

    classroom = models.ForeignKey(Classroom, on_delete=models.CASCADE, related_name='activities')
    activity_type = models.CharField(max_length=10, choices=TYPES)
    message = models.CharField(max_length=500)
    status = models.CharField(max_length=10, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.classroom.code} · {self.get_activity_type_display()}'


class MaintenanceRequest(models.Model):
    """Room-linked maintenance request with an auditable assignment and resolution state."""

    PRIORITIES = [('low', 'Low'), ('normal', 'Normal'), ('high', 'High'), ('urgent', 'Urgent')]
    TYPES = [
        ('equipment', 'Equipment repair'), ('electrical', 'Electrical repair'),
        ('air_conditioning', 'Air conditioning'), ('sensor', 'Sensor maintenance'),
        ('general', 'General room maintenance'), ('other', 'Other'),
    ]
    STATUSES = [
        ('pending', 'Pending'), ('assigned', 'Approved'),
        ('in_progress', 'In progress'), ('completed', 'Completed'), ('rejected', 'Rejected'),
    ]

    classroom = models.ForeignKey(Classroom, on_delete=models.PROTECT, related_name='maintenance_requests')
    title = models.CharField(max_length=120)
    description = models.TextField()
    priority = models.CharField(max_length=10, choices=PRIORITIES, default='normal')
    maintenance_type = models.CharField(max_length=20, choices=TYPES, default='other')
    attachment = models.FileField(upload_to='attachments/maintenance/%Y/%m/', blank=True,
                                  validators=[ATTACHMENT_VALIDATOR])
    status = models.CharField(max_length=12, choices=STATUSES, default='pending', db_index=True)
    assigned_to = models.CharField(max_length=120, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='maintenance_requests',
    )
    due_date = models.DateField(null=True, blank=True)
    resolution = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.classroom.code} · {self.title}'


class ThresholdSetting(models.Model):
    """Comfort limits for one parameter. Editable in the admin panel.

    ideal range      -> status "good"
    acceptable range -> status "warning" when outside ideal but inside acceptable
    outside acceptable -> status "critical"
    """

    PARAMETERS = [
        ('temperature', 'Temperature'),
        ('humidity', 'Humidity'),
        ('light', 'Light'),
        ('noise', 'Noise'),
        ('air_quality', 'CO₂ (air freshness)'),
        ('pm25', 'Dust PM2.5'),
        ('voc_index', 'VOC (chemicals and odours)'),
    ]

    parameter = models.CharField(max_length=20, choices=PARAMETERS, unique=True)
    unit = models.CharField(max_length=10)
    ideal_min = models.FloatField()
    ideal_max = models.FloatField()
    acceptable_min = models.FloatField()
    acceptable_max = models.FloatField()

    def __str__(self):
        return f'{self.get_parameter_display()} ({self.unit})'


class Device(models.Model):
    """An ESP32 node. Updated every time it sends a reading (heartbeat)."""

    device_id = models.CharField(max_length=40, unique=True)
    classroom = models.ForeignKey(Classroom, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='devices')
    firmware = models.CharField(max_length=20, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    mac_address = models.CharField(max_length=17, blank=True)
    ssid = models.CharField(max_length=40, blank=True, help_text='Wi-Fi network the device joined')
    rssi = models.IntegerField(null=True, blank=True, help_text='Wi-Fi signal strength (dBm)')
    uptime_s = models.PositiveIntegerField(null=True, blank=True)
    free_heap = models.PositiveIntegerField(null=True, blank=True, help_text='Free RAM (bytes)')
    readings_count = models.PositiveIntegerField(default=0)
    buffered_count = models.PositiveIntegerField(default=0, help_text='Readings re-sent after a Wi-Fi outage')
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['device_id']

    def __str__(self):
        return self.device_id

    @property
    def online(self):
        from django.conf import settings
        from django.utils import timezone
        if not self.last_seen:
            return False
        return (timezone.now() - self.last_seen).total_seconds() < settings.DEVICE_OFFLINE_SECONDS

    @property
    def signal(self):
        """Signal quality in words (for the dashboard)."""
        if self.rssi is None:
            return 'unknown'
        if self.rssi >= -60:
            return 'excellent'
        if self.rssi >= -70:
            return 'good'
        if self.rssi >= -80:
            return 'fair'
        return 'weak'


class SensorReading(models.Model):
    """One set of measurements sent by a device."""

    STATUS_CHOICES = [('Good', 'Good'), ('Moderate', 'Moderate'), ('Poor', 'Poor')]
    SOURCE_CHOICES = [('esp32', 'ESP32 device'), ('simulator', 'Python simulator'), ('demo', 'Demo data'),
                      ('manual', 'Entered by hand')]

    classroom = models.ForeignKey(Classroom, on_delete=models.CASCADE, related_name='readings')
    device = models.ForeignKey(Device, on_delete=models.SET_NULL, null=True, blank=True, related_name='readings')
    temperature = models.FloatField(help_text='Degrees Celsius')
    humidity = models.FloatField(help_text='Relative humidity %')
    light = models.FloatField(help_text='Lux (BH1750)')
    noise = models.FloatField(help_text='Sound level dB(A) (INMP441 microphone)')
    air_quality = models.FloatField(help_text='CO2 ppm (SCD41)')
    # Professional sensors (optional, so a basic device can still send data)
    pm25 = models.FloatField(null=True, blank=True, help_text='PM2.5 dust µg/m³ (PMS5003)')
    pm10 = models.FloatField(null=True, blank=True, help_text='PM10 dust µg/m³ (PMS5003)')
    voc_index = models.FloatField(null=True, blank=True, help_text='VOC index 1-500, 100 = normal (SGP40)')
    occupied = models.BooleanField(null=True, blank=True, help_text='People present (LD2410 mmWave / PIR)')
    timestamp = models.DateTimeField(db_index=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default='esp32')

    # Results of the AI analysis
    comfort_score = models.PositiveSmallIntegerField(default=100)
    rule_status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='Good')
    ml_status = models.CharField(max_length=10, choices=STATUS_CHOICES, blank=True)
    ml_confidence = models.FloatField(null=True, blank=True)
    anomaly_score = models.FloatField(null=True, blank=True,
                                      help_text='Isolation Forest: above 0 = unusual for this classroom')
    is_anomaly = models.BooleanField(default=False)
    buffered = models.BooleanField(default=False, help_text='Stored on the device during a Wi-Fi outage')

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f'{self.classroom.code} @ {self.timestamp:%Y-%m-%d %H:%M}'

    def values(self):
        return {
            'temperature': self.temperature,
            'humidity': self.humidity,
            'light': self.light,
            'noise': self.noise,
            'air_quality': self.air_quality,
            'pm25': self.pm25,
            'voc_index': self.voc_index,
        }

    def extra(self):
        return {'pm10': self.pm10, 'occupied': self.occupied}


class Alert(models.Model):
    """A problem found in a reading, with a recommendation."""

    LEVELS = [('info', 'Predictive'), ('warning', 'Warning'), ('critical', 'Critical')]
    AI_KINDS = [('forecast', 'AI forecast'), ('anomaly', 'AI anomaly'), ('sensor', 'Sensor health')]

    classroom = models.ForeignKey(Classroom, on_delete=models.CASCADE, related_name='alerts')
    reading = models.ForeignKey(SensorReading, on_delete=models.CASCADE, related_name='alerts')
    parameter = models.CharField(max_length=20, choices=ThresholdSetting.PARAMETERS + AI_KINDS)
    level = models.CharField(max_length=10, choices=LEVELS)
    message = models.CharField(max_length=200)
    recommendation = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    resolved = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'[{self.level}] {self.classroom.code}: {self.message}'


class MeasurementStandard(models.Model):
    """A recognised reference (e.g. a WHO guideline) that a room is measured against."""

    name = models.CharField(max_length=120, unique=True)
    issuing_body = models.CharField(max_length=120, blank=True, help_text='Organisation that publishes it')
    version = models.CharField(max_length=40, blank=True, help_text='Edition or year')
    units = models.CharField(max_length=120, blank=True, help_text='Units the standard uses')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} {self.version}'.strip()


class RoomThreshold(models.Model):
    """Limits for one parameter in one room. Overrides the global ThresholdSetting."""

    classroom = models.ForeignKey(Classroom, on_delete=models.CASCADE, related_name='room_thresholds')
    parameter = models.CharField(max_length=20, choices=ThresholdSetting.PARAMETERS)
    unit = models.CharField(max_length=10)
    ideal_min = models.FloatField()
    ideal_max = models.FloatField()
    acceptable_min = models.FloatField()
    acceptable_max = models.FloatField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['classroom', 'parameter'], name='unique_room_threshold')]

    def __str__(self):
        return f'{self.classroom.code} {self.get_parameter_display()}'


class SystemSettings(models.Model):
    """Single row of project-wide settings, edited on the Settings page (no code changes needed)."""

    project_name = models.CharField(max_length=120, default='Smart Classroom Environment Detector')
    organisation = models.CharField(max_length=120, blank=True, default='University of Rwanda, Nyarugenge Campus')
    logo = models.ImageField(upload_to='branding/', blank=True,
                             validators=[FileExtensionValidator(['png', 'jpg', 'jpeg', 'webp'])])
    favicon = models.ImageField(upload_to='branding/', blank=True,
                                validators=[FileExtensionValidator(['png', 'jpg', 'jpeg', 'webp', 'ico'])])

    notifications_enabled = models.BooleanField(default=True, help_text='Show and announce incidents')
    alarm_sound = models.BooleanField(default=True, help_text='Play an alarm tone for incidents')
    voice_enabled = models.BooleanField(default=True, help_text='Speak incident announcements')
    voice_lang = models.CharField(max_length=10, default='en-US', help_text='Language code, e.g. en-US, fr-FR')
    voice_name = models.CharField(max_length=120, blank=True, help_text='Voice to use (empty = browser default)')
    volume = models.PositiveSmallIntegerField(default=80, validators=[MaxValueValidator(100)],
                                              help_text='Alarm and voice volume, 0-100')
    repeat_minutes = models.PositiveSmallIntegerField(default=5, validators=[MinValueValidator(1), MaxValueValidator(120)],
                                                      help_text='Remind about a warning this often while it lasts')
    escalation_minutes = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(1), MaxValueValidator(120)],
                                                          help_text='Remind about a critical incident this often')
    critical_priority = models.BooleanField(default=True,
                                            help_text='Critical announcements interrupt speech and bypass the warning interval')
    announce_recovery = models.BooleanField(default=True, help_text='Announce when a condition returns to normal')
    recovery_readings = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(1), MaxValueValidator(20)],
                                                         help_text='Normal readings in a row before an incident closes')
    theme = models.CharField(max_length=10, choices=[('light', 'Light'), ('dark', 'Dark')], default='light',
                             help_text='Colour theme for every page')
    description = models.TextField(blank=True, default='Live environmental monitoring, AI analysis and alerts for laboratory rooms.',
                                   help_text='Shown on the sign-in page')
    alarm_audio_name = models.CharField(max_length=120, blank=True, editable=False,
                                        help_text='File name of the custom alarm sound, if one is uploaded')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'system settings'
        verbose_name_plural = 'system settings'

    def __str__(self):
        return self.project_name

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class Incident(models.Model):
    """A recorded problem in one room. Opened, escalated and closed automatically; never deleted."""

    SEVERITY = [('warning', 'Warning'), ('critical', 'Critical')]
    STATUS = [('open', 'Pending'), ('acknowledged', 'Acknowledged'), ('investigating', 'In progress'),
              ('resolved', 'Resolved')]

    code = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    classroom = models.ForeignKey(Classroom, on_delete=models.PROTECT, related_name='incidents')
    CATEGORIES = [
        ('temperature', 'High or low temperature'), ('humidity', 'Excessive humidity'),
        ('air_quality', 'Poor air quality'), ('noise', 'Excessive noise'), ('light', 'Insufficient or excessive light'),
        ('fire', 'Fire or smoke'), ('device', 'IoT device failure'), ('connectivity', 'Wi-Fi or internet disconnection'),
        ('manual', 'Manual emergency'),
        ('equipment', 'Equipment failure'), ('electrical', 'Electrical problem'),
        ('management', 'Management problem'), ('other', 'Other'),
    ]

    category = models.CharField(max_length=20, choices=CATEGORIES, default='air_quality', db_index=True)
    parameter = models.CharField(max_length=20, choices=ThresholdSetting.PARAMETERS, null=True, blank=True,
                                 help_text='Measurement that caused it (empty for device and manual emergencies)')
    sensor_name = models.CharField(max_length=40, blank=True)
    problem = models.CharField(max_length=200)
    unit = models.CharField(max_length=10, blank=True)
    actual_value = models.FloatField(null=True, blank=True, help_text='Latest measured value, if any')
    expected_min = models.FloatField(null=True, blank=True, help_text='Lower end of the ideal range')
    expected_max = models.FloatField(null=True, blank=True, help_text='Upper end of the ideal range')
    device = models.ForeignKey(Device, on_delete=models.SET_NULL, null=True, blank=True, related_name='incidents')
    responsible = models.ForeignKey(ResponsiblePerson, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='incidents', help_text='Responsible person when it happened')
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='issued_incidents', help_text='Who raised a manual alert')
    responded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='responded_incidents')
    responded_at = models.DateTimeField(null=True, blank=True)
    severity = models.CharField(max_length=10, choices=SEVERITY)
    status = models.CharField(max_length=15, choices=STATUS, default='open')
    source = models.CharField(max_length=20, default='esp32', help_text='Where the reading came from')
    detected_at = models.DateTimeField(db_index=True)
    last_seen_at = models.DateTimeField()
    escalated_at = models.DateTimeField(null=True, blank=True)
    good_streak = models.PositiveSmallIntegerField(default=0, editable=False)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name='acknowledged_incidents')
    resolved_at = models.DateTimeField(null=True, blank=True, db_index=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='resolved_incidents')
    resolved_automatically = models.BooleanField(default=False)
    notes = models.TextField(blank=True, help_text='Investigation notes')
    resolution_note = models.TextField(blank=True)
    attachment = models.FileField(upload_to='attachments/incidents/%Y/%m/', blank=True,
                                  validators=[ATTACHMENT_VALIDATOR], help_text='Photo or document from the reporter')

    class Meta:
        ordering = ['-detected_at']
        indexes = [models.Index(fields=['classroom', 'parameter', 'status'])]

    def __str__(self):
        return f'{self.code or "INC-?"} {self.classroom.code} {self.problem}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.code:
            self.code = f'INC-{self.pk:06d}'
            Incident.objects.filter(pk=self.pk).update(code=self.code)

    @property
    def is_open(self):
        return self.status != 'resolved'

    @property
    def duration(self):
        """Time from detection to resolution (or to now while still open)."""
        end = self.resolved_at or timezone.now()
        return end - self.detected_at

    @property
    def duration_text(self):
        """Human-readable duration, e.g. '45 min', '2 h 5 min', '3 d 4 h'."""
        minutes = int(self.duration.total_seconds() // 60)
        if minutes < 60:
            return f'{minutes} min'
        hours, minutes = divmod(minutes, 60)
        if hours < 48:
            return f'{hours} h {minutes} min'
        days, hours = divmod(hours, 24)
        return f'{days} d {hours} h'


class AuditLog(models.Model):
    """Who changed what. Entries are only ever added, never edited or deleted by the app."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                             related_name='audit_logs')
    action = models.CharField(max_length=60)
    target = models.CharField(max_length=200, blank=True)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.created_at:%Y-%m-%d %H:%M} {self.action} {self.target}'

    @classmethod
    def record(cls, user, action, target='', detail=''):
        return cls.objects.create(
            user=user if getattr(user, 'is_authenticated', False) else None,
            action=action, target=target[:200], detail=detail)


class AlarmSound(models.Model):
    """Alarm sound uploaded by an administrator. Kept in the database so it survives redeploys."""

    audio = models.BinaryField()
    content_type = models.CharField(max_length=40, default='audio/mpeg')


class SensorCalibration(models.Model):
    """A calibration check: the sensor's reading compared with a calibrated reference instrument."""

    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name='calibrations')
    parameter = models.CharField(max_length=20, choices=ThresholdSetting.PARAMETERS)
    reference_value = models.FloatField(help_text='Value from the calibrated reference instrument')
    measured_value = models.FloatField(help_text='Value the sensor reported at the same time')
    offset = models.FloatField(editable=False, help_text='Reference minus measured')
    performed_at = models.DateTimeField(default=timezone.now, db_index=True)
    performed_by = models.CharField(max_length=80, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-performed_at']

    def __str__(self):
        return f'{self.device.device_id} {self.get_parameter_display()} {self.performed_at:%Y-%m-%d}'

    def save(self, *args, **kwargs):
        self.offset = self.reference_value - self.measured_value
        super().save(*args, **kwargs)


class DeviceConnectionLog(models.Model):
    """Every connection event: online, offline, reconnected, Wi-Fi or IP change, sensor failure."""

    EVENTS = [('online', 'Came online'), ('offline', 'Stopped reporting'), ('reconnected', 'Reconnected'),
              ('wifi_changed', 'Wi-Fi network changed'), ('ip_changed', 'IP address changed'),
              ('sensor_failure', 'Sensor failure'), ('synced', 'Stored data synchronised')]

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='connection_logs')
    event = models.CharField(max_length=20, choices=EVENTS, db_index=True)
    detail = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.device.device_id} {self.get_event_display()} {self.created_at:%Y-%m-%d %H:%M}'


class Sensor(models.Model):
    """A physical sensor registered to one room. Each sensor belongs to exactly one room."""

    TYPES = [
        ('temp_humidity', 'Temperature and humidity (e.g. SHT31, DHT22, SCD41)'),
        ('light', 'Light intensity (e.g. BH1750)'),
        ('noise', 'Sound level (microphone module)'),
        ('co2', 'CO₂ NDIR (e.g. SCD41)'),
        ('particulate', 'Particulate PM2.5 / PM10 (e.g. PMS5003)'),
        ('voc', 'Volatile organic compounds (e.g. SGP40)'),
        ('presence', 'Presence (e.g. LD2410)'),
        ('smoke', 'Smoke or fire detector'),
    ]
    STATUS = [('active', 'Active'), ('inactive', 'Inactive'), ('faulty', 'Faulty')]

    sensor_id = models.CharField(max_length=40, unique=True, help_text='Unique ID printed on or written for the sensor')
    name = models.CharField(max_length=100)
    sensor_type = models.CharField(max_length=20, choices=TYPES)
    classroom = models.ForeignKey(Classroom, on_delete=models.PROTECT, related_name='sensors')
    device = models.ForeignKey(Device, on_delete=models.SET_NULL, null=True, blank=True, related_name='sensors',
                               help_text='ESP32 this sensor is wired to')
    manufacturer = models.CharField(max_length=60, blank=True)
    model_number = models.CharField(max_length=60, blank=True)
    unit = models.CharField(max_length=20, blank=True, help_text='Measurement unit, e.g. °C, %RH, lux, dB(A), ppm')
    min_limit = models.FloatField(null=True, blank=True, help_text='Lowest value the sensor is specified to measure')
    max_limit = models.FloatField(null=True, blank=True, help_text='Highest value the sensor is specified to measure')
    warning_threshold = models.FloatField(null=True, blank=True, help_text='Sensor reference value for a warning')
    critical_threshold = models.FloatField(null=True, blank=True, help_text='Sensor reference value for a critical alert')
    calibrated_on = models.DateField(null=True, blank=True, help_text='Date of last calibration')
    calibration_info = models.TextField(blank=True, help_text='Calibration method, reference instrument and dates')
    installed_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default='active', db_index=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['classroom__code', 'name']

    def __str__(self):
        return f'{self.name} ({self.sensor_id}) · {self.classroom.code}'


class UserProfile(models.Model):
    """Personal details and notification preferences for any signed-in user (administrator or room client)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile')
    phone = models.CharField(max_length=30, blank=True)
    photo = models.ImageField(upload_to='profiles/', blank=True,
                              validators=[FileExtensionValidator(['png', 'jpg', 'jpeg', 'webp'])])
    refresh_seconds = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(2), MaxValueValidator(60)],
        help_text='How often the dashboard refreshes its live data')
    browser_alerts = models.BooleanField(default=True, help_text='Show browser notifications for alerts')
    sound_alerts = models.BooleanField(default=True, help_text='Play the alarm tone for critical alerts')
    email_alerts = models.BooleanField(default=False, help_text='Email alerts (needs a mail server configured)')
    sms_alerts = models.BooleanField(default=False, help_text='SMS alerts (needs an SMS gateway configured)')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Profile of {self.user.get_username()}'

    @classmethod
    def for_user(cls, user):
        profile, _ = cls.objects.get_or_create(user=user)
        return profile


class AccessRequest(models.Model):
    """A visitor asks for an account. An administrator creates the user and marks the request approved."""

    STATUS_CHOICES = [('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')]

    full_name = models.CharField(max_length=120)
    email = models.EmailField()
    role = models.CharField(max_length=80, help_text='For example: lecturer, lab technician, staff')
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.full_name} ({self.email}) - {self.get_status_display()}'
