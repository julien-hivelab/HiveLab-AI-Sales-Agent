import pytest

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
