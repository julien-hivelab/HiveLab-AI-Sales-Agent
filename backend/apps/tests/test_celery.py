import pytest

from apps.discovery.tasks import purge_expired_source_data_task
from config.celery import app


@pytest.mark.parametrize(
    ("task_name", "queue"),
    [
        ("apps.discovery.tasks.queue_probe", "discovery"),
        ("apps.enrichment.tasks.queue_probe", "research"),
        ("apps.outreach.tasks.queue_probe", "outreach"),
    ],
)
def test_configured_task_is_routed_to_matching_queue(task_name, queue):
    routed = app.amqp.router.route({}, task_name, args=(), kwargs={})
    assert routed["queue"].name == queue
    assert routed["queue"].routing_key == queue


def test_retention_purge_task_is_discovery_routed_and_not_scheduled_by_default():
    assert purge_expired_source_data_task.name == (
        "apps.discovery.tasks.purge_expired_source_data_task"
    )
    routed = app.amqp.router.route(
        {},
        purge_expired_source_data_task.name,
        args=(),
        kwargs={},
    )
    assert routed["queue"].name == "discovery"
    assert app.conf.beat_schedule == {}
