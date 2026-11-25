import os

from celery import Celery, Task
from celery.schedules import crontab
from kombu import Queue

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")


class AgentTask(Task):
    max_retries = 3
    default_retry_delay = 5


app = Celery("hivelab_sales_agent", task_cls=AgentTask)
app.config_from_object("django.conf:settings", namespace="CELERY")
app.conf.update(
    broker_url=os.environ.get("CELERY_BROKER_URL", "redis://localhost:6379/0"),
    result_backend=os.environ.get("CELERY_RESULT_BACKEND", "redis://localhost:6379/1"),
    task_default_queue="discovery",
    task_queues=(
        Queue("discovery", routing_key="discovery"),
        Queue("research", routing_key="research"),
        Queue("outreach", routing_key="outreach"),
    ),
    task_routes={
        "apps.discovery.tasks.*": {"queue": "discovery"},
        "apps.enrichment.tasks.*": {"queue": "research"},
        "apps.outreach.tasks.*": {"queue": "outreach"},
    },
    task_time_limit=300,
    task_soft_time_limit=240,
    task_default_retry_delay=5,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    broker_transport_options={"visibility_timeout": 420},
    result_backend_transport_options={"visibility_timeout": 420},
    visibility_timeout=420,
    result_expires=3600,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Brussels",
    enable_utc=True,
)
if os.environ.get("RETENTION_PURGE_BEAT_ENABLED", "false").casefold() == "true":
    app.conf.beat_schedule = {
        "purge-expired-source-data-daily": {
            "task": "apps.discovery.tasks.purge_expired_source_data_task",
            "schedule": crontab(hour=3, minute=0),
        }
    }
else:
    app.conf.beat_schedule = {}

app.autodiscover_tasks(lambda: ["apps.discovery", "apps.enrichment", "apps.outreach"])
