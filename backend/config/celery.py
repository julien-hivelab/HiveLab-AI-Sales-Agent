import os

from celery import Celery, Task
from kombu import Queue

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")


class AgentTask(Task):
    autoretry_for = (ConnectionError, TimeoutError)
    max_retries = 3
    default_retry_delay = 60
    retry_backoff = True
    retry_backoff_max = 600
    retry_jitter = True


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
    task_default_retry_delay=60,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Brussels",
    enable_utc=True,
)

app.autodiscover_tasks(lambda: ["apps.discovery", "apps.enrichment", "apps.outreach"])
