from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.audit.models import AgentRun
from apps.discovery.prospect_qualification import reassess_completed_run
from apps.discovery.retention import SourceRetentionError


class Command(BaseCommand):
    help = (
        "Reassess persisted discovery facts without making HTTP requests or "
        "rerunning discovery."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--run-id", required=True)
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Persist assessments and create eligible human-review candidates.",
        )
        parser.add_argument(
            "--skip-existing-companies",
            action="store_true",
            help=(
                "Do not create another candidate for a company already "
                "in a different run."
            ),
        )

    def handle(self, *args, **options) -> None:
        try:
            run = AgentRun.objects.get(pk=options["run_id"])
            report = reassess_completed_run(
                run,
                apply=options["apply"],
                skip_existing_companies=options["skip_existing_companies"],
            )
        except (
            AgentRun.DoesNotExist,
            ValidationError,
            SourceRetentionError,
            ValueError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        mode = "applied" if options["apply"] else "dry-run; no changes written"
        self.stdout.write(
            self.style.SUCCESS(
                f"Run {run.pk}: reassessed {report['companies_evaluated']} "
                f"companies ({mode})."
            )
        )
        self.stdout.write(
            "Rank | Company | BCE | Region | Fit | Intent | State | Candidate"
        )
        for rank, item in enumerate(report["results"], start=1):
            intent_score = item["intent_score"]
            intent = (
                f"{intent_score}/100"
                if intent_score is not None
                else str(item["intent_status"])
            )
            candidate = item["candidate_id"]
            if item.get("candidate_skipped_existing_company"):
                candidate = "existing company; no duplicate"
            if (
                not candidate
                and not options["apply"]
                and item["qualification_status"]
                in {"qualified_fit", "qualified_opportunity"}
            ):
                candidate = "eligible; not written"
            self.stdout.write(
                f"{rank} | {item['name']} | {item['enterprise_number']} | "
                f"{item['region']} | {item['fit_score']}/100 | {intent} | "
                f"{item['qualification_status']} | {candidate or '-'}"
            )
        self.stdout.write(f"Eligible candidate rows: {report['candidates_eligible']}")
        self.stdout.write(f"New candidates: {len(report['candidates_created'])}")
