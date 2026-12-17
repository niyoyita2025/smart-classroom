"""Email alerts for measurement incidents.

An email goes out when a warning or critical incident opens, and when a warning escalates to critical.
Recipients are active staff or superusers who have an email address and have turned on "Email alerts"
in their profile. Sending never stops a reading from being saved: any mail error is logged and ignored.
"""
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

EVENT_TEXT = {
    'opened': 'opened',
    'escalated': 'escalated to critical',
}


def alert_recipients():
    """Email addresses of the people who asked to receive email alerts."""
    User = get_user_model()
    users = (User.objects.filter(is_active=True, profile__email_alerts=True)
             .filter(Q(is_staff=True) | Q(is_superuser=True))
             .exclude(email=''))
    return sorted({user.email for user in users})


def incident_email(incident, event):
    """Subject and body for one incident event."""
    when = timezone.localtime(incident.detected_at).strftime('%d %b %Y, %H:%M')
    label = 'Critical' if incident.severity == 'critical' else 'Warning'
    subject = f'[Smart Classroom] {label}: {incident.code or "Incident"} {incident.classroom.code}'
    lines = [
        f'An incident {EVENT_TEXT[event]}.',
        '',
        f'Room: {incident.classroom.code} - {incident.classroom.name}',
        f'Problem: {incident.problem}',
        f'Severity: {label}',
        f'Status: {incident.get_status_display()}',
        f'Detected at: {when}',
    ]
    if incident.responsible:
        lines.append(f'Responsible: {incident.responsible}')
    if incident.code:
        lines.append(f'Incident code: {incident.code}')
    lines += ['', 'Open the Alerts page of the Smart Classroom dashboard to acknowledge or follow up.']
    return subject, '\n'.join(lines)


def send_incident_email(incident, event):
    """Email the alert recipients about one incident event. Returns how many emails were sent."""
    try:
        recipients = alert_recipients()
        if not recipients:
            return 0
        subject, body = incident_email(incident, event)
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, recipients, fail_silently=False)
        return len(recipients)
    except Exception:
        logger.exception('Could not send the email alert for incident %s', incident.pk)
        return 0
