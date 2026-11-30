from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.audit.models import AgentRun
from apps.discovery.prospect_reassessment import reassess_separately
from apps.discovery.retention import SourceRetentionError


class Command(BaseCommand):
    help = "Requalify persisted evidence in a separate run without HTTP requests."

    def add_arguments(self, parser):
        parser.add_argument("--run-id", required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            source = AgentRun.objects.get(pk=options["run_id"])
            report = reassess_separately(source, apply=options["apply"])
        except (
            AgentRun.DoesNotExist,
            ValidationError,
            SourceRetentionError,
            ValueError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"Source {source.pk}; "
            f"reassessment {report['reassessment_run_id'] or 'preview'}; "
            f"new candidates {len(report['candidates_created'])}"
        )
        for item in report["results"]:
            self.stdout.write(
                f"{item['name']} | {item['enterprise_number']} | "
                f"{item['initial_fit_score']} -> {item['fit_score']} | "
                f"{item['qualification_status']} | {item['candidate_id'] or '-'}"
            )
