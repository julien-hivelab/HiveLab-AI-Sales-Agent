import json
import os
import re
import subprocess
import time
import uuid
from datetime import timedelta
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from celery.contrib.testing.worker import start_worker
from django.core.management import call_command
from django.db import connection, transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.audit.orchestration import (
    SECRET_VALUE_RE,
    TASK_LEASE_SECONDS,
    OrchestrationTask,
    StaleTaskClaim,
    TransientTaskError,
    claim_task,
    complete_step,
    complete_task,
    fail_run,
    finalize_run,
    mark_task_retrying,
    new_run_state,
)
from apps.companies.models import Company
from apps.discovery.management.commands.orchestrate_discovery import SOURCE_CHOICES
from apps.discovery.models import DataSource, EstablishmentUnit, SourceRecord
from apps.enrichment.tasks import _execute_idempotently, enrich_company_task
from apps.signals.models import CompanySignal
from config.celery import app

pytestmark = pytest.mark.django_db(transaction=True)

RUN_ID_PATTERN = re.compile(
    r"Queued AgentRun ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\."
)

DEVELOPMENT_REDIS_DATABASES = {"0", "1"}


def _require_isolated_redis_databases(
    broker_url: str,
    result_backend: str,
) -> None:
    parsed_urls = (urlsplit(broker_url), urlsplit(result_backend))
    if any(
        parsed.scheme not in {"redis", "rediss"} or not parsed.hostname
        for parsed in parsed_urls
    ):
        raise ValueError(
            "Redis integration tests require Redis broker and backend URLs."
        )

    databases = tuple((parsed.path.strip("/") or "0") for parsed in parsed_urls)
    if (
        any(not database.isdecimal() for database in databases)
        or any(database in DEVELOPMENT_REDIS_DATABASES for database in databases)
        or databases[0] == databases[1]
    ):
        raise ValueError(
            "Redis integration tests require distinct non-development databases."
        )


@app.task(
    bind=True,
    base=OrchestrationTask,
    name="apps.tests.tasks.orchestration_probe_task",
)
def orchestration_probe_task(self, run_id: str, mode: str = "success"):
    def operation():
        with transaction.atomic():
            run = AgentRun.objects.select_for_update().get(pk=run_id)
            data = dict(run.result_data)
            attempts = int(data.get("probe_attempts", 0)) + 1
            data["probe_attempts"] = attempts
            data["probe_effects"] = list(set(data.get("probe_effects", [])) | {"once"})
            run.result_data = data
            run.save(update_fields=["result_data"])
        if mode == "concurrent":
            time.sleep(0.2)
        if mode == "crash_hold" and attempts == 1:
            time.sleep(120)
        if mode == "transient" and attempts == 1:
            raise TransientTaskError("transient test failure", retry_after="0")
        if mode == "permanent":
            from apps.audit.orchestration import PermanentTaskError

            raise PermanentTaskError("permanent test failure")
        return {"step": "probe", "counts": {"probe_operations": 1}}

    result = _execute_idempotently(
        self,
        run_id,
        f"probe:{run_id}",
        "probe",
        operation,
    )
    complete_step(run_id, "probe")
    finalize_run(run_id)
    return result


@pytest.fixture
def redis_celery_worker():
    if os.environ.get("S2_CELERY_INTEGRATION") != "1":
        pytest.skip("Set S2_CELERY_INTEGRATION=1 to run Redis worker tests.")
    try:
        _require_isolated_redis_databases(
            str(app.conf.broker_url),
            str(app.conf.result_backend),
        )
    except ValueError as exc:
        pytest.fail(str(exc), pytrace=False)
    with start_worker(
        app,
        pool="threads",
        concurrency=4,
        queues=["discovery", "research"],
        perform_ping_check=False,
        loglevel="WARNING",
    ):
        yield


def test_redis_integration_guard_rejects_development_databases():
    with pytest.raises(ValueError, match="distinct non-development"):
        _require_isolated_redis_databases(
            "redis://redis:6379/0",
            "redis://redis:6379/1",
        )

    _require_isolated_redis_databases(
        "redis://redis:6379/14",
        "redis://redis:6379/15",
    )


def _wait_for_run(run_id: str, timeout: float = 45) -> AgentRun:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = AgentRun.objects.get(pk=run_id)
        if run.status in {AgentRun.Status.COMPLETED, AgentRun.Status.FAILED}:
            return run
        time.sleep(0.1)
    raise AssertionError(f"AgentRun {run_id} did not finish in {timeout} seconds.")


def _launch_run(**options) -> AgentRun:
    output = StringIO()
    call_command("orchestrate_discovery", stdout=output, **options)
    match = RUN_ID_PATTERN.search(output.getvalue())
    assert match is not None, output.getvalue()
    return AgentRun.objects.get(pk=match.group(1))


def _probe_run() -> AgentRun:
    state = new_run_state(["discovery"])
    state["steps"] = {"probe": {"status": "pending", "counters": {}}}
    return AgentRun.objects.create(
        workflow_type="test_probe",
        status=AgentRun.Status.PENDING,
        result_data=state,
    )


def _crash_worker_code() -> str:
    return """
import django
django.setup()
import time
from django.db import transaction
from apps.audit.models import AgentRun
from apps.audit.orchestration import (
    OrchestrationTask,
    complete_step,
    finalize_run,
)
from apps.enrichment.tasks import _execute_idempotently
from config.celery import app

def orchestration_probe_task(self, run_id, mode="success"):
    def operation():
        with transaction.atomic():
            run = AgentRun.objects.select_for_update().get(pk=run_id)
            data = dict(run.result_data)
            attempts = int(data.get("probe_attempts", 0)) + 1
            data["probe_attempts"] = attempts
            data["probe_effects"] = list(
                set(data.get("probe_effects", [])) | {"once"}
            )
            run.result_data = data
            run.save(update_fields=["result_data"])
        if mode == "crash_hold" and attempts == 1:
            time.sleep(120)
        return {"step": "probe", "counts": {"probe_operations": 1}}

    result = _execute_idempotently(
        self, run_id, f"probe:{run_id}", "probe", operation
    )
    complete_step(run_id, "probe")
    finalize_run(run_id)
    return result

app.task(
    bind=True,
    base=OrchestrationTask,
    name="apps.tests.tasks.orchestration_probe_task",
)(orchestration_probe_task)
from apps.audit import orchestration
orchestration.TASK_LEASE_SECONDS = 5
app.conf.update(
    broker_transport_options={
        "visibility_timeout": 8,
        "unacked_restore_interval": 1,
        "unacked_restore_throttle": 1,
    },
    result_backend_transport_options={"visibility_timeout": 8},
    visibility_timeout=8,
)
app.worker_main([
    "worker",
    "--pool=solo",
    "--queues=discovery",
    "--hostname=s2-crash-audit@%h",
    "--loglevel=INFO",
    "--without-mingle",
    "--without-gossip",
    "--without-heartbeat",
])
"""


def _start_crash_worker(database_name: str) -> str:
    root = Path(__file__).resolve().parents[3]
    backend = Path(__file__).resolve().parents[2]
    image = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{.Image}}",
            "hivelab-sales-agent-api-1",
        ],
        capture_output=True,
        check=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    container_name = f"hivelab-audit-crash-worker-{uuid.uuid4().hex[:12]}"
    subprocess.run(
        [
            "docker",
            "run",
            "--detach",
            "--name",
            container_name,
            "--network",
            "hivelab-sales-agent_default",
            "--env-file",
            str(root / ".env"),
            "--volume",
            f"{backend}:/app/backend:ro",
            "--workdir",
            "/app/backend",
            "--env",
            "DB_ENGINE=postgresql",
            "--env",
            f"POSTGRES_DB={database_name}",
            "--env",
            "POSTGRES_HOST=postgres",
            "--env",
            "POSTGRES_PORT=5432",
            "--env",
            "CELERY_BROKER_URL=redis://hivelab-audit-redis:6379/0",
            "--env",
            "CELERY_RESULT_BACKEND=redis://hivelab-audit-redis:6379/1",
            image,
            "python",
            "-c",
            _crash_worker_code(),
        ],
        capture_output=True,
        check=True,
        text=True,
        timeout=30,
    )
    return container_name


def _read_crash_worker_output(container_name: str) -> str:
    result = subprocess.run(
        ["docker", "logs", container_name],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )
    text = result.stdout + result.stderr
    return SECRET_VALUE_RE.sub(r"\1=[REDACTED]", text)[-2000:]


def _wait_for_crash_worker(
    container_name: str,
    timeout: float = 20,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        running = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}", container_name],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
        if running.returncode != 0 or running.stdout.strip() != "true":
            raise AssertionError(
                "The isolated crash-test worker exited during startup.\n"
                + _read_crash_worker_output(container_name)
            )
        if " ready." in _read_crash_worker_output(container_name):
            return
        time.sleep(0.2)
    raise AssertionError(
        "The isolated crash-test worker did not become ready.\n"
        + _read_crash_worker_output(container_name)
    )


def _kill_crash_worker(container_name: str) -> None:
    running = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Running}}", container_name],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )
    if running.returncode != 0 or running.stdout.strip() != "true":
        return
    subprocess.run(
        ["docker", "kill", "--signal", "KILL", container_name],
        capture_output=True,
        check=True,
        text=True,
        timeout=10,
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        running = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}", container_name],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
        if running.returncode != 0 or running.stdout.strip() != "true":
            return
        time.sleep(0.1)
    raise AssertionError("The isolated crash-test worker did not stop.")


def test_real_redis_orchestration_dry_run_resume_and_retry(
    redis_celery_worker,
    monkeypatch,
):
    def unexpected_provider(*args, **kwargs):
        raise AssertionError("A real web-search provider must not be used.")

    def unexpected_http_client(*args, **kwargs):
        raise AssertionError("A real website HTTP client must not be used.")

    monkeypatch.setattr(
        "apps.enrichment.tasks.create_web_search_provider",
        unexpected_provider,
    )
    monkeypatch.setattr(
        "apps.discovery.website_enrichment.SafeWebsiteHttpClient",
        unexpected_http_client,
    )
    monkeypatch.setattr(
        "apps.audit.orchestration.TASK_LEASE_SECONDS",
        2,
    )
    monkeypatch.setattr(
        "apps.enrichment.tasks._retry_countdown",
        lambda retries, retry_after: 0.01,
    )

    call_command("seed_campaigns", verbosity=0)
    run = _launch_run(
        campaign=["odoo", "retail", "industry"],
        region=["wallonia", "brussels"],
        limit=20,
        sources=list(SOURCE_CHOICES),
        mode="simulated",
        dry_run=False,
    )
    run = _wait_for_run(str(run.pk))
    assert run.status == AgentRun.Status.COMPLETED, run.error_message
    assert run.result_data["steps"]["discovery"]["status"] == "completed"
    assert run.result_data["steps"]["web_search"]["status"] == "completed"
    assert run.result_data["steps"]["website_enrichment"]["status"] == "completed"
    assert run.result_data["steps"]["signal_detection"]["status"] == "completed"
    assert run.result_data["steps"]["discovery"]["tasks_completed"] == 1
    assert (
        run.result_data["steps"]["website_enrichment"]["counters"]["pages_fetched"] > 0
    )
    assert len(run.result_data["company_ids"]) >= 3
    assert Company.objects.count() >= 3
    assert EstablishmentUnit.objects.exists()
    assert DataSource.objects.filter(source_type="simulated_website").exists()
    assert SourceRecord.objects.filter(source__source_type="simulated_website").exists()
    assert CompanySignal.objects.exists()
    assert not CompanySignal.objects.exclude(
        verification_status=CompanySignal.VerificationStatus.UNVERIFIED
    ).exists()
    task_names = [
        entry.get("task_name")
        for entry in run.result_data["task_ledger"].values()
        if isinstance(entry, dict)
    ]
    assert all(
        not task_name or not task_name.startswith("apps.outreach")
        for task_name in task_names
    )
    assert all(
        not task_name or "email" not in task_name.casefold() for task_name in task_names
    )
    status_output = StringIO()
    call_command("orchestrate_discovery", status=run.pk, stdout=status_output)
    assert json.loads(status_output.getvalue())["status"] == AgentRun.Status.COMPLETED

    first_run_counts = {
        "companies": Company.objects.count(),
        "units": EstablishmentUnit.objects.count(),
        "data_sources": DataSource.objects.count(),
        "source_records": SourceRecord.objects.count(),
        "signals": CompanySignal.objects.count(),
    }
    repeated = _launch_run(
        campaign=["odoo", "retail", "industry"],
        region=["wallonia", "brussels"],
        limit=20,
        sources=list(SOURCE_CHOICES),
        mode="simulated",
        dry_run=False,
    )
    repeated = _wait_for_run(str(repeated.pk))
    assert repeated.status == AgentRun.Status.COMPLETED, repeated.error_message
    assert Company.objects.count() == first_run_counts["companies"]
    assert EstablishmentUnit.objects.count() == first_run_counts["units"]
    assert DataSource.objects.count() == first_run_counts["data_sources"]
    assert SourceRecord.objects.count() == first_run_counts["source_records"]
    assert CompanySignal.objects.count() == first_run_counts["signals"]
    assert repeated.result_data["steps"]["discovery"]["counters"]["created"] == 0
    assert (
        repeated.result_data["steps"]["website_enrichment"]["counters"][
            "records_created"
        ]
        == 0
    )
    assert (
        repeated.result_data["steps"]["signal_detection"]["counters"]["signals_created"]
        == 0
    )

    company_count = Company.objects.count()
    unit_count = EstablishmentUnit.objects.count()
    data_source_count = DataSource.objects.count()
    source_record_count = SourceRecord.objects.count()
    signal_count = CompanySignal.objects.count()
    first_company_id = run.result_data["company_ids"][0]

    duplicate = enrich_company_task.apply_async(
        args=[str(run.pk), first_company_id],
        queue="research",
    )
    duplicate.get(timeout=15)
    run.refresh_from_db()
    assert run.result_data["steps"]["website_enrichment"]["tasks_completed"] == len(
        run.result_data["company_ids"]
    )
    assert Company.objects.count() == company_count
    assert EstablishmentUnit.objects.count() == unit_count
    assert DataSource.objects.count() == data_source_count
    assert SourceRecord.objects.count() == source_record_count
    assert CompanySignal.objects.count() == signal_count

    dry_run = _launch_run(
        campaign=["odoo"],
        region=["wallonia", "brussels"],
        limit=20,
        sources=list(SOURCE_CHOICES),
        mode="simulated",
        dry_run=True,
    )
    dry_run = _wait_for_run(str(dry_run.pk))
    assert dry_run.status == AgentRun.Status.COMPLETED, dry_run.error_message
    assert dry_run.result_data["steps"]["website_enrichment"]["status"] == "skipped"
    assert dry_run.result_data["steps"]["signal_detection"]["status"] == "skipped"
    assert Company.objects.count() == company_count
    assert EstablishmentUnit.objects.count() == unit_count
    assert DataSource.objects.count() == data_source_count
    assert SourceRecord.objects.count() == source_record_count
    assert CompanySignal.objects.count() == signal_count

    interrupted = AgentRun.objects.create(
        workflow_type="discovery_orchestration",
        status=AgentRun.Status.RUNNING,
        input_data={
            "campaigns": ["odoo"],
            "regions": ["wallonia", "brussels"],
            "limit": 20,
            "sources": list(SOURCE_CHOICES),
            "mode": "simulated",
            "dry_run": False,
        },
        result_data=new_run_state(list(SOURCE_CHOICES)),
    )
    claim_task(str(interrupted.pk), f"discovery:{interrupted.pk}", "discovery")
    with transaction.atomic():
        interrupted = AgentRun.objects.select_for_update().get(pk=interrupted.pk)
        interrupted.result_data["task_ledger"][f"discovery:{interrupted.pk}"][
            "lease_until"
        ] = (timezone.now() - timedelta(seconds=1)).isoformat()
        interrupted.save(update_fields=["result_data"])
    call_command("orchestrate_discovery", resume=interrupted.pk, stdout=StringIO())
    interrupted = _wait_for_run(str(interrupted.pk))
    assert interrupted.status == AgentRun.Status.COMPLETED, interrupted.error_message
    assert Company.objects.count() == company_count
    assert SourceRecord.objects.count() == source_record_count

    probe = _probe_run()
    transient_result = orchestration_probe_task.apply_async(
        args=[str(probe.pk), "transient"],
        queue="discovery",
    )
    transient_result.get(timeout=15)
    probe.refresh_from_db()
    assert probe.result_data["probe_attempts"] == 2
    assert (
        probe.result_data["task_ledger"][f"probe:{probe.pk}"]["status"] == "completed"
    )

    crash_probe = _probe_run()
    claim_task(str(crash_probe.pk), f"probe:{crash_probe.pk}", "probe")
    with transaction.atomic():
        crash_probe = AgentRun.objects.select_for_update().get(pk=crash_probe.pk)
        crash_probe.result_data["task_ledger"][f"probe:{crash_probe.pk}"][
            "lease_until"
        ] = (timezone.now() - timedelta(seconds=1)).isoformat()
        crash_probe.save(update_fields=["result_data"])
    crash_result = orchestration_probe_task.apply_async(
        args=[str(crash_probe.pk), "success"],
        queue="discovery",
    )
    crash_result.get(timeout=15)
    crash_probe.refresh_from_db()
    assert crash_probe.result_data["probe_attempts"] == 1
    assert (
        crash_probe.result_data["task_ledger"][f"probe:{crash_probe.pk}"]["attempts"]
        == 2
    )

    concurrent = _probe_run()
    concurrent_results = [
        orchestration_probe_task.apply_async(
            args=[str(concurrent.pk), "concurrent"],
            queue="discovery",
        )
        for _ in range(2)
    ]
    for result in concurrent_results:
        result.get(timeout=15)
    concurrent.refresh_from_db()
    assert concurrent.result_data["probe_attempts"] == 1
    assert concurrent.result_data["steps"]["probe"]["tasks_completed"] == 1

    permanent = _probe_run()
    permanent_result = orchestration_probe_task.apply_async(
        args=[str(permanent.pk), "permanent"],
        queue="discovery",
    )
    permanent_result.get(timeout=15, propagate=False)
    permanent.refresh_from_db()
    assert permanent.status == AgentRun.Status.FAILED
    assert permanent.result_data["probe_attempts"] == 1


def test_real_worker_crash_redelivers_without_duplicate_effects():
    if os.environ.get("S2_CELERY_CRASH_INTEGRATION") != "1":
        pytest.skip("Set S2_CELERY_CRASH_INTEGRATION=1 to run the process-crash test.")
    root = Path(__file__).resolve().parents[3]
    if not (root / ".env").is_file():
        pytest.skip("The Docker crash test requires the project's .env file.")
    if (
        subprocess.run(
            ["docker", "info"],
            capture_output=True,
            check=False,
            timeout=10,
        ).returncode
        != 0
    ):
        pytest.skip("The Docker daemon is unavailable for the isolated crash test.")

    database = connection.settings_dict
    assert str(database["NAME"]).startswith("test_"), (
        "The worker-crash test must use pytest's isolated PostgreSQL test database."
    )
    broker = urlsplit(os.environ.get("CELERY_BROKER_URL", ""))
    result_backend = urlsplit(os.environ.get("CELERY_RESULT_BACKEND", ""))
    assert (
        broker.scheme == "redis"
        and broker.hostname in {"127.0.0.1", "localhost"}
        and broker.port not in {None, 6379}
        and result_backend.hostname == broker.hostname
        and result_backend.port == broker.port
    ), "Use the dedicated loopback Redis instance for both broker and results."
    assert app.conf.task_acks_late is True
    assert app.conf.task_reject_on_worker_lost is True
    assert app.conf.visibility_timeout == 420
    assert app.conf.task_soft_time_limit < app.conf.task_time_limit
    assert app.conf.task_time_limit < TASK_LEASE_SECONDS
    assert TASK_LEASE_SECONDS < app.conf.visibility_timeout

    run = _probe_run()
    task = orchestration_probe_task.apply_async(
        args=[str(run.pk), "crash_hold"],
        queue="discovery",
    )

    first_worker = _start_crash_worker(str(database["NAME"]))
    second_worker = None
    try:
        _wait_for_crash_worker(first_worker)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            run.refresh_from_db()
            if run.result_data.get("probe_attempts") == 1:
                break
            time.sleep(0.1)
        assert run.result_data.get("probe_attempts") == 1
        assert run.result_data.get("probe_effects") == ["once"]
        assert run.status == AgentRun.Status.RUNNING

        _kill_crash_worker(first_worker)
        time.sleep(9)
        second_worker = _start_crash_worker(str(database["NAME"]))
        _wait_for_crash_worker(second_worker)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            run.refresh_from_db()
            if run.status == AgentRun.Status.COMPLETED:
                break
            time.sleep(0.2)
        run.refresh_from_db()
        assert run.status == AgentRun.Status.COMPLETED, (
            "The task was not redelivered after its visibility timeout. "
            f"Run state: {run.result_data!r}\n"
            + _read_crash_worker_output(second_worker)
        )
        app.AsyncResult(task.id).get(timeout=5)

        entry = run.result_data["task_ledger"][f"probe:{run.pk}"]
        step = run.result_data["steps"]["probe"]
        assert entry["attempts"] == 2
        assert entry["status"] == "completed"
        assert run.result_data["probe_attempts"] == 2
        assert run.result_data["probe_effects"] == ["once"]
        assert step["tasks_completed"] == 1
        assert step["counters"]["probe_operations"] == 1
        assert run.status == AgentRun.Status.COMPLETED
    finally:
        _kill_crash_worker(first_worker)
        if second_worker is not None:
            _kill_crash_worker(second_worker)
        subprocess.run(
            ["docker", "rm", first_worker],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
        if second_worker is not None:
            subprocess.run(
                ["docker", "rm", second_worker],
                capture_output=True,
                check=False,
                text=True,
                timeout=10,
            )


def test_finalize_waits_for_a_running_child_even_after_step_completion():
    run = _probe_run()
    claim_task(str(run.pk), f"child:{run.pk}:pending", "probe")
    complete_step(str(run.pk), "probe")

    assert not finalize_run(str(run.pk))
    run.refresh_from_db()
    assert run.status == AgentRun.Status.RUNNING
    assert (
        run.result_data["task_ledger"][f"child:{run.pk}:pending"]["status"] == "running"
    )


def test_failed_child_keeps_run_failed_without_losing_successful_sibling_counts():
    run = _probe_run()
    successful_key = f"child:{run.pk}:success"
    failed_key = f"child:{run.pk}:failure"
    successful_claim = claim_task(str(run.pk), successful_key, "probe")
    claim_task(str(run.pk), failed_key, "probe")
    complete_task(
        str(run.pk),
        successful_key,
        {"step": "probe", "counts": {"succeeded": 1}},
        lease_generation=successful_claim.lease_generation,
    )
    fail_run(str(run.pk), failed_key, "probe", RuntimeError("child failed"))

    assert not finalize_run(str(run.pk))
    run.refresh_from_db()
    assert run.status == AgentRun.Status.FAILED
    assert run.result_data["task_ledger"][successful_key]["status"] == "completed"
    assert run.result_data["task_ledger"][failed_key]["status"] == "failed"
    assert run.result_data["steps"]["probe"]["counters"]["succeeded"] == 1


def test_expired_lease_owner_cannot_overwrite_the_new_owner_result():
    run = _probe_run()
    key = f"child:{run.pk}:lease"
    stale_claim = claim_task(str(run.pk), key, "probe")
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run.pk)
        run.result_data["task_ledger"][key]["lease_until"] = (
            timezone.now() - timedelta(seconds=1)
        ).isoformat()
        run.save(update_fields=["result_data"])
    current_claim = claim_task(str(run.pk), key, "probe")

    with pytest.raises(StaleTaskClaim):
        complete_task(
            str(run.pk),
            key,
            {"step": "probe", "counts": {"stale_result": 1}},
            lease_generation=stale_claim.lease_generation,
        )
    complete_task(
        str(run.pk),
        key,
        {"step": "probe", "counts": {"current_result": 1}},
        lease_generation=current_claim.lease_generation,
    )

    run.refresh_from_db()
    assert run.result_data["task_ledger"][key]["result"]["counts"] == {
        "current_result": 1
    }
    assert run.result_data["steps"]["probe"]["counters"] == {"current_result": 1}


def test_stale_lease_owner_cannot_retry_or_fail_the_current_owner():
    run = _probe_run()
    key = f"child:{run.pk}:lease"
    stale_claim = claim_task(str(run.pk), key, "probe")
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run.pk)
        run.result_data["task_ledger"][key]["lease_until"] = (
            timezone.now() - timedelta(seconds=1)
        ).isoformat()
        run.save(update_fields=["result_data"])
    current_claim = claim_task(str(run.pk), key, "probe")

    with pytest.raises(StaleTaskClaim):
        mark_task_retrying(
            str(run.pk),
            key,
            TransientTaskError("stale retry"),
            lease_generation=stale_claim.lease_generation,
        )
    with pytest.raises(StaleTaskClaim):
        fail_run(
            str(run.pk),
            key,
            "probe",
            RuntimeError("stale failure"),
            lease_generation=stale_claim.lease_generation,
        )

    run.refresh_from_db()
    assert run.status == AgentRun.Status.RUNNING
    assert run.result_data["task_ledger"][key]["status"] == "running"
    assert (
        run.result_data["task_ledger"][key]["lease_generation"]
        == current_claim.lease_generation
    )


@pytest.mark.parametrize(
    ("task_name", "queue"),
    [
        ("apps.discovery.tasks.discover_company_batch_task", "discovery"),
        ("apps.enrichment.tasks.search_campaigns_task", "research"),
        ("apps.enrichment.tasks.enrich_company_task", "research"),
        ("apps.enrichment.tasks.detect_company_signals_task", "research"),
        ("apps.enrichment.tasks.update_execution_statistics_task", "research"),
    ],
)
def test_orchestration_tasks_are_routed_to_consumed_queues(task_name, queue):
    routed = app.amqp.router.route({}, task_name, args=(), kwargs={})
    assert routed["queue"].name == queue
    assert queue in {"discovery", "research"}
