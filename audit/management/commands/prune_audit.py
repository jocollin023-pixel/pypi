from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from audit.models import AuditEvent


class Command(BaseCommand):
    help = "Delete audit events older than N days (download events can be pruned separately)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=365)
        parser.add_argument("--downloads-days", type=int, default=None,
                            help="Separate retention for download events (they are the bulk of the log).")

    def handle(self, *args, **opts):
        now = timezone.now()
        if opts["downloads_days"] is not None:
            n, _ = AuditEvent.objects.filter(action=AuditEvent.DOWNLOAD,
                                             created_at__lt=now - timedelta(days=opts["downloads_days"])).delete()
            self.stdout.write(f"Deleted {n} download events")
        n, _ = AuditEvent.objects.filter(created_at__lt=now - timedelta(days=opts["days"])).delete()
        self.stdout.write(f"Deleted {n} events older than {opts['days']} days")
