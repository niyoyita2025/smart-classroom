"""URL configuration for the Smart Classroom Environment Detector."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

admin.site.site_header = 'Smart Classroom administration'
admin.site.site_title = 'Smart Classroom admin'

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('monitor.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
