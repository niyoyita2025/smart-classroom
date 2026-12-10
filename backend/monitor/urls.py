from django.urls import path

from django.contrib.auth import views as auth_views

from . import auth_views as account_views
from . import dash_views, views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('about/', views.about, name='about'),
    path('login/', account_views.LoginPageView.as_view(), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('request-access/', account_views.request_access, name='request_access'),
    path('setup/superuser/', account_views.create_superuser, name='create_superuser'),
    path('password-reset/', auth_views.PasswordResetView.as_view(
        template_name='registration/password_reset_form.html',
        email_template_name='registration/password_reset_email.html',
        subject_template_name='registration/password_reset_subject.txt'), name='password_reset'),
    path('password-reset/sent/', auth_views.PasswordResetDoneView.as_view(
        template_name='registration/password_reset_done.html'), name='password_reset_done'),
    path('reset/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(
        template_name='registration/password_reset_confirm.html'), name='password_reset_confirm'),
    path('reset/done/', auth_views.PasswordResetCompleteView.as_view(
        template_name='registration/password_reset_complete.html'), name='password_reset_complete'),
    path('room/', views.room_dashboard, name='room_dashboard'),
    path('room/api/state/', views.room_state, name='room_state'),
    path('room/status/', views.room_status_update, name='room_status_update'),
    path('room/report/', views.room_incident_report, name='room_incident_report'),
    path('room/maintenance/', views.room_maintenance_request, name='room_maintenance_request'),
    path('room-management/', views.room_management, name='room_management'),
    path('room-management/new/', views.room_account_edit, name='room_account_create'),
    path('room-management/<int:pk>/edit/', views.room_account_edit, name='room_account_edit'),
    path('room-management/<int:room_pk>/account/', views.room_account_edit, name='room_account_assign'),
    path('maintenance/', views.maintenance_list, name='maintenance'),
    path('maintenance/<int:pk>/', views.maintenance_update, name='maintenance_update'),
    path('laboratories/', views.laboratories, name='laboratories'),
    path('rooms/<str:code>/', views.room_overview, name='room_overview'),
    path('environment/<str:parameter>/', views.environment, name='environment'),
    path('search/', views.search, name='search'),
    path('history/', views.history, name='history'),
    path('alerts/', dash_views.alerts_dashboard, name='alerts'),
    path('alerts/list/', views.alerts_page, name='alerts_list'),
    path('alerts/resolve/', views.resolve_alerts, name='resolve_alerts'),
    path('reports/', dash_views.analytics_dashboard, name='reports'),
    path('analytics/details/', views.reports, name='reports_detail'),
    path('users/', dash_views.users_dashboard, name='users_dashboard'),
    path('forms-logs/', dash_views.forms_logs, name='forms_logs'),
    path('devices/', views.devices_page, name='devices'),
    path('thresholds/', views.thresholds_page, name='thresholds'),
    path('measurements/', views.measurement_entry, name='measurement_entry'),
    path('incidents/', views.incidents_list, name='incidents'),
    path('emergencies/new/', views.emergency_new, name='emergency_new'),
    path('downloads/', dash_views.reports_dashboard, name='report_downloads'),
    path('incidents/<str:code>/', views.incident_detail, name='incident_detail'),
    path('settings/', views.settings_page, name='settings'),
    path('settings/alarm-sound/', views.alarm_sound, name='alarm_sound'),

    path('account/profile/', views.account_profile, name='account_profile'),
    path('account/password/', views.account_password, name='account_password'),
    path('account/settings/', views.account_settings, name='account_settings'),

    path('api/readings/', views.api_readings, name='api_readings'),
    path('api/latest/', views.api_latest, name='api_latest'),
    path('api/stream/', views.api_stream, name='api_stream'),
    path('api/incidents/stream/', views.api_incidents_stream, name='api_incidents_stream'),
    path('api/classrooms/', views.api_classrooms, name='api_classrooms'),
    path('api/devices/', views.api_devices, name='api_devices'),
    path('api/control/', views.api_control, name='api_control'),
    path('api/simulate/', views.api_simulate, name='api_simulate'),
]
