from datetime import UTC, datetime
from typing import TypedDict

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
