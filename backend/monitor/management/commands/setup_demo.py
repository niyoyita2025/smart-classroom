"""Create the default comfort limits and the demo classrooms.

    python manage.py setup_demo
"""
from django.core.management.base import BaseCommand

from monitor.models import Classroom, ThresholdSetting
from monitor.rules import DEFAULT_THRESHOLDS

CLASSROOMS = [
    {'code': 'NYA-A101', 'name': 'Lecture room A101', 'building': 'Nyarugenge Campus - Block A', 'capacity': 120},
    {'code': 'NYA-LAB2', 'name': 'Computer lab 2', 'building': 'Nyarugenge Campus - ICT Block', 'capacity': 60},
]


class Command(BaseCommand):
    help = 'Create default comfort thresholds and demo classrooms.'

    def handle(self, *args, **options):
        for parameter, limits in DEFAULT_THRESHOLDS.items():
            _, created = ThresholdSetting.objects.get_or_create(parameter=parameter, defaults=limits)
            self.stdout.write(f"  {'created' if created else 'exists '} threshold: {parameter}")

        for room in CLASSROOMS:
            _, created = Classroom.objects.get_or_create(code=room['code'], defaults=room)
            self.stdout.write(f"  {'created' if created else 'exists '} classroom: {room['code']}")

        self.stdout.write(self.style.SUCCESS('Setup complete.'))
