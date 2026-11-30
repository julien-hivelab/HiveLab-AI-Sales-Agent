from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.discovery_control import (
    _prepare_real_batch,
    _real_source,
    _require_local_ollama,
    _selection_quotas,
    discovery_step_task,
)
from apps.discovery.models import (
    DataSource,
    DiscoveryCandidate,
    ProspectLLMAnalysis,
    SourceRecord,
)

pytestmark = pytest.mark.django_db(transaction=True)


def test_simulated_discovery_is_isolated_and_visible(admin_user):
    Campaign.objects.create(name="Retail", segment="retail", enabled=True)
    client = APIClient()
    client.force_authenticate(admin_user)
    payload = {
        "campaigns": ["retail"],
        "regions": ["brussels"],
        "limit": 1,
        "mode": "simulated",
    }
    queue = []
    with patch.object(
        discovery_step_task,
        "apply_async",
        side_effect=lambda args, queue, **options: None,
    ):
        response = client.post(reverse("commercial-discovery"), payload, format="json")
    assert response.status_code == 202
    run_id = response.json()["id"]
    with patch(
        "apps.discovery.discovery_control._next",
        side_effect=lambda run, step: queue.append((run, step)),
    ):
        discovery_step_task.apply(args=[run_id, "select"], throw=True)
        while queue:
            run, step = queue.pop(0)
            discovery_step_task.apply(args=[run, step], throw=True)
    run = AgentRun.objects.get(pk=run_id)
    assert run.status == AgentRun.Status.COMPLETED
    assert run.result_data["processed"] == 1
    assert (
        Company.objects.filter(
            is_simulated=True, enterprise_number__isnull=True
        ).count()
        == 1
    )
    assert run.result_data["candidates"] == 1
    assert run.result_data["analyses"] == 1
    assert ProspectLLMAnalysis.objects.filter(provider="mock").count() == 1
    assert (
        DiscoveryCandidate.objects.filter(
            source_key="simulated-s2p19-company"
        ).count()
        == 1
    )
    assert client.get(reverse("commercial-prospects")).json()["results"][0][
        "is_simulated"
    ]
    dashboard = client.get(reverse("commercial-dashboard")).json()
    assert dashboard["companies"] == 0
    assert dashboard["candidates"] == 0


def test_simulation_continues_across_batches(admin_user):
    Campaign.objects.create(name="Retail", segment="retail", enabled=True)
    client = APIClient()
    client.force_authenticate(admin_user)
    with patch.object(discovery_step_task, "apply_async"):
        response = client.post(
            reverse("commercial-discovery"),
            {
                "campaigns": ["retail"],
                "regions": ["brussels"],
                "limit": 11,
                "mode": "simulated",
            },
            format="json",
        )
    run_id = response.json()["id"]
    queue = []
    with patch(
        "apps.discovery.discovery_control._next",
        side_effect=lambda run, step: queue.append((run, step)),
    ):
        discovery_step_task.apply(args=[run_id, "select"], throw=True)
        while queue:
            run, step = queue.pop(0)
            discovery_step_task.apply(args=[run, step], throw=True)
    run = AgentRun.objects.get(pk=run_id)
    assert run.status == AgentRun.Status.COMPLETED
    assert run.result_data["selected"] == 11
    assert run.result_data["processed"] == 11
    assert run.result_data["candidates"] == 11
    assert run.result_data["analyses"] == 11


def test_simulation_evaluates_all_selected_campaigns_once(admin_user):
    for segment in ("odoo", "retail", "industry"):
        Campaign.objects.create(name=segment, segment=segment, enabled=True)
    client = APIClient()
    client.force_authenticate(admin_user)
    with patch.object(discovery_step_task, "apply_async"):
        response = client.post(
            reverse("commercial-discovery"),
            {
                "campaigns": ["odoo", "retail", "industry"],
                "regions": ["brussels"],
                "limit": 1,
                "mode": "simulated",
            },
            format="json",
        )
    run_id = response.json()["id"]
    queue = []
    with patch(
        "apps.discovery.discovery_control._next",
        side_effect=lambda run, step: queue.append((run, step)),
    ):
        discovery_step_task.apply(args=[run_id, "select"], throw=True)
        while queue:
            run, step = queue.pop(0)
            discovery_step_task.apply(args=[run, step], throw=True)
    candidate = DiscoveryCandidate.objects.get(source_key="simulated-s2p19-company")
    assert {
        item["segment"]
        for item in candidate.provenance_metadata["s2p19"]["campaign_assessments"]
    } == {"odoo", "retail", "industry"}
    analysis = ProspectLLMAnalysis.objects.get(candidate=candidate)
    assert analysis.response_data["schema_version"] == "commercial_hypotheses_v3"


def test_launch_requires_permission_and_valid_input(admin_user):
    Campaign.objects.create(name="Retail", segment="retail", enabled=True)
    client = APIClient()
    assert (
        client.post(reverse("commercial-discovery"), {}, format="json").status_code
        == 403
    )
    client.force_authenticate(admin_user)
    response = client.post(
        reverse("commercial-discovery"),
        {
            "campaigns": ["retail"],
            "regions": ["brussels"],
            "limit": 101,
            "mode": "real",
        },
        format="json",
    )
    assert response.status_code == 400
    assert not AgentRun.objects.filter(workflow_type="discovery_control").exists()


def test_launch_requires_csrf(admin_user):
    Campaign.objects.create(name="Retail", segment="retail", enabled=True)
    admin_user.set_password("test-password")
    admin_user.save()
    client = APIClient(enforce_csrf_checks=True)
    assert client.login(username=admin_user.username, password="test-password")
    payload = {
        "campaigns": ["retail"],
        "regions": ["brussels"],
        "limit": 1,
        "mode": "simulated",
    }
    assert (
        client.post(reverse("commercial-discovery"), payload, format="json").status_code
        == 403
    )
    token = client.get(reverse("commercial-session")).json()["csrf_token"]
    with patch.object(discovery_step_task, "apply_async"):
        assert (
            client.post(
                reverse("commercial-discovery"),
                payload,
                format="json",
                HTTP_X_CSRFTOKEN=token,
            ).status_code
            == 202
        )


def test_pilot_distribution_for_100_companies():
    assert _selection_quotas("pilot_100", 100) == {
        "retail": 35,
        "wholesale": 35,
        "industry": 30,
    }
    assert _selection_quotas("all", 100) == {"all": 100}
    with pytest.raises(ValueError):
        _selection_quotas("pilot_100", 10)


def test_pilot_profile_requires_100_companies(admin_user):
    Campaign.objects.create(name="Retail", segment="retail", enabled=True)
    client = APIClient()
    client.force_authenticate(admin_user)
    response = client.post(
        reverse("commercial-discovery"),
        {
            "campaigns": ["retail"],
            "regions": ["brussels"],
            "limit": 10,
            "mode": "real",
            "selection_profile": "pilot_100",
        },
        format="json",
    )
    assert response.status_code == 400


def test_completed_experiment_is_visible_to_authorized_users(admin_user):
    results = {"label": "S2-P19", "rows": [{"name": "Example"}]}
    AgentRun.objects.create(
        workflow_type="s2p19_experiment",
        status=AgentRun.Status.COMPLETED,
        result_data=results,
    )
    client = APIClient()
    assert client.get(reverse("commercial-discovery")).status_code == 403
    client.force_authenticate(admin_user)
    assert client.get(reverse("commercial-discovery")).json()["experiment"] == results


def test_second_real_run_is_not_queued(admin_user):
    Campaign.objects.create(name="Retail", segment="retail", enabled=True)
    client = APIClient()
    client.force_authenticate(admin_user)
    payload = {
        "campaigns": ["retail"],
        "regions": ["brussels"],
        "limit": 1,
        "mode": "real",
    }
    with patch.object(discovery_step_task, "apply_async") as enqueue:
        assert (
            client.post(
                reverse("commercial-discovery"), payload, format="json"
            ).status_code
            == 202
        )
        assert (
            client.post(
                reverse("commercial-discovery"), payload, format="json"
            ).status_code
            == 409
        )
        assert enqueue.call_count == 1


@override_settings(LLM_PROVIDER="ollama", LLM_OLLAMA_BASE_URL="https://example.com")
def test_real_mode_rejects_nonlocal_llm():
    with pytest.raises(ValueError, match="local or private"):
        _require_local_ollama()


@override_settings(
    DEBUG=True, LLM_PROVIDER="ollama", LLM_OLLAMA_BASE_URL="http://127.0.0.1:11434"
)
def test_real_pipeline_reuses_bce_provenance_and_selected_campaign():
    company = Company.objects.create(
        name="Existing BCE test company",
        enterprise_number="0123456749",
        is_active=True,
        region="brussels",
        domain="company.example",
        website="https://company.example/",
        nace_codes=["47110"],
    )
    source = DataSource.objects.create(name="BCE test", source_type="bce_csv")
    SourceRecord.objects.create(
        company=company,
        source=source,
        url="https://economie.fgov.be/",
        retrieved_at=timezone.now(),
        retention_expires_at=timezone.now() + timedelta(days=1),
        metadata={
            "format": "kbo-open-data-1.0.0",
            "enterprise_active": True,
            "enterprise_region": "brussels",
            "enterprise_domain": "company.example",
        },
    )
    root = AgentRun.objects.create(
        workflow_type="discovery_control", input_data={"campaigns": ["retail"]}
    )
    with (
        patch(
            "apps.discovery.discovery_control.s2p06_website_pilot_preflight",
            return_value={"ready": True, "checks": []},
        ) as preflight,
        patch(
            "apps.discovery.discovery_control.BcePilotCommand._run_pipeline",
            return_value=("source", "report"),
        ) as pipeline,
    ):
        assert _real_source(root, company.enterprise_number) == ("source", "report")
    assert preflight.call_args.kwargs["enterprise_numbers"] == [
        company.enterprise_number
    ]
    assert pipeline.call_args.kwargs["campaigns"] == ["retail"]
    assert pipeline.call_args.args[0][0].enterprise_number == company.enterprise_number


@override_settings(
    DEBUG=True, LLM_PROVIDER="ollama", LLM_OLLAMA_BASE_URL="http://127.0.0.1:11434"
)
def test_real_batch_import_requires_successful_preflight():
    company = Company.objects.create(
        name="BCE test",
        enterprise_number="0123456749",
        domain="company.example",
    )
    with (
        patch("apps.discovery.discovery_control.BcePilotCommand._import_selected"),
        patch(
            "apps.discovery.discovery_control.s2p06_website_pilot_preflight",
            return_value={
                "ready": False,
                "checks": [{"ok": False, "name": "Policy", "detail": "missing"}],
            },
        ),
    ):
        with pytest.raises(ValueError, match="Preflight blocked"):
            _prepare_real_batch([company.enterprise_number])
