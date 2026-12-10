from django.contrib import admin

# The admin sign-in page uses the same design as the rest of the site.
admin.site.login_template = 'monitor/login.html'

from django import forms

from .models import (Alert, AuditLog, Classroom, Device, DeviceConnectionLog, Incident, MeasurementStandard,
                     MaintenanceRequest, ResponsiblePerson, RoomAccount, RoomActivity, RoomThreshold, Sensor,
                     SensorCalibration, SensorReading, SystemSettings, ThresholdSetting)


class SensorAdminForm(forms.ModelForm):
    """Checks that a sensor's limits make sense and that its ESP32 belongs to the same room."""

    class Meta:
        model = Sensor
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        low, high = cleaned.get('min_limit'), cleaned.get('max_limit')
        if low is not None and high is not None and low >= high:
            self.add_error('max_limit', 'The maximum must be greater than the minimum.')
        device, room = cleaned.get('device'), cleaned.get('classroom')
        if device and room and device.classroom_id not in (None, room.pk):
            self.add_error('device', f'{device.device_id} is assigned to {device.classroom.code}, not {room.code}. '
                                     'A sensor can only use a device in its own room.')
        return cleaned


class SensorInline(admin.TabularInline):
    model = Sensor
    form = SensorAdminForm
    extra = 0
    fields = ('sensor_id', 'name', 'sensor_type', 'device', 'status', 'manufacturer', 'model_number', 'unit')
    show_change_link = True


@admin.register(Sensor)
class SensorAdmin(admin.ModelAdmin):
    form = SensorAdminForm
    list_display = ('sensor_id', 'name', 'sensor_type', 'classroom', 'device', 'status', 'installed_on')
    list_filter = ('status', 'sensor_type', 'classroom')
    search_fields = ('sensor_id', 'name', 'manufacturer', 'model_number')
    fieldsets = (
        ('Identity', {'fields': ('sensor_id', 'name', 'sensor_type', 'classroom', 'device', 'status')}),
        ('Hardware', {'fields': ('manufacturer', 'model_number', 'unit', 'installed_on', 'description')}),
        ('Limits', {'fields': ('min_limit', 'max_limit', 'warning_threshold', 'critical_threshold'),
                    'description': "Room thresholds (set under Limits & standards) decide alerts. These are the "
                                   "sensor's own reference values, kept for the hardware record."}),
        ('Calibration', {'fields': ('calibration_info',)}),
    )


@admin.register(Classroom)
class ClassroomAdmin(admin.ModelAdmin):
    inlines = [SensorInline]
    list_display = ('code', 'name', 'building', 'responsible', 'capacity', 'fan_mode', 'lights_mode', 'fan_on', 'lights_on')
    list_editable = ('fan_mode', 'lights_mode')
    search_fields = ('code', 'name', 'building')


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ('device_id', 'classroom', 'ssid', 'ip_address', 'mac_address', 'rssi', 'firmware',
                    'buffered_count', 'last_seen')
    list_filter = ('classroom', 'firmware')
    readonly_fields = ('first_seen',)


@admin.register(ThresholdSetting)
class ThresholdSettingAdmin(admin.ModelAdmin):
    list_display = ('parameter', 'unit', 'ideal_min', 'ideal_max', 'acceptable_min', 'acceptable_max')
    list_editable = ('ideal_min', 'ideal_max', 'acceptable_min', 'acceptable_max')


@admin.register(SensorReading)
class SensorReadingAdmin(admin.ModelAdmin):
    list_display = ('timestamp', 'classroom', 'temperature', 'humidity', 'light', 'noise',
                    'air_quality', 'comfort_score', 'rule_status', 'ml_status', 'is_anomaly', 'source')
    list_filter = ('classroom', 'rule_status', 'ml_status', 'is_anomaly', 'source')
    date_hierarchy = 'timestamp'


@admin.register(Alert)
class AlertAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'classroom', 'parameter', 'level', 'message', 'resolved')
    list_filter = ('classroom', 'level', 'parameter', 'resolved')
    list_editable = ('resolved',)


@admin.register(MeasurementStandard)
class MeasurementStandardAdmin(admin.ModelAdmin):
    list_display = ('name', 'issuing_body', 'version', 'units')
    search_fields = ('name', 'issuing_body')


@admin.register(RoomThreshold)
class RoomThresholdAdmin(admin.ModelAdmin):
    list_display = ('classroom', 'parameter', 'unit', 'ideal_min', 'ideal_max', 'acceptable_min', 'acceptable_max')
    list_filter = ('classroom',)


@admin.register(SystemSettings)
class SystemSettingsAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return not SystemSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    """Incident records are historical evidence: they can be viewed and annotated, never deleted."""
    list_display = ('code', 'classroom', 'problem', 'severity', 'status', 'detected_at', 'resolved_at', 'source')
    list_filter = ('status', 'severity', 'classroom', 'source')
    search_fields = ('code', 'problem', 'sensor_name', 'classroom__code')
    readonly_fields = ('code', 'classroom', 'parameter', 'sensor_name', 'problem', 'unit', 'actual_value',
                       'expected_min', 'expected_max', 'severity', 'source', 'detected_at', 'last_seen_at',
                       'escalated_at', 'resolved_at', 'resolved_automatically', 'acknowledged_at')

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SensorCalibration)
class SensorCalibrationAdmin(admin.ModelAdmin):
    list_display = ('device', 'parameter', 'reference_value', 'measured_value', 'offset', 'performed_at', 'performed_by')
    list_filter = ('device', 'parameter')
    readonly_fields = ('offset',)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'user', 'action', 'target')
    list_filter = ('action',)
    search_fields = ('action', 'target', 'detail')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ResponsiblePerson)
class ResponsiblePersonAdmin(admin.ModelAdmin):
    list_display = ('name', 'role', 'phone', 'email', 'user')
    list_filter = ('role',)
    search_fields = ('name', 'email', 'phone')


@admin.register(RoomAccount)
class RoomAccountAdmin(admin.ModelAdmin):
    list_display = ('classroom', 'user', 'active', 'created_at')
    list_filter = ('active',)
    search_fields = ('classroom__code', 'classroom__name', 'user__username')


@admin.register(MaintenanceRequest)
class MaintenanceRequestAdmin(admin.ModelAdmin):
    list_display = ('title', 'classroom', 'priority', 'status', 'assigned_to', 'created_at')
    list_filter = ('status', 'priority', 'classroom')
    search_fields = ('title', 'description', 'classroom__code', 'assigned_to')


@admin.register(RoomActivity)
class RoomActivityAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'classroom', 'activity_type', 'created_by', 'message')
    list_filter = ('activity_type', 'classroom')
    search_fields = ('classroom__code', 'message', 'created_by__username')
    readonly_fields = ('classroom', 'activity_type', 'message', 'status', 'created_by', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DeviceConnectionLog)
class DeviceConnectionLogAdmin(admin.ModelAdmin):
    """Connection history is kept for reporting: view only, never edited or deleted here."""
    list_display = ('created_at', 'device', 'event', 'detail')
    list_filter = ('event', 'device')
    readonly_fields = ('device', 'event', 'detail', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False



from .models import AccessRequest  # noqa: E402


@admin.register(AccessRequest)
class AccessRequestAdmin(admin.ModelAdmin):
    """Account requests from the login page. Create the user under Users, then mark the request approved."""
    list_display = ('full_name', 'email', 'role', 'status', 'created_at')
    list_filter = ('status', 'role')
    search_fields = ('full_name', 'email', 'reason')
    list_editable = ('status',)
    readonly_fields = ('full_name', 'email', 'role', 'reason', 'created_at')

    def has_add_permission(self, request):
        return False
