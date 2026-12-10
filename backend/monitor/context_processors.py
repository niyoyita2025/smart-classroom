"""Values available on every page: branding, theme and the notification count for staff."""
from .models import Incident, SystemSettings

OPEN_STATES = ['open', 'acknowledged', 'investigating']


def branding(request):
    site = SystemSettings.load()
    context = {'site': site, 'open_incident_count': 0, 'recent_open_incidents': []}
    user = getattr(request, 'user', None)
    if user is not None and user.is_authenticated:
        from .models import UserProfile
        context['alert_prefs'] = UserProfile.for_user(user)
    if user is not None and user.is_authenticated and user.is_staff:
        open_qs = Incident.objects.filter(status__in=OPEN_STATES).select_related('classroom')
        context['open_incident_count'] = open_qs.count()
        context['recent_open_incidents'] = list(open_qs.order_by('-detected_at')[:5])
    return context
