from datetime import UTC, datetime
from typing import TypedDict

from apps.audit.models import AgentRun
from apps.audit.orchestration import (
    OrchestrationTask,
    PermanentTaskError,
    append_warnings,
    complete_step,
    fail_run,
    store_discovery_result,
)
from apps.discovery.providers import SimulatedCompanySource
from apps.discovery.retention_purge import run_retention_purge
from apps.discovery.schemas import DiscoveryRegion
from apps.discovery.services import DiscoveryService
from config.celery import app


class HealthCheckResult(TypedDict):
    status: str
    worker: str
    checked_at: str


@app.task(name="apps.discovery.tasks.health_check_task")
def health_check_task() -> HealthCheckResult:
    return {
        "status": "ok",
        "worker": "celery",
        "checked_at": datetime.now(UTC).isoformat(),
    }


@app.task(name="apps.discovery.tasks.purge_expired_source_data_task")
def purge_expired_source_data_task() -> dict[str, object]:
    from django.conf import settings

    run = run_retention_purge(
        dry_run=False,
        batch_size=settings.RETENTION_PURGE_BATCH_SIZE,
    )
    return {
        "status": run.status,
        "run_id": str(run.pk),
        "counts": run.counts,
    }


@app.task(
    bind=True,
    base=OrchestrationTask,
    name="apps.discovery.tasks.discover_company_batch_task",
)
def discover_company_batch_task(
    self: OrchestrationTask,
    run_id: str,
) -> dict[str, object]:
    from apps.enrichment.tasks import (
        _execute_idempotently,
        continue_after_discovery,
    )

    run = AgentRun.objects.get(pk=run_id)
    input_data = run.input_data
    campaign_segments = input_data.get("campaigns")
    region_values = input_data.get("regions")
    if not isinstance(campaign_segments, list) or not all(
        isinstance(segment, str) for segment in campaign_segments
    ):
        error = PermanentTaskError("AgentRun campaigns must be a list of strings.")
        fail_run(run_id, f"discovery:{run_id}", "discovery", error)
        raise error
    if not isinstance(region_values, list):
        error = PermanentTaskError("AgentRun regions must be a list.")
        fail_run(run_id, f"discovery:{run_id}", "discovery", error)
        raise error
    try:
        regions = [DiscoveryRegion(value) for value in region_values]
    except ValueError as exc:
        error = PermanentTaskError("AgentRun contains an invalid region.")
        fail_run(run_id, f"discovery:{run_id}", "discovery", error)
        raise error from exc

    def operation() -> dict[str, object]:
        stats = DiscoveryService().discover(
            regions=regions,
            campaign_segments=campaign_segments,
            limit=int(input_data.get("limit", 0)),
            dry_run=bool(input_data.get("dry_run")),
            company_source=SimulatedCompanySource(),
        )
        store_discovery_result(run_id, stats)
        counts = {
            name: value
            for name, value in stats.items()
            if isinstance(value, int) and not isinstance(value, bool)
        }
        warnings = []
        if input_data.get("mode") != "simulated":
            warnings.append(
                "Company discovery remains simulated; "
                "no live CompanySource is configured."
            )
        return {
            "step": "discovery",
            "counts": counts,
            "warnings": warnings,
        }

    result = _execute_idempotently(
        self,
        run_id,
        f"discovery:{run_id}",
        "discovery",
        operation,
    )
    try:
        complete_step(run_id, "discovery")
        if result.get("warnings"):
            append_warnings(run_id, result["warnings"])
        continue_after_discovery(run_id)
    except Exception as exc:
        fail_run(run_id, f"dispatch:discovery:{run_id}", "discovery", exc)
        raise
    return result


from apps.discovery.discovery_control import discovery_step_task  # noqa: E402,F401
from apps.discovery.odoo_export import (  # noqa: E402,F401
    export_odoo_batch_task,
    prepare_odoo_item_task,
)
