from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.campaigns.models import Campaign
from apps.discovery.schemas import DiscoveryRegion
from apps.discovery.services import DiscoveryError, DiscoveryService


class Command(BaseCommand):
    help = "Discover companies using the deterministic local simulated provider."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--region",
            nargs="+",
            choices=[
                DiscoveryRegion.WALLONIA.value,
                DiscoveryRegion.BRUSSELS.value,
            ],
            default=["wallonia", "brussels"],
        )
        parser.add_argument(
            "--campaign",
            nargs="+",
            choices=[segment for segment, _ in Campaign.Segment.choices],
            default=[segment for segment, _ in Campaign.Segment.choices],
        )
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options) -> None:
        try:
            run, report = DiscoveryService().run(
                regions=[DiscoveryRegion(value) for value in options["region"]],
                campaign_segments=options["campaign"],
                limit=options["limit"],
                dry_run=options["dry_run"],
            )
        except (DiscoveryError, DjangoValidationError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        mode = "dry-run" if report["dry_run"] else "persisted"
        self.stdout.write(
            self.style.SUCCESS(f"Discovery run {run.pk}: {run.status} ({mode})")
        )
        self.stdout.write(f"Candidates read: {report['candidates_read']}")
        self.stdout.write(f"Filtered out: {report['filtered_out']}")
        self.stdout.write(f"Created: {report['created']}")
        self.stdout.write(f"Updated: {report['updated']}")
        self.stdout.write(f"Would create: {report['would_create']}")
        self.stdout.write(f"Would update: {report['would_update']}")
        self.stdout.write(f"Rejected: {report['rejected']}")
        self.stdout.write(f"Duplicates: {report['duplicates']}")
        self.stdout.write(f"Ambiguous: {report['ambiguous']}")
        self.stdout.write(f"Establishment units created: {report['units_created']}")
        self.stdout.write(f"Establishment units updated: {report['units_updated']}")
        self.stdout.write("Campaign matches:")
        for segment, count in report["campaign_matches"].items():
            self.stdout.write(f"  {segment}: {count}")
        if report["rejection_reasons"]:
            self.stdout.write("Rejection reasons:")
            for reason, count in sorted(report["rejection_reasons"].items()):
                self.stdout.write(f"  {reason}: {count}")
