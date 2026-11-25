from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.discovery.candidates import persist_search_candidates
from apps.discovery.pilot_preflight import brave_pilot_preflight
from apps.discovery.pilot_queries import (
    BRAVE_PILOT_MAX_QUERIES,
    BRAVE_PILOT_MAX_REQUESTS,
    BRAVE_PILOT_MAX_RESULTS,
    BRAVE_PILOT_PAGE_SIZE,
    BRAVE_PILOT_QUERY_PLAN,
)
from apps.discovery.schemas import DiscoveryRegion
from apps.discovery.web_search import WebSearchService, create_web_search_provider

CAMPAIGNS = ["odoo", "retail", "industry"]
REGIONS = [DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS]


class Command(BaseCommand):
    help = "Run the one-shot Brave calibration; requires explicit confirmation."

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm-real",
            action="store_true",
            help="Confirm authorization for the real, cost-incurring Brave requests.",
        )

    def handle(self, *args, **options):
        if not options["confirm_real"]:
            raise CommandError(
                "No requests were made. Use --confirm-real only after explicit "
                "authorization and a passing preflight."
            )

        preflight = brave_pilot_preflight()
        if not preflight["ready"]:
            blocked = [
                check["name"] for check in preflight["checks"] if not check["ok"]
            ]
            raise CommandError(
                "Brave pilot preflight is blocked: " + ", ".join(blocked)
            )

        run = AgentRun.objects.create(
            workflow_type="brave_search_pilot",
            status=AgentRun.Status.RUNNING,
            started_at=timezone.now(),
            input_data={
                "campaigns": CAMPAIGNS,
                "regions": [region.value for region in REGIONS],
                "mode": "configured",
                "sources": ["web_search"],
                "pilot": "s2-p03-initial-calibration",
                "queries": [
                    query.model_dump(mode="json") for query in BRAVE_PILOT_QUERY_PLAN
                ],
                "limits": {
                    "queries": BRAVE_PILOT_MAX_QUERIES,
                    "requests": BRAVE_PILOT_MAX_REQUESTS,
                    "raw_results": BRAVE_PILOT_MAX_RESULTS,
                    "page_size": BRAVE_PILOT_PAGE_SIZE,
                },
            },
        )
        provider = None
        report = None
        try:
            provider = create_web_search_provider()
            report = WebSearchService().search(
                campaign_segments=CAMPAIGNS,
                regions=REGIONS,
                provider=provider,
                query_plan=list(BRAVE_PILOT_QUERY_PLAN),
                max_queries=BRAVE_PILOT_MAX_QUERIES,
                max_requests=BRAVE_PILOT_MAX_REQUESTS,
                max_results=BRAVE_PILOT_MAX_RESULTS,
                page_size=BRAVE_PILOT_PAGE_SIZE,
                agent_run=run,
            )
            run.result_data = {"search_stats": report.stats}
            run.save(update_fields=["result_data"])
            if report.stats["errors"]:
                raise RuntimeError(
                    "A search request failed; partial results were not persisted."
                )

            with transaction.atomic():
                candidate_counts = persist_search_candidates(
                    agent_run=run,
                    results=report.results,
                )
            run.result_data["candidate_counts"] = candidate_counts
            run.status = AgentRun.Status.COMPLETED
            run.finished_at = timezone.now()
            run.save(update_fields=["result_data", "status", "finished_at"])
        except Exception as exc:
            run.status = AgentRun.Status.FAILED
            run.error_message = f"{type(exc).__name__}: {exc}"
            run.finished_at = timezone.now()
            run.save(update_fields=["status", "error_message", "finished_at"])
            raise CommandError(
                f"Brave pilot failed ({type(exc).__name__}); AgentRun {run.pk} "
                "records the consumed request budget."
            ) from exc
        finally:
            close = getattr(provider, "close", None)
            if callable(close):
                close()

        reached_caps = []
        if report.stats["request_limit_reached"]:
            reached_caps.append("request cap reached")
        if report.stats["result_limit_reached"]:
            reached_caps.append("raw-result cap reached")
        if candidate_counts["limit_reached"]:
            reached_caps.append("candidate cap reached")
        cap_message = (
            f"; stopped at {' and '.join(reached_caps)}" if reached_caps else ""
        )
        self.stdout.write(
            f"Completed Brave pilot AgentRun {run.pk}: "
            f"{report.stats['requests']} request(s), "
            f"{report.stats['raw_results']} raw result(s), "
            f"{candidate_counts['created']} candidate(s){cap_message}."
        )
