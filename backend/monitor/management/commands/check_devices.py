"""Check every room device for missing reports and open or close device incidents.

Run this on a timer (Windows Task Scheduler or cron), for example every minute:
    python manage.py check_devices
It works without a browser, so offline devices are detected even when nobody has the dashboard open.
"""
from django.core.management.base import BaseCommand

from monitor import incidents


class Command(BaseCommand):
    help = 'Open incidents for devices that stopped reporting and close them when they return.'

    def handle(self, *args, **options):
        changed = incidents.sync_devices()
        opened = sum(1 for inc in changed if inc.status != 'resolved')
        closed = len(changed) - opened
        self.stdout.write(f'Device check complete: {opened} opened, {closed} closed.')
