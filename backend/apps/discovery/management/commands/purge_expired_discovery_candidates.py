from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.discovery.models import DiscoveryCandidate


class Command(BaseCommand):
    help = "Delete web discovery candidates whose provider retention has expired."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        expired = DiscoveryCandidate.objects.filter(
            retention_expires_at__lte=timezone.now()
        )
        count = expired.count()
        if options["dry_run"]:
            self.stdout.write(f"{count} expired candidate(s) would be deleted.")
            return
        expired.delete()
        self.stdout.write(f"Deleted {count} expired candidate(s).")
