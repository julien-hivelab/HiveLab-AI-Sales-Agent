from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.discovery.models import SourceRetentionPolicy

POLICY_REFERENCE = "HIVELAB-WEB-ACCESS-POLICY-001"
POLICIES = {
    "website": {
        "source_records_retention_days": 365,
        "page_content_retention_days": 1,
        "facts_retention_days": 365,
        "signals_retention_days": 180,
        "signal_evidence_retention_days": 365,
        "technical_metadata_retention_days": 30,
        "audit_metadata_retention_days": 30,
    },
    "bce-csv": {
        "source_records_retention_days": 730,
        "fingerprints_retention_days": 730,
        "company_data_retention_days": 730,
        "technical_metadata_retention_days": 30,
        "audit_metadata_retention_days": 30,
    },
}


class Command(BaseCommand):
    help = "Record the approved S2-P06 website and BCE retention periods."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--approver-username", required=True)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show the policy values without changing the database.",
        )

    def handle(self, *args, **options) -> None:
        try:
            approver = get_user_model().objects.get(
                username=options["approver_username"],
                is_active=True,
                is_staff=True,
            )
        except get_user_model().DoesNotExist as exc:
            raise CommandError(
                "Approver must be an active staff user in this Django database."
            ) from exc

        approved_at = timezone.now()
        for source_key, periods in POLICIES.items():
            if options["dry_run"]:
                self.stdout.write(f"{source_key}: {periods}")
                continue
            SourceRetentionPolicy.objects.update_or_create(
                source_key=source_key,
                defaults={
                    **periods,
                    "approved": True,
                    "approval_reference": POLICY_REFERENCE,
                    "approved_at": approved_at,
                    "approved_by": approver,
                },
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Recorded {source_key} retention policy ({POLICY_REFERENCE})."
                )
            )
