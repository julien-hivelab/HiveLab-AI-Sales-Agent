from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AgentRun
from apps.companies.models import Company
from apps.discovery.models import (
    CommercialReviewEvent,
    DiscoveryCandidate,
    OdooExport,
    OdooExportPreview,
    OdooPreparation,
    ProspectLLMAnalysis,
)
from apps.discovery.odoo_export import (
    evidence_hash,
    export_item,
    export_odoo_batch_task,
    prepare_odoo_item_task,
)
from apps.discovery.odoo_service import OdooClient, OdooError

pytestmark = pytest.mark.django_db


@pytest.fixture
def prospect():
    company = Company.objects.create(name="Example", website="https://example.test/")
    candidate = DiscoveryCandidate.objects.create(
        matched_company=company,
        source_key="persisted-website-facts",
        source_url="https://example.test/",
        title="Example",
        fingerprint="1" * 64,
        discovered_at=timezone.now(),
    )
    run = AgentRun.objects.create(workflow_type="discovery")
    analysis = ProspectLLMAnalysis.objects.create(
        candidate=candidate,
        source_run=run,
        agent_run=run,
        provider="mock",
        model="test",
        input_fingerprint="2" * 64,
        response_data={"schema_version": "commercial_hypotheses_v3"},
    )
    return company, candidate, analysis


@pytest.fixture
def client():
    user = get_user_model().objects.create_superuser(username="admin", password="x")
    api = APIClient()
    api.force_authenticate(user)
    return api


def payload(prospect, api):
    company, candidate, analysis = prospect
    user = api.handler._force_user
    CommercialReviewEvent.objects.create(
        candidate=candidate,
        reviewer=user,
        status="accepted",
        priority="unset",
        identity_status="unverified",
    )
    preparation = OdooPreparation.objects.create(created_by=user)
    preview = OdooExportPreview.objects.create(
        preparation=preparation,
        requested_company_id=company.pk,
        company=company,
        candidate=candidate,
        analysis=analysis,
        created_by=user,
        status="ready",
        content={"description": "Review"},
        sections={
            "_evidence_hash": evidence_hash(analysis),
            "_odoo_checks": {"duplicates": True, "tags": True, "assignment": True},
        },
        target_fingerprint=OdooClient().fingerprint,
        tag_ids=[10],
        expires_at=timezone.now() + timedelta(hours=1),
    )
    return {
        "items": [
            {
                "preview_id": str(preview.pk),
                "company_id": str(company.pk),
                "candidate_id": str(candidate.pk),
                "approved": True,
                "confirm_duplicate": False,
                "duplicate_refs": [],
                "content": {
                    "name": "Example",
                    "description": "Review",
                    "email_subject": "Hello",
                    "email_body": "Draft",
                },
            }
        ]
    }


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_approval_and_unique_company(client, prospect):
    data = payload(prospect, client)
    data["items"][0]["approved"] = False
    with patch("apps.api.odoo.dispatch_batch"):
        assert client.post("/api/odoo/batches/", data, format="json").status_code == 400
        data["items"][0]["approved"] = True
        response = client.post("/api/odoo/batches/", data, format="json")
        assert response.status_code == 202
        assert response.data["items"][0]["status"] == "queued"
        assert client.post("/api/odoo/batches/", data, format="json").status_code == 409
    assert OdooExport.objects.count() == 1


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_timeout_never_creates_again_and_reconciles(client, prospect):
    with patch("apps.api.odoo.dispatch_batch"):
        response = client.post(
            "/api/odoo/batches/", payload(prospect, client), format="json"
        )
    item = OdooExport.objects.get(pk=response.data["items"][0]["id"])
    fields = {
        name: {} for name in ("id", "name", "description", "partner_name", "type")
    }
    with (
        patch.object(OdooClient, "fields", return_value=fields),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch.object(OdooClient, "duplicates", return_value=[]),
        patch(
            "apps.discovery.odoo_content.render_reviewed_content",
            return_value="<p>x</p>",
        ),
        patch.object(OdooClient, "call", side_effect=OdooError("timeout")) as create,
    ):
        export_item(item.pk)
        item.refresh_from_db()
        assert item.status == "uncertain"
        assert create.call_count == 1
    with patch.object(OdooClient, "reconcile", return_value=None):
        export_item(item.pk)
    item.refresh_from_db()
    assert item.status == "uncertain"
    with patch.object(OdooClient, "reconcile", return_value=42):
        export_item(item.pk)
    item.refresh_from_db()
    assert (item.status, item.odoo_id) == ("succeeded", 42)


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_new_duplicates_block_create_and_sending_cannot_retry(client, prospect):
    with patch("apps.api.odoo.dispatch_batch"):
        response = client.post(
            "/api/odoo/batches/", payload(prospect, client), format="json"
        )
    item = OdooExport.objects.get(pk=response.data["items"][0]["id"])
    with (
        patch.object(
            OdooClient, "fields", return_value={"id": {}, "name": {}, "description": {}}
        ),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch.object(
            OdooClient,
            "duplicates",
            return_value=[
                {
                    "id": 9,
                    "name": "x",
                    "model": "crm.lead",
                }
            ],
        ),
        patch(
            "apps.discovery.odoo_content.render_reviewed_content",
            return_value="<p>x</p>",
        ),
        patch.object(OdooClient, "call") as call,
    ):
        export_item(item.pk)
        item.refresh_from_db()
        assert item.status == "failed"
        call.assert_not_called()
    item.status = "sending"
    item.save(update_fields=["status"])
    result = client.post(
        f"/api/odoo/batches/{item.batch_id}/retry/",
        {"item_ids": [str(item.pk)]},
        format="json",
    )
    assert result.status_code == 202


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
)
def test_http_errors_do_not_expose_secrets():
    with patch(
        "apps.discovery.odoo_service.httpx.post",
        side_effect=httpx.ConnectError("secret"),
    ):
        with pytest.raises(OdooError) as error:
            OdooClient().call("crm.lead", "search_read", {})
    assert "secret" not in str(error.value)


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
    LLM_PROVIDER="ollama",
)
def test_async_preview_cached_before_human_acceptance(client, prospect):
    company, candidate, _ = prospect
    with patch("apps.api.odoo.dispatch_preparation"):
        response = client.post(
            "/api/odoo/prepare/", {"company_ids": [str(company.pk)]}, format="json"
        )
    assert response.status_code == 202
    preview_id = response.data["items"][0]["preview_id"]
    generated = SimpleNamespace(
        sections={"summary": "Draft", "facts": []},
        email_subject="Subject",
        email_body="Body",
    )
    with (
        patch.object(OdooClient, "duplicates", return_value=[]),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.generate_commercial_content",
            return_value=generated,
        ),
    ):
        prepare_odoo_item_task(preview_id)
    preview = OdooExportPreview.objects.get(pk=preview_id)
    assert preview.candidate_id == candidate.id
    assert preview.status == "blocked"
    assert preview.content["description"] == "Draft"
    assert "review" in preview.blockers[0].lower()
    result = client.get(f"/api/odoo/preparations/{preview.preparation_id}/")
    assert result.data["status"] == "completed"
    assert result.data["items"][0]["content"]["email_body"] == "Body"


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_duplicate_approval_includes_model_and_review_cannot_be_contested(
    client, prospect
):
    data = payload(prospect, client)
    preview = OdooExportPreview.objects.get(pk=data["items"][0]["preview_id"])
    preview.duplicates = [
        {"model": "crm.lead", "id": 5, "name": "Lead"},
        {"model": "res.partner", "id": 5, "name": "Partner"},
    ]
    preview.save(update_fields=["duplicates"])
    data["items"][0]["confirm_duplicate"] = True
    data["items"][0]["duplicate_refs"] = ["crm.lead:5"]
    assert client.post("/api/odoo/batches/", data, format="json").status_code == 400
    data["items"][0]["duplicate_refs"].append("res.partner:5")
    CommercialReviewEvent.objects.create(
        candidate=prospect[1],
        reviewer=client.handler._force_user,
        status="accepted",
        priority="unset",
        identity_status="contested",
    )
    assert client.post("/api/odoo/batches/", data, format="json").status_code == 400
    assert not OdooExport.objects.exists()


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_success_creates_only_lead_with_approved_tags(client, prospect):
    with patch("apps.api.odoo.dispatch_batch"):
        response = client.post(
            "/api/odoo/batches/", payload(prospect, client), format="json"
        )
    item = OdooExport.objects.get(pk=response.data["items"][0]["id"])
    fields = {
        "id": {},
        "name": {},
        "description": {},
        "tag_ids": {},
        "type": {"selection": [["lead", "Lead"]]},
    }
    with (
        patch.object(OdooClient, "fields", return_value=fields),
        patch.object(OdooClient, "duplicates", return_value=[]),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.render_reviewed_content",
            return_value="<p>x</p>",
        ),
        patch.object(OdooClient, "call", return_value=24) as call,
    ):
        export_item(item.pk)
    item.refresh_from_db()
    assert (item.status, item.odoo_id) == ("succeeded", 24)
    model, method, params = call.call_args.args
    assert (model, method) == ("crm.lead", "create")
    values = params["vals_list"][0]
    assert values["tag_ids"] == [[6, 0, [10]]]
    assert values["type"] == "lead"
    assert "partner_id" not in values
    assert str(item.id) in values["description"]


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
    LLM_PROVIDER="ollama",
)
@pytest.mark.parametrize("failed_check", ["tags", "assignment"])
def test_missing_checks_allow_cached_preview_but_block_export(
    client, prospect, failed_check
):
    CommercialReviewEvent.objects.create(
        candidate=prospect[1],
        reviewer=client.handler._force_user,
        status="accepted",
        priority="unset",
        identity_status="unverified",
    )
    generated = SimpleNamespace(
        sections={"summary": "Draft", "facts": []},
        email_subject="Subject",
        email_body="Body",
    )
    tags = [OdooError("sensitive"), [10]] if failed_check == "tags" else [[10], [10]]
    assignments = (
        [OdooError("sensitive"), {}] if failed_check == "assignment" else [{}, {}]
    )
    with (
        patch("apps.api.odoo.dispatch_preparation"),
        patch("apps.api.odoo.dispatch_batch"),
        patch.object(OdooClient, "duplicates", return_value=[]),
        patch.object(OdooClient, "tag_ids", side_effect=tags),
        patch.object(OdooClient, "assignment", side_effect=assignments),
        patch(
            "apps.discovery.odoo_content.generate_commercial_content",
            return_value=generated,
        ) as generate,
    ):
        previews = []
        for _ in range(2):
            response = client.post(
                "/api/odoo/prepare/",
                {"company_ids": [str(prospect[0].pk)]},
                format="json",
            )
            preview_id = response.data["items"][0]["preview_id"]
            prepare_odoo_item_task(preview_id)
            preview = OdooExportPreview.objects.get(pk=preview_id)
            previews.append(preview)
            data = {
                "items": [
                    {
                        "company_id": str(prospect[0].pk),
                        "candidate_id": str(prospect[1].pk),
                        "preview_id": str(preview.pk),
                        "content": preview.content,
                        "approved": True,
                        "confirm_duplicate": False,
                        "duplicate_refs": [],
                    }
                ]
            }
            result = client.post("/api/odoo/batches/", data, format="json")
            assert result.status_code == (400 if len(previews) == 1 else 202)
        assert generate.call_count == 1
    assert previews[0].status == "blocked"
    assert previews[0].content["description"] == "Draft"
    assert failed_check in previews[0].blockers[0].lower()
    assert "sensitive" not in str(previews[0].blockers)
    assert previews[1].status == "ready"


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
    LLM_PROVIDER="ollama",
)
def test_duplicate_lookup_failure_is_unknown_and_blocks_generation(client, prospect):
    with patch("apps.api.odoo.dispatch_preparation"):
        response = client.post(
            "/api/odoo/prepare/", {"company_ids": [str(prospect[0].pk)]}, format="json"
        )
    preview_id = response.data["items"][0]["preview_id"]
    with (
        patch.object(OdooClient, "duplicates", side_effect=OdooError("sensitive")),
        patch("apps.discovery.odoo_content.generate_commercial_content") as generate,
    ):
        prepare_odoo_item_task(preview_id)
        generate.assert_not_called()
    preview = OdooExportPreview.objects.get(pk=preview_id)
    result = client.get(f"/api/odoo/preparations/{preview.preparation_id}/")
    item = result.data["items"][0]
    assert item["status"] == "blocked"
    assert item["duplicates_checked"] is False
    assert item["blockers"] == ["Duplicate lookup failed; duplicates are unknown."]
    assert item["content"] is None


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
    LLM_PROVIDER="ollama",
)
def test_generation_failure_preserves_tag_blocker_and_duplicate_result(
    client, prospect
):
    with patch("apps.api.odoo.dispatch_preparation"):
        response = client.post(
            "/api/odoo/prepare/", {"company_ids": [str(prospect[0].pk)]}, format="json"
        )
    preview_id = response.data["items"][0]["preview_id"]
    duplicates = [{"id": 8, "model": "crm.lead", "name": "Existing"}]
    with (
        patch.object(OdooClient, "duplicates", return_value=duplicates),
        patch.object(OdooClient, "tag_ids", side_effect=OdooError("secret")),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.generate_commercial_content",
            side_effect=ValueError("secret"),
        ),
    ):
        prepare_odoo_item_task(preview_id)
    preview = OdooExportPreview.objects.get(pk=preview_id)
    result = client.get(f"/api/odoo/preparations/{preview.preparation_id}/")
    item = result.data["items"][0]
    assert item["duplicates_checked"] is True
    assert item["duplicates"] == duplicates
    assert len(item["blockers"]) == 2
    assert "tags" in item["blockers"][0]
    assert "secret" not in str(item)


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
    LLM_PROVIDER="ollama",
)
def test_generation_timeout_is_reported_without_sensitive_details(client, prospect):
    import httpx

    from apps.discovery.llm.providers import LLMProviderError

    with patch("apps.api.odoo.dispatch_preparation"):
        response = client.post(
            "/api/odoo/prepare/", {"company_ids": [str(prospect[0].pk)]}, format="json"
        )
    preview_id = response.data["items"][0]["preview_id"]
    error = LLMProviderError("secret")
    error.__cause__ = httpx.ReadTimeout("secret")
    with (
        patch.object(OdooClient, "duplicates", return_value=[]),
        patch.object(OdooClient, "tag_ids", return_value=[]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.generate_commercial_content",
            side_effect=error,
        ),
    ):
        prepare_odoo_item_task(preview_id)
    preview = OdooExportPreview.objects.get(pk=preview_id)
    assert preview.status == "blocked"
    assert preview.blockers == ["Ollama content generation timed out."]


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_non_staff_cannot_prepare_even_with_commercial_permissions(client, prospect):
    user = client.handler._force_user
    user.is_staff = False
    user.save(update_fields=["is_staff"])
    response = client.post(
        "/api/odoo/prepare/", {"company_ids": [str(prospect[0].pk)]}, format="json"
    )
    assert response.status_code == 403


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_reconcile_during_inflight_create_never_recreates(client, prospect):
    with patch("apps.api.odoo.dispatch_batch"):
        response = client.post(
            "/api/odoo/batches/", payload(prospect, client), format="json"
        )
    item = OdooExport.objects.get(pk=response.data["items"][0]["id"])

    def create(model, method, params):
        item.refresh_from_db()
        assert item.status == "sending"
        export_item(item.pk)
        item.refresh_from_db()
        assert item.status == "uncertain"
        return 35

    with (
        patch.object(
            OdooClient, "fields", return_value={"id": {}, "name": {}, "description": {}}
        ),
        patch.object(OdooClient, "duplicates", return_value=[]),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch.object(OdooClient, "reconcile", return_value=None),
        patch(
            "apps.discovery.odoo_content.render_reviewed_content",
            return_value="<p>x</p>",
        ),
        patch.object(OdooClient, "call", side_effect=create) as call,
    ):
        export_item(item.pk)
    item.refresh_from_db()
    assert (item.status, item.odoo_id) == ("succeeded", 35)
    assert call.call_count == 1


@override_settings(
    ODOO_URL="https://odoo.example.test", ODOO_DATABASE="", ODOO_API_KEY="secret"
)
def test_optional_database_header_is_omitted():
    response = httpx.Response(200, json=[], request=httpx.Request("POST", "https://x"))
    with patch("apps.discovery.odoo_service.httpx.post", return_value=response) as post:
        assert OdooClient().call("crm.lead", "search_read", {}) == []
    assert "X-Odoo-Database" not in post.call_args.kwargs["headers"]


@override_settings(
    ODOO_URL="https://odoo.example.test", ODOO_DATABASE="test", ODOO_API_KEY="secret"
)
def test_campaign_tags_come_from_opportunities_not_evaluated_campaigns():
    data = {
        "selected_campaigns": ["retail", "industry", "odoo"],
        "commercial_hypotheses": {"campaign_opportunities": [{"campaign": "retail"}]},
    }
    with (
        patch.object(OdooClient, "fields", return_value={"tag_ids": {}}),
        patch.object(
            OdooClient,
            "call",
            return_value=[
                {"id": 1, "name": "AI Sales Agent"},
                {"id": 2, "name": "Retail"},
            ],
        ) as search,
    ):
        assert OdooClient().tag_ids(SimpleNamespace(response_data=data)) == [1, 2]
        assert set(search.call_args.args[2]["domain"][0][2]) == {
            "AI Sales Agent",
            "Retail",
        }
    data["commercial_hypotheses"]["campaign_opportunities"] = []
    with (
        patch.object(OdooClient, "fields", return_value={"tag_ids": {}}),
        patch.object(
            OdooClient, "call", return_value=[{"id": 1, "name": "AI Sales Agent"}]
        ),
    ):
        assert OdooClient().tag_ids(SimpleNamespace(response_data=data)) == [1]


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
    LLM_PROVIDER="ollama",
)
def test_cached_preview_reused_but_duplicates_refreshed(client, prospect):
    generated = SimpleNamespace(
        sections={"summary": "Draft", "facts": []},
        email_subject="Subject",
        email_body="Body",
    )
    with (
        patch("apps.api.odoo.dispatch_preparation"),
        patch.object(OdooClient, "duplicates", return_value=[]) as duplicates,
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.generate_commercial_content",
            return_value=generated,
        ) as llm,
    ):
        for _ in range(2):
            response = client.post(
                "/api/odoo/prepare/",
                {"company_ids": [str(prospect[0].pk)]},
                format="json",
            )
            prepare_odoo_item_task(response.data["items"][0]["preview_id"])
        assert llm.call_count == 1
        assert duplicates.call_count == 2
        with override_settings(LLM_MODEL="changed"):
            response = client.post(
                "/api/odoo/prepare/",
                {"company_ids": [str(prospect[0].pk)]},
                format="json",
            )
            prepare_odoo_item_task(response.data["items"][0]["preview_id"])
        assert llm.call_count == 2


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_explicit_unique_vat_partner_and_address(client, prospect):
    company = prospect[0]
    company.address = "1 Example Street"
    company.postal_code = "1000"
    company.save(update_fields=["address", "postal_code"])
    data = payload(prospect, client)
    preview = OdooExportPreview.objects.get(pk=data["items"][0]["preview_id"])
    match = {
        "model": "res.partner",
        "id": 5,
        "name": "Example",
        "exact_vat": True,
        "active": True,
    }
    preview.duplicates = [match]
    preview.save(update_fields=["duplicates"])
    data["items"][0].update(
        confirm_duplicate=True, duplicate_refs=["res.partner:5"], confirmed_partner_id=5
    )
    with patch("apps.api.odoo.dispatch_batch"):
        response = client.post("/api/odoo/batches/", data, format="json")
    assert response.status_code == 202
    item = OdooExport.objects.get(pk=response.data["items"][0]["id"])
    fields = {
        name: {}
        for name in (
            "id",
            "name",
            "description",
            "tag_ids",
            "partner_id",
            "street",
            "zip",
        )
    }
    with (
        patch.object(OdooClient, "fields", return_value=fields),
        patch.object(OdooClient, "duplicates", return_value=[match]),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.render_reviewed_content",
            return_value="<p>x</p>",
        ),
        patch.object(OdooClient, "call", return_value=40) as create,
    ):
        export_item(item.pk)
    values = create.call_args.args[2]["vals_list"][0]
    assert (values["partner_id"], values["street"], values["zip"]) == (
        5,
        "1 Example Street",
        "1000",
    )


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=False,
    LLM_PROVIDER="ollama",
)
def test_read_only_preview_available_when_export_disabled(client, prospect):
    with patch("apps.api.odoo.dispatch_preparation"):
        response = client.post(
            "/api/odoo/prepare/", {"company_ids": [str(prospect[0].pk)]}, format="json"
        )
    preview_id = response.data["items"][0]["preview_id"]
    generated = SimpleNamespace(
        sections={"summary": "Draft", "facts": []},
        email_subject="Subject",
        email_body="Body",
    )
    with (
        patch.object(OdooClient, "duplicates", return_value=[]),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.generate_commercial_content",
            return_value=generated,
        ),
    ):
        prepare_odoo_item_task(preview_id)
    preview = OdooExportPreview.objects.get(pk=preview_id)
    assert preview.content["description"] == "Draft"
    assert "Odoo export is disabled." in preview.blockers
    data = payload(prospect, client)
    assert client.post("/api/odoo/batches/", data, format="json").status_code == 400


@override_settings(
    ODOO_URL="https://odoo.example.test", ODOO_DATABASE="test", ODOO_API_KEY="secret"
)
def test_duplicates_and_reconciliation_include_archived(prospect):
    company = prospect[0]
    company.enterprise_number = "0123456749"
    client = OdooClient()
    fields = {"id": {}, "name": {}, "description": {}, "vat": {}}
    partners = [{"id": 2, "name": "Partner", "vat": "BE 0123.456.749"}]
    with (
        patch.object(client, "fields", return_value=fields),
        patch.object(client, "call", side_effect=[[], partners, []]) as call,
    ):
        duplicates = client.duplicates(company, {})
        assert duplicates[0]["exact_vat"] is True
        assert client.reconcile("marker") is None
    for args in call.call_args_list:
        assert args.args[2]["context"] == {"active_test": False}


@override_settings(
    ODOO_URL="https://odoo.example.test", ODOO_DATABASE="test", ODOO_API_KEY="secret"
)
def test_preparation_dispatch_failure_can_be_retried(client, prospect):
    with patch("apps.api.odoo.dispatch_preparation"):
        response = client.post(
            "/api/odoo/prepare/", {"company_ids": [str(prospect[0].pk)]}, format="json"
        )
    preview = OdooExportPreview.objects.get(pk=response.data["items"][0]["preview_id"])
    preview.status = "blocked"
    preview.blockers = ["Preparation dispatch failed."]
    preview.save(update_fields=["status", "blockers"])
    with patch("apps.api.odoo.dispatch_preparation") as dispatch:
        response = client.post(
            f"/api/odoo/preparations/{preview.preparation_id}/retry/",
            {"item_ids": [str(preview.pk)]},
            format="json",
        )
        assert response.status_code == 202
        dispatch.assert_called_once()
    preview.refresh_from_db()
    assert preview.status == "queued"


@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_batch_retry_only_failed_item(client, prospect):
    other_company = Company.objects.create(name="Second")
    other_candidate = DiscoveryCandidate.objects.create(
        matched_company=other_company,
        source_key="persisted-website-facts",
        source_url="https://second.test/",
        title="Second",
        fingerprint="3" * 64,
        discovered_at=timezone.now(),
    )
    run = AgentRun.objects.create(workflow_type="discovery")
    other_analysis = ProspectLLMAnalysis.objects.create(
        candidate=other_candidate,
        source_run=run,
        agent_run=run,
        provider="mock",
        model="test",
        input_fingerprint="4" * 64,
        response_data={"schema_version": "commercial_hypotheses_v3"},
    )
    first = payload(prospect, client)["items"][0]
    second = payload((other_company, other_candidate, other_analysis), client)["items"][
        0
    ]
    second["content"]["name"] = "Second"
    with patch("apps.api.odoo.dispatch_batch"):
        response = client.post(
            "/api/odoo/batches/", {"items": [first, second]}, format="json"
        )
    batch_id = response.data["id"]
    first_item = OdooExport.objects.get(company=prospect[0])
    second_item = OdooExport.objects.get(company=other_company)
    failures = {"enabled": True}

    def duplicates(company, _content):
        if company.pk == prospect[0].pk and failures["enabled"]:
            raise OdooError("Duplicate lookup failed.")
        return []

    fields = {"id": {}, "name": {}, "description": {}}
    with (
        patch.object(OdooClient, "fields", return_value=fields),
        patch.object(OdooClient, "duplicates", side_effect=duplicates),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.render_reviewed_content",
            return_value="<p>x</p>",
        ),
        patch.object(OdooClient, "call", side_effect=[11, 12]) as create,
    ):
        export_odoo_batch_task(batch_id)
        first_item.refresh_from_db()
        second_item.refresh_from_db()
        assert (first_item.status, second_item.status) == ("failed", "succeeded")
        failures["enabled"] = False
        with patch("apps.api.odoo.dispatch_batch"):
            result = client.post(
                f"/api/odoo/batches/{batch_id}/retry/",
                {"item_ids": [str(first_item.pk)]},
                format="json",
            )
        assert result.status_code == 202
        export_odoo_batch_task(batch_id, [str(first_item.pk)])
    first_item.refresh_from_db()
    second_item.refresh_from_db()
    assert (first_item.odoo_id, second_item.odoo_id) == (12, 11)
    names = [entry.args[2]["vals_list"][0]["name"] for entry in create.call_args_list]
    assert names == ["Second", "Example"]


@pytest.mark.django_db(transaction=True)
@override_settings(
    ODOO_URL="https://odoo.example.test",
    ODOO_DATABASE="test",
    ODOO_API_KEY="secret",
    ODOO_EXPORT_ENABLED=True,
)
def test_concurrent_deliveries_create_at_most_once(client, prospect):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row-level concurrency.")
    with patch("apps.api.odoo.dispatch_batch"):
        response = client.post(
            "/api/odoo/batches/", payload(prospect, client), format="json"
        )
    item_id = response.data["items"][0]["id"]
    barrier = Barrier(2)
    lock = Lock()
    calls = []

    def duplicates(*args):
        barrier.wait(timeout=10)
        return []

    def create(*args):
        with lock:
            calls.append(args)
        return 42

    def deliver():
        close_old_connections()
        try:
            export_item(item_id)
        finally:
            connections.close_all()

    with (
        patch.object(
            OdooClient, "fields", return_value={"id": {}, "name": {}, "description": {}}
        ),
        patch.object(OdooClient, "duplicates", side_effect=duplicates),
        patch.object(OdooClient, "tag_ids", return_value=[10]),
        patch.object(OdooClient, "assignment", return_value={}),
        patch(
            "apps.discovery.odoo_content.render_reviewed_content",
            return_value="<p>x</p>",
        ),
        patch.object(OdooClient, "call", side_effect=create),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        futures = [pool.submit(deliver) for _ in range(2)]
        for future in futures:
            future.result(timeout=20)
    assert len(calls) == 1
    assert OdooExport.objects.get(pk=item_id).status == "succeeded"
