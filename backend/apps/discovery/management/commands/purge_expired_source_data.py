from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.discovery.retention_purge import (
    RetentionPurgeError,
    run_retention_purge,
)


class Command(BaseCommand):
    help = "Preview or purge expired source content and its derived records."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--execute",
            action="store_true",
            help="Delete expired data; without this flag only a dry-run is performed.",
        )
        mode.add_argument(
            "--dry-run",
            action="store_true",
            help="Explicitly request a no-delete preview (the default).",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=settings.RETENTION_PURGE_BATCH_SIZE,
        )

    def handle(self, *args, **options):
        try:
            run = run_retention_purge(
                dry_run=not options["execute"],
                batch_size=options["batch_size"],
            )
        except (RetentionPurgeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Purge {run.status} (dry_run={run.dry_run}, run={run.pk}):")
        for category, count in sorted(run.counts.items()):
            self.stdout.write(f"  {category}: {count}")
        if run.failure_message:
            self.stdout.write(self.style.WARNING(run.failure_message))
