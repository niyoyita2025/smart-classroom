"""URL configuration for the Smart Classroom Environment Detector."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from monitor import auth_views as account_views

admin.site.site_header = 'Smart Classroom administration'
admin.site.site_title = 'Smart Classroom admin'

urlpatterns = [
    # The admin sign-in "Forgot password" link uses our email-code reset instead of Django's default page.
    path('admin/password_reset/', account_views.forgot_password, name='admin_password_reset'),
    path('admin/', admin.site.urls),
    path('', include('monitor.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
