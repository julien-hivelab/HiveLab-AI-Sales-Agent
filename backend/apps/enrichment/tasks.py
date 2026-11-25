import logging
import random
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from celery import chord, group
from celery.exceptions import Ignore, SoftTimeLimitExceeded
from django.conf import settings
from django.db import OperationalError

from apps.audit.models import AgentRun
from apps.audit.orchestration import (
    MAX_AUTOMATIC_RETRIES,
    OrchestrationTask,
    PermanentTaskError,
    StaleTaskClaim,
    TransientTaskError,
    append_warnings,
    claim_task,
    complete_step,
    complete_task,
    fail_run,
    finalize_run,
    mark_task_retrying,
    set_step_status,
)
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.candidates import persist_search_candidates
from apps.discovery.pilot_limits import (
    reserve_enrichment_page,
)
from apps.discovery.pilot_queries import BRAVE_PILOT_MAX_RESULTS
from apps.discovery.providers import SimulatedWebSearchProvider
from apps.discovery.retention import (
    CANDIDATE_RETENTION_CATEGORIES,
    SourceRetentionError,
    get_approved_policy,
)
from apps.discovery.schemas import DiscoveryRegion
from apps.discovery.web_search import WebSearchService, create_web_search_provider
from apps.discovery.website_enrichment import (
    CompanyEnrichmentService,
    SimulatedWebsiteClient,
)
from apps.signals.services import SignalDetectionService
from config.celery import app

logger = logging.getLogger(__name__)


@app.task(
    bind=True,
    base=OrchestrationTask,
    name="apps.enrichment.tasks.search_campaigns_task",
)
def search_campaigns_task(self: OrchestrationTask, run_id: str) -> dict[str, object]:
    run = AgentRun.objects.get(pk=run_id)
    input_data = run.input_data
    campaigns = _string_list(input_data.get("campaigns"))
    regions = _regions(input_data.get("regions"))
    simulate = input_data.get("mode") == "simulated" or bool(input_data.get("dry_run"))

    def operation() -> dict[str, object]:
        provider = (
            SimulatedWebSearchProvider() if simulate else create_web_search_provider()
        )
        provider_name = getattr(
            provider,
            "provider_name",
            type(provider).__name__,
        )
        if provider_name == "brave":
            try:
                get_approved_policy(
                    "brave",
                    CANDIDATE_RETENTION_CATEGORIES,
                )
            except SourceRetentionError as exc:
                close = getattr(provider, "close", None)
                if callable(close):
                    close()
                raise PermanentTaskError(str(exc)) from exc
        try:
            request_limit = None
            query_limit = None
            result_limit = settings.WEB_SEARCH_MAX_RESULTS
            if provider_name == "brave":
                request_limit = min(
                    settings.WEB_SEARCH_MAX_REQUESTS,
                    settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
                )
                query_limit = min(
                    settings.WEB_SEARCH_MAX_QUERIES,
                    settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
                )
                result_limit = min(result_limit, BRAVE_PILOT_MAX_RESULTS)
            report = WebSearchService().search(
                campaign_segments=campaigns,
                regions=regions,
                provider=provider,
                max_queries=query_limit,
                max_requests=request_limit,
                max_results=result_limit,
                agent_run=run,
            )
            candidate_counts = (
                persist_search_candidates(agent_run=run, results=report.results)
                if not input_data.get("dry_run")
                else {"created": 0, "duplicates": 0, "limit_reached": 0}
            )
        finally:
            close = getattr(provider, "close", None)
            if callable(close):
                close()
        warnings = []
        if report.stats.get("queries_skipped_by_limit"):
            warnings.append(
                "Brave query limit reached; remaining queries were not selected."
            )
        if report.stats.get("request_limit_reached"):
            warnings.append("Brave request limit reached; remaining requests stopped.")
        if report.stats.get("result_limit_reached"):
            warnings.append(
                "Web search result limit reached; remaining results stopped."
            )
        if candidate_counts["limit_reached"]:
            warnings.append(
                "Candidate retention limit reached; remaining candidates "
                "were not saved."
            )
        for error in report.stats.get("errors", []):
            if not isinstance(error, dict):
                continue
            status_code = error.get("status_code")
            if error.get("retryable") is True:
                raise TransientTaskError(
                    "Web search provider encountered a transient error.",
                    retry_after=(
                        str(error["retry_after"])
                        if error.get("retry_after") is not None
                        else None
                    ),
                )
            if status_code == 429 or (
                isinstance(status_code, int) and status_code >= 500
            ):
                raise TransientTaskError(
                    f"Web search provider returned HTTP {status_code}.",
                    retry_after=(
                        str(error["retry_after"])
                        if error.get("retry_after") is not None
                        else None
                    ),
                )
            if isinstance(status_code, int) and status_code >= 400:
                raise PermanentTaskError(
                    f"Web search provider returned HTTP {status_code}."
                )
            warnings.append("Web search returned a provider error.")
        stats = report.stats
        return {
            "step": "web_search",
            "counts": {
                name: value
                for name, value in stats.items()
                if isinstance(value, int) and not isinstance(value, bool)
            }
            | {
                "candidates_created": candidate_counts["created"],
                "candidate_duplicates": candidate_counts["duplicates"],
                "candidate_limit_reached": candidate_counts["limit_reached"],
            },
            "warnings": warnings,
        }

    result = _execute_idempotently(
        self,
        run_id,
        f"web_search:{run_id}",
        "web_search",
        operation,
    )
    try:
        complete_step(run_id, "web_search")
        if result.get("warnings"):
            append_warnings(run_id, result["warnings"])
        _schedule_enrichment(run_id)
    except Exception as exc:
        fail_run(run_id, f"dispatch:enrichment:{run_id}", "website_enrichment", exc)
        raise
    return result


@app.task(
    bind=True,
    base=OrchestrationTask,
    name="apps.enrichment.tasks.enrich_company_task",
)
def enrich_company_task(
    self: OrchestrationTask,
    run_id: str,
    company_id: str,
) -> dict[str, object]:
    run = AgentRun.objects.get(pk=run_id)
    company = Company.objects.get(pk=company_id)
    simulation = run.input_data.get("mode") == "simulated"

    def operation() -> dict[str, object]:
        client = SimulatedWebsiteClient(company) if simulation else None
        report = CompanyEnrichmentService().enrich(
            [company],
            client=client,
            simulation=simulation,
            page_budget_callback=lambda: reserve_enrichment_page(run),
        )
        warnings = []
        for error in report.errors:
            if error.get("retryable") is True:
                raise TransientTaskError(
                    "Website enrichment encountered a transient HTTP error.",
                    retry_after=(
                        str(error["retry_after"])
                        if error.get("retry_after") is not None
                        else None
                    ),
                )
            status_code = error.get("status_code")
            if status_code == 429 or (
                isinstance(status_code, int) and status_code >= 500
            ):
                raise TransientTaskError(
                    f"Website enrichment returned HTTP {status_code}.",
                    retry_after=(
                        str(error["retry_after"])
                        if error.get("retry_after") is not None
                        else None
                    ),
                )
            warnings.append("A website page was skipped during enrichment.")
        return {
            "step": "website_enrichment",
            "counts": {
                name: value
                for name, value in report.stats.items()
                if isinstance(value, int) and not isinstance(value, bool)
            },
            "warnings": warnings,
        }

    return _execute_idempotently(
        self,
        run_id,
        f"enrich:{run_id}:{company_id}",
        "website_enrichment",
        operation,
    )


@app.task(
    bind=True,
    base=OrchestrationTask,
    name="apps.enrichment.tasks.detect_company_signals_task",
)
def detect_company_signals_task(
    self: OrchestrationTask,
    run_id: str,
    company_id: str,
    campaign_segment: str,
) -> dict[str, object]:
    run = AgentRun.objects.get(pk=run_id)
    company = Company.objects.get(pk=company_id)
    campaign = Campaign.objects.get(segment=campaign_segment, enabled=True)
    simulation = run.input_data.get("mode") == "simulated"

    def operation() -> dict[str, object]:
        report = SignalDetectionService().process(
            company=company,
            campaign=campaign,
            simulation=simulation,
        )
        return {
            "step": "signal_detection",
            "counts": report.stats,
            "warnings": (
                ["Some source records were rejected by signal validation."]
                if report.stats["records_rejected"] or report.stats["facts_rejected"]
                else []
            ),
        }

    return _execute_idempotently(
        self,
        run_id,
        f"signals:{run_id}:{company_id}:{campaign_segment}",
        "signal_detection",
        operation,
    )


@app.task(
    bind=True,
    base=OrchestrationTask,
    name="apps.enrichment.tasks.update_execution_statistics_task",
)
def update_execution_statistics_task(
    self: OrchestrationTask,
    run_id: str,
    step: str,
    finalize: bool = False,
) -> dict[str, object]:
    del self
    run = AgentRun.objects.get(pk=run_id)
    run_data = run.result_data if isinstance(run.result_data, dict) else {}
    steps = run_data.get("steps", {})
    step_data = steps.get(step, {}) if isinstance(steps, dict) else {}
    if not isinstance(step_data, dict) or step_data.get("status") not in {
        "disabled",
        "skipped",
    }:
        complete_step(run_id, step)
    if step == "website_enrichment":
        sources = _string_list(run.input_data.get("sources"))
        if run.input_data.get("dry_run"):
            set_step_status(run_id, "signal_detection", "skipped", current=False)
            finalize_run(run_id)
        elif "website" not in sources:
            set_step_status(run_id, "signal_detection", "disabled", current=False)
            finalize_run(run_id)
        elif "signals" not in sources:
            set_step_status(run_id, "signal_detection", "disabled", current=False)
            finalize_run(run_id)
        else:
            _schedule_signal_detection(run_id)
    elif step == "signal_detection" or finalize:
        if not finalize_run(run_id):
            logger.warning(
                "AgentRun finalization deferred because work remains run=%s",
                run_id,
            )
    return {"run_id": run_id, "step": step, "finalized": finalize}


def continue_after_discovery(run_id: str) -> None:
    run = AgentRun.objects.get(pk=run_id)
    if "web_search" in _string_list(run.input_data.get("sources")):
        set_step_status(run_id, "web_search", "pending")
        search_campaigns_task.apply_async(
            args=[run_id],
            queue="research",
        )
        return
    set_step_status(run_id, "web_search", "disabled", current=False)
    _schedule_enrichment(run_id)


def _schedule_enrichment(run_id: str) -> None:
    run = AgentRun.objects.get(pk=run_id)
    data = run.result_data if isinstance(run.result_data, dict) else {}
    if "website" not in _string_list(run.input_data.get("sources")):
        set_step_status(run_id, "website_enrichment", "disabled", current=False)
        set_step_status(run_id, "signal_detection", "disabled", current=False)
        update_execution_statistics_task.apply_async(
            args=[run_id, "website_enrichment", True],
            queue="research",
        )
        return
    if run.input_data.get("dry_run"):
        set_step_status(run_id, "website_enrichment", "skipped", current=False)
        set_step_status(run_id, "signal_detection", "skipped", current=False)
        update_execution_statistics_task.apply_async(
            args=[run_id, "website_enrichment", True],
            queue="research",
        )
        return

    company_ids = _string_list(data.get("company_ids"))
    if not company_ids:
        update_execution_statistics_task.apply_async(
            args=[run_id, "website_enrichment"],
            queue="research",
        )
        return

    set_step_status(run_id, "website_enrichment", "running")
    header = group(
        enrich_company_task.s(run_id, company_id) for company_id in company_ids
    )
    chord(header, update_execution_statistics_task.si(run_id, "website_enrichment"))(
        queue="research"
    )


def _schedule_signal_detection(run_id: str) -> None:
    run = AgentRun.objects.get(pk=run_id)
    data = run.result_data if isinstance(run.result_data, dict) else {}
    sources = _string_list(run.input_data.get("sources"))
    if "signals" not in sources or "website" not in sources:
        set_step_status(run_id, "signal_detection", "disabled", current=False)
        update_execution_statistics_task.apply_async(
            args=[run_id, "signal_detection", True],
            queue="research",
        )
        return

    company_campaigns = data.get("company_campaigns", {})
    if not isinstance(company_campaigns, dict):
        company_campaigns = {}
    signatures = []
    for company_id, campaigns in company_campaigns.items():
        if not isinstance(company_id, str) or not isinstance(campaigns, list):
            continue
        for campaign in campaigns:
            if isinstance(campaign, str):
                signatures.append(
                    detect_company_signals_task.s(run_id, company_id, campaign)
                )

    if not signatures:
        update_execution_statistics_task.apply_async(
            args=[run_id, "signal_detection", True],
            queue="research",
        )
        return
    set_step_status(run_id, "signal_detection", "running")
    chord(
        group(signatures),
        update_execution_statistics_task.si(
            run_id,
            "signal_detection",
            True,
        ),
    )(queue="research")


def _execute_idempotently(
    task: OrchestrationTask,
    run_id: str,
    key: str,
    step: str,
    operation: Any,
) -> dict[str, object]:
    claim = claim_task(run_id, key, step, task_name=task.name)
    if claim.status == "completed":
        return claim.result or {}
    if claim.status == "busy":
        error = TransientTaskError("An equivalent task is still running.")
        if task.request.retries >= MAX_AUTOMATIC_RETRIES:
            logger.warning(
                "Ignoring duplicate task after retry limit run=%s task=%s",
                run_id,
                task.name,
            )
            raise Ignore()
        raise task.retry(
            exc=error,
            countdown=max(1, claim.retry_after_seconds),
            max_retries=MAX_AUTOMATIC_RETRIES,
        )
    if claim.lease_generation is None:
        raise RuntimeError("Claimed task is missing its lease generation.")
    lease_generation = claim.lease_generation
    try:
        result = operation()
    except (TransientTaskError, ConnectionError, TimeoutError, OperationalError) as exc:
        error = (
            exc
            if isinstance(exc, TransientTaskError)
            else TransientTaskError(f"Transient {type(exc).__name__}.")
        )
        return _retry_task(
            task,
            run_id,
            key,
            step,
            error,
            lease_generation,
        )
    except SoftTimeLimitExceeded:
        return _retry_task(
            task,
            run_id,
            key,
            step,
            TransientTaskError("Task exceeded its soft time limit."),
            lease_generation,
        )
    except Exception as exc:
        try:
            fail_run(
                run_id,
                key,
                step,
                exc,
                lease_generation=lease_generation,
            )
        except StaleTaskClaim:
            logger.info(
                "Ignoring failure from stale task owner run=%s task=%s",
                run_id,
                task.name,
            )
            raise Ignore() from exc
        logger.error(
            "Agent task failed run=%s task=%s error_type=%s",
            run_id,
            task.name,
            type(exc).__name__,
        )
        raise
    result["step"] = step
    try:
        return complete_task(
            run_id,
            key,
            result,
            lease_generation=lease_generation,
        )
    except StaleTaskClaim as exc:
        logger.info(
            "Ignoring result from stale task owner run=%s task=%s",
            run_id,
            task.name,
        )
        raise Ignore() from exc


def _retry_task(
    task: OrchestrationTask,
    run_id: str,
    key: str,
    step: str,
    error: TransientTaskError,
    lease_generation: int,
) -> dict[str, object]:
    try:
        mark_task_retrying(
            run_id,
            key,
            error,
            lease_generation=lease_generation,
        )
    except StaleTaskClaim as exc:
        logger.info(
            "Ignoring retry from stale task owner run=%s task=%s",
            run_id,
            task.name,
        )
        raise Ignore() from exc
    if task.request.retries >= MAX_AUTOMATIC_RETRIES:
        try:
            fail_run(
                run_id,
                key,
                step,
                error,
                lease_generation=lease_generation,
            )
        except StaleTaskClaim as exc:
            logger.info(
                "Ignoring exhausted retry from stale task owner run=%s task=%s",
                run_id,
                task.name,
            )
            raise Ignore() from exc
        logger.error(
            "Agent task exhausted retries run=%s task=%s",
            run_id,
            task.name,
        )
        raise error
    countdown = _retry_countdown(task.request.retries, error.retry_after)
    raise task.retry(
        exc=error,
        countdown=countdown,
        max_retries=MAX_AUTOMATIC_RETRIES,
    )


def _retry_countdown(retries: int, retry_after: str | None) -> float:
    exponential = min(5 * (2**retries), 60)
    countdown = exponential + random.uniform(0, exponential * 0.25)
    if retry_after:
        try:
            requested_delay = max(0.0, float(retry_after))
        except ValueError:
            try:
                retry_time = parsedate_to_datetime(retry_after)
                if retry_time.tzinfo is None:
                    retry_time = retry_time.replace(tzinfo=UTC)
                requested_delay = max(
                    0.0,
                    (retry_time - datetime.now(UTC)).total_seconds(),
                )
            except (TypeError, ValueError, OverflowError):
                requested_delay = 0.0
        countdown = max(countdown, requested_delay)
    return countdown


def _regions(values: object) -> list[DiscoveryRegion]:
    if not isinstance(values, list):
        raise PermanentTaskError("AgentRun regions must be a list.")
    try:
        return [DiscoveryRegion(value) for value in values]
    except ValueError as exc:
        raise PermanentTaskError("AgentRun contains an invalid region.") from exc


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]
