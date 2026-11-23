import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta

from celery import Task
from celery.exceptions import SoftTimeLimitExceeded
from django.db import OperationalError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.audit.models import AgentRun

TASK_LEASE_SECONDS = 360
MAX_AUTOMATIC_RETRIES = 3
TERMINAL_STEP_STATUSES = {"completed", "skipped", "disabled"}
SECRET_VALUE_RE = re.compile(
    r"(?i)(api[_-]?key|token|password|authorization)\s*[:=]\s*\S+"
)


class OrchestrationError(RuntimeError):
    pass


class OrchestrationTask(Task):
    abstract = True
    max_retries = MAX_AUTOMATIC_RETRIES
    default_retry_delay = 5
    acks_late = True
    reject_on_worker_lost = True
    autoretry_for = (
        ConnectionError,
        OperationalError,
        SoftTimeLimitExceeded,
        TimeoutError,
    )
    retry_backoff = True
    retry_backoff_max = 60
    retry_jitter = True

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        run_id = kwargs.get("run_id")
        if run_id is None and args:
            run_id = args[0]
        if not isinstance(run_id, str):
            return
        run = AgentRun.objects.filter(pk=run_id).first()
        if run is None or run.status == AgentRun.Status.COMPLETED:
            return
        data = run.result_data if isinstance(run.result_data, dict) else {}
        step = data.get("current_step")
        if not isinstance(step, str) or step not in {
            "discovery",
            "web_search",
            "website_enrichment",
            "signal_detection",
        }:
            step = "failed"
        fail_run(
            run_id,
            f"celery_failure:{self.name}:{task_id}",
            step,
            exc,
        )


class TransientTaskError(OrchestrationError):
    def __init__(
        self,
        message: str,
        *,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class PermanentTaskError(OrchestrationError):
    pass


class StaleTaskClaim(OrchestrationError):
    pass


@dataclass(frozen=True)
class TaskClaim:
    status: str
    result: dict[str, object] | None = None
    retry_after_seconds: int = 0
    lease_generation: int | None = None


def new_run_state(sources: list[str]) -> dict[str, object]:
    steps = {
        "discovery": {"status": "pending", "counters": {}},
        "web_search": {"status": "pending", "counters": {}},
        "website_enrichment": {"status": "pending", "counters": {}},
        "signal_detection": {"status": "pending", "counters": {}},
    }
    if "web_search" not in sources:
        steps["web_search"]["status"] = "disabled"
    if "website" not in sources:
        steps["website_enrichment"]["status"] = "disabled"
        steps["signal_detection"]["status"] = "disabled"
    elif "signals" not in sources:
        steps["signal_detection"]["status"] = "disabled"
    return {
        "current_step": "queued",
        "steps": steps,
        "task_ledger": {},
        "company_ids": [],
        "company_campaigns": {},
        "warnings": [],
        "errors": [],
    }


def claim_task(
    run_id: str,
    key: str,
    step: str,
    task_name: str | None = None,
) -> TaskClaim:
    now = timezone.now()
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        ledger = _mapping(data, "task_ledger")
        entry = ledger.get(key)
        if isinstance(entry, dict):
            if entry.get("status") == "completed":
                result = entry.get("result")
                return TaskClaim(
                    status="completed",
                    result=result if isinstance(result, dict) else {},
                )
        if run.status == AgentRun.Status.COMPLETED:
            raise OrchestrationError("A completed AgentRun cannot accept more work.")
        if run.status == AgentRun.Status.FAILED:
            raise OrchestrationError("A failed AgentRun must be resumed explicitly.")
        if isinstance(entry, dict):
            if entry.get("status") == "running":
                lease_until = parse_datetime(str(entry.get("lease_until", "")))
                if lease_until is not None and lease_until > now:
                    return TaskClaim(
                        status="busy",
                        retry_after_seconds=max(
                            1,
                            int((lease_until - now).total_seconds()),
                        ),
                    )

        attempts = 0
        if isinstance(entry, dict):
            attempts = int(entry.get("attempts", 0))
        lease_generation = attempts + 1
        ledger[key] = {
            "step": step,
            "task_name": task_name,
            "status": "running",
            "attempts": lease_generation,
            "lease_generation": lease_generation,
            "started_at": now.isoformat(),
            "lease_until": (now + timedelta(seconds=TASK_LEASE_SECONDS)).isoformat(),
        }
        data["current_step"] = step
        steps = _mapping(data, "steps")
        step_data = steps.setdefault(step, {"status": "pending", "counters": {}})
        step_data["status"] = "running"
        run.result_data = data
        run.status = AgentRun.Status.RUNNING
        run.started_at = run.started_at or now
        run.finished_at = None
        run.error_message = ""
        run.save(
            update_fields=[
                "result_data",
                "status",
                "started_at",
                "finished_at",
                "error_message",
            ]
        )
    return TaskClaim(status="claimed", lease_generation=lease_generation)


def complete_task(
    run_id: str,
    key: str,
    result: dict[str, object],
    *,
    lease_generation: int,
) -> dict[str, object]:
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        ledger = _mapping(data, "task_ledger")
        entry = ledger.get(key)
        if isinstance(entry, dict) and entry.get("status") == "completed":
            saved_result = entry.get("result")
            return saved_result if isinstance(saved_result, dict) else {}
        if (
            not isinstance(entry, dict)
            or entry.get("status") != "running"
            or entry.get("lease_generation") != lease_generation
        ):
            raise StaleTaskClaim("Task no longer owns the current lease.")

        step = str(result.get("step") or (entry or {}).get("step", "unknown"))
        stored_result = deepcopy(result)
        stored_result.pop("step", None)
        ledger[key] = {
            **(entry if isinstance(entry, dict) else {}),
            "step": step,
            "status": "completed",
            "completed_at": timezone.now().isoformat(),
            "result": stored_result,
        }
        ledger[key].pop("lease_until", None)
        steps = _mapping(data, "steps")
        step_data = steps.setdefault(step, {"status": "running", "counters": {}})
        counters = _mapping(step_data, "counters")
        step_data["tasks_completed"] = int(step_data.get("tasks_completed", 0)) + 1
        for name, value in _mapping(stored_result, "counts").items():
            if isinstance(value, int) and not isinstance(value, bool):
                counters[name] = int(counters.get(name, 0)) + value
        for warning in stored_result.get("warnings", []):
            if isinstance(warning, str) and warning not in data["warnings"]:
                data["warnings"].append(warning)
        run.result_data = data
        run.save(update_fields=["result_data"])
        return stored_result


def mark_task_retrying(
    run_id: str,
    key: str,
    error: Exception,
    *,
    lease_generation: int,
) -> None:
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        ledger = _mapping(data, "task_ledger")
        entry = ledger.get(key)
        if (
            not isinstance(entry, dict)
            or entry.get("status") != "running"
            or entry.get("lease_generation") != lease_generation
        ):
            raise StaleTaskClaim("Task no longer owns the current lease.")
        entry["status"] = "retrying"
        entry["last_error"] = safe_error(error)
        entry.pop("lease_until", None)
        run.result_data = data
        run.save(update_fields=["result_data"])


def fail_run(
    run_id: str,
    key: str,
    step: str,
    error: Exception,
    *,
    lease_generation: int | None = None,
) -> bool:
    message = safe_error(error)
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().filter(pk=run_id).first()
        if run is None:
            return False
        if run.status in {AgentRun.Status.COMPLETED, AgentRun.Status.FAILED}:
            return False
        data = _result_data(run)
        ledger = _mapping(data, "task_ledger")
        entry = ledger.get(key)
        if lease_generation is not None and (
            not isinstance(entry, dict)
            or entry.get("status") != "running"
            or entry.get("lease_generation") != lease_generation
        ):
            raise StaleTaskClaim("Task no longer owns the current lease.")
        attempts = int(entry.get("attempts", 1)) if isinstance(entry, dict) else 1
        ledger[key] = {
            **(entry if isinstance(entry, dict) else {}),
            "step": step,
            "status": "failed",
            "attempts": attempts,
            "error": message,
            "failed_at": timezone.now().isoformat(),
        }
        ledger[key].pop("lease_until", None)
        steps = _mapping(data, "steps")
        step_data = steps.setdefault(step, {"status": "pending", "counters": {}})
        step_data["status"] = "failed"
        errors = data.setdefault("errors", [])
        if isinstance(errors, list):
            error_record = {"task": key, "error": message}
            if error_record not in errors:
                errors.append(error_record)
        data["current_step"] = step
        run.result_data = data
        run.status = AgentRun.Status.FAILED
        run.finished_at = timezone.now()
        run.error_message = message
        run.save(
            update_fields=[
                "result_data",
                "status",
                "finished_at",
                "error_message",
            ]
        )
        return True


def set_step_status(
    run_id: str,
    step: str,
    status: str,
    *,
    current: bool = True,
) -> None:
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        steps = _mapping(data, "steps")
        step_data = steps.setdefault(step, {"status": "pending", "counters": {}})
        step_data["status"] = status
        if current:
            data["current_step"] = step
        run.result_data = data
        run.save(update_fields=["result_data"])


def store_discovery_result(
    run_id: str,
    stats: dict[str, object],
) -> None:
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        company_ids = stats.get("company_ids", [])
        company_campaigns = stats.get("company_campaigns", {})
        data["company_ids"] = company_ids if isinstance(company_ids, list) else []
        data["company_campaigns"] = (
            company_campaigns if isinstance(company_campaigns, dict) else {}
        )
        data["discovery"] = stats
        run.result_data = data
        run.save(update_fields=["result_data"])


def append_warnings(run_id: str, warnings: list[str]) -> None:
    if not warnings:
        return
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        current = data.setdefault("warnings", [])
        if isinstance(current, list):
            current.extend(item for item in warnings if item not in current)
        run.result_data = data
        run.save(update_fields=["result_data"])


def complete_step(run_id: str, step: str) -> None:
    set_step_status(run_id, step, "completed", current=False)


def finalize_run(run_id: str) -> bool:
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        steps = _mapping(data, "steps")
        if any(
            not isinstance(value, dict)
            or value.get("status") not in TERMINAL_STEP_STATUSES
            for value in steps.values()
        ):
            return False
        ledger = _mapping(data, "task_ledger")
        if any(
            not isinstance(entry, dict) or entry.get("status") != "completed"
            for entry in ledger.values()
        ):
            return False
        data["current_step"] = "completed"
        run.result_data = data
        run.status = AgentRun.Status.COMPLETED
        run.finished_at = timezone.now()
        run.error_message = ""
        run.save(
            update_fields=["result_data", "status", "finished_at", "error_message"]
        )
        return True


def reset_run_for_resume(run_id: str) -> None:
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        data = _result_data(run)
        if run.status == AgentRun.Status.COMPLETED:
            raise OrchestrationError("A completed AgentRun cannot be resumed.")
        ledger = _mapping(data, "task_ledger")
        now = timezone.now()
        if run.status == AgentRun.Status.RUNNING:
            for entry in ledger.values():
                if not isinstance(entry, dict):
                    continue
                if entry.get("status") == "retrying":
                    raise OrchestrationError(
                        "A Celery retry is still pending; do not resume this run yet."
                    )
                if entry.get("status") == "running":
                    lease_until = parse_datetime(str(entry.get("lease_until", "")))
                    if lease_until is not None and lease_until > now:
                        raise OrchestrationError(
                            "An AgentRun task still has an active lease."
                        )
        for key, entry in list(ledger.items()):
            if key.startswith("dispatch:"):
                del ledger[key]
                continue
            if isinstance(entry, dict) and entry.get("status") != "completed":
                entry["status"] = "retrying"
                entry.pop("lease_until", None)
                entry.pop("error", None)
        steps = _mapping(data, "steps")
        for step in steps.values():
            if isinstance(step, dict) and step.get("status") not in {
                "completed",
                "disabled",
                "skipped",
            }:
                step["status"] = "pending"
        data["current_step"] = "queued"
        run.result_data = data
        run.status = AgentRun.Status.PENDING
        run.finished_at = None
        run.error_message = ""
        run.save(
            update_fields=[
                "result_data",
                "status",
                "finished_at",
                "error_message",
            ]
        )


def safe_error(error: Exception) -> str:
    message = SECRET_VALUE_RE.sub(r"\1=[REDACTED]", str(error))
    return f"{type(error).__name__}: {message[:400]}"


def _result_data(run: AgentRun) -> dict[str, object]:
    return deepcopy(run.result_data) if isinstance(run.result_data, dict) else {}


def _mapping(data: dict[str, object], key: str) -> dict[str, object]:
    value = data.get(key)
    if isinstance(value, dict):
        return value
    result: dict[str, object] = {}
    data[key] = result
    return result
