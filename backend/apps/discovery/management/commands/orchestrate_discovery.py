import json
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from apps.audit.models import AgentRun
from apps.audit.orchestration import new_run_state, reset_run_for_resume
from apps.discovery.schemas import DiscoveryRegion
from apps.discovery.tasks import discover_company_batch_task

CAMPAIGN_CHOICES = ("odoo", "retail", "industry")
SOURCE_CHOICES = ("discovery", "web_search", "website", "signals")


class Command(BaseCommand):
    help = "Launch, inspect, or resume a discovery AgentRun."

    def add_arguments(self, parser):
        actions = parser.add_mutually_exclusive_group()
        actions.add_argument("--status", type=uuid.UUID, metavar="RUN_ID")
        actions.add_argument("--resume", type=uuid.UUID, metavar="RUN_ID")
        parser.add_argument(
            "--campaign",
            nargs="+",
            choices=CAMPAIGN_CHOICES,
            help="Campaign segments to include.",
        )
        parser.add_argument(
            "--region",
            nargs="+",
            choices=[region.value for region in DiscoveryRegion],
            default=[
                DiscoveryRegion.WALLONIA.value,
                DiscoveryRegion.BRUSSELS.value,
            ],
        )
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument(
            "--sources",
            nargs="+",
            choices=SOURCE_CHOICES,
            default=list(SOURCE_CHOICES),
        )
        parser.add_argument(
            "--mode",
            choices=("simulated", "configured"),
            default="simulated",
        )
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        if options["status"]:
            self._show_status(options["status"])
            return
        if options["resume"]:
            self._resume(options["resume"])
            return
        self._launch(options)

    def _show_status(self, run_id: uuid.UUID) -> None:
        run = self._get_run(run_id)
        result = {
            "id": str(run.pk),
            "workflow_type": run.workflow_type,
            "status": run.status,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "input_data": run.input_data,
            "result_data": run.result_data,
            "error_message": run.error_message,
        }
        self.stdout.write(json.dumps(result, cls=DjangoJSONEncoder, indent=2))

    def _resume(self, run_id: uuid.UUID) -> None:
        run = self._get_run(run_id)
        if run.workflow_type != "discovery_orchestration":
            raise CommandError("The specified AgentRun is not a discovery run.")
        try:
            reset_run_for_resume(str(run.pk))
            discover_company_batch_task.apply_async(
                args=[str(run.pk)],
                queue="discovery",
            )
        except Exception as exc:
            raise CommandError(
                f"Unable to resume AgentRun: {type(exc).__name__}."
            ) from exc
        self.stdout.write(f"Resumed AgentRun {run.pk}.")

    def _launch(self, options) -> None:
        campaigns = options["campaign"]
        if not campaigns:
            raise CommandError("Provide --campaign unless using --status or --resume.")
        if "discovery" not in options["sources"]:
            raise CommandError("The discovery source is required for this workflow.")
        if options["limit"] < 1 or options["limit"] > settings.DISCOVERY_MAX_COMPANIES:
            raise CommandError(
                "The limit must be between 1 and DISCOVERY_MAX_COMPANIES "
                f"({settings.DISCOVERY_MAX_COMPANIES})."
            )

        sources = list(dict.fromkeys(options["sources"]))
        run = AgentRun.objects.create(
            workflow_type="discovery_orchestration",
            status=AgentRun.Status.PENDING,
            input_data={
                "campaigns": list(dict.fromkeys(campaigns)),
                "regions": list(dict.fromkeys(options["region"])),
                "limit": options["limit"],
                "sources": sources,
                "mode": options["mode"],
                "dry_run": options["dry_run"],
            },
            result_data=new_run_state(sources),
        )
        try:
            discover_company_batch_task.apply_async(
                args=[str(run.pk)],
                queue="discovery",
            )
        except Exception as exc:
            run.status = AgentRun.Status.FAILED
            run.error_message = f"Task dispatch failed: {type(exc).__name__}."
            run.save(update_fields=["status", "error_message"])
            raise CommandError(
                f"Unable to queue AgentRun {run.pk}: {type(exc).__name__}."
            ) from exc
        self.stdout.write(f"Queued AgentRun {run.pk}.")

    @staticmethod
    def _get_run(run_id: uuid.UUID) -> AgentRun:
        try:
            return AgentRun.objects.get(pk=run_id)
        except AgentRun.DoesNotExist as exc:
            raise CommandError(f"AgentRun {run_id} does not exist.") from exc
