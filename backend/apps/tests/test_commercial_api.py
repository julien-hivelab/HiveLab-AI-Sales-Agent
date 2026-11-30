from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.llm.service import AnalysisInputError
from apps.discovery.models import (
    CommercialReviewEvent,
    DiscoveryCandidate,
    ProspectLLMAnalysis,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def company():
    return Company.objects.create(
        name="Example",
        enterprise_number="0123456749",
        website="https://example.test/",
        region="Brussels",
        nace_codes=["12345"],
    )


@pytest.fixture
def prospect(company):
    campaign = Campaign.objects.create(name="Retail", segment="retail")
    candidate = DiscoveryCandidate.objects.create(
        campaign=campaign,
        matched_company=company,
        source_key="persisted-website-facts",
        source_url="https://example.test/products",
        title="Example products",
        observed_fact="The company sells products online.",
        opportunity_type="qualified_fit",
        fingerprint="a" * 64,
        discovered_at=timezone.now(),
        provenance_metadata={"confidence": "medium", "fit_score": 70},
    )
    run = AgentRun.objects.create(workflow_type="discovery")
    response = {
        "schema_version": "commercial_hypotheses_v2_1",
        "observed_facts": [
            {
                "source_id": "site:1",
                "excerpt": "Products",
                "source_url": "https://example.test/products",
                "verification_status": "unverified",
                "kind": "website_fact",
            }
        ],
        "fact_sources": [],
        "commercial_hypotheses": {
            "potential_opportunities": [
                {"hypothesis": "If relevant", "fact_ids": ["site:1"]}
            ],
            "suggested_odoo_apps": [],
            "qualification_questions": ["How?"],
            "commercial_priority": "high",
            "priority_reason": {"criteria": [], "fact_ids": []},
            "missing_information": [],
        },
    }
    ProspectLLMAnalysis.objects.create(
        agent_run=run,
        source_run=run,
        candidate=candidate,
        provider="mock",
        model="test",
        input_fingerprint="b" * 64,
        response_data=response,
    )
    return candidate


@pytest.fixture
def reviewer():
    user = get_user_model().objects.create_user(
        username="reviewer", password="password"
    )
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="discovery",
            codename__in=[
                "view_discoverycandidate",
                "change_discoverycandidate",
                "view_prospectllmanalysis",
            ],
        )
    )
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="companies", codename="view_company"
        )
    )
    return user


@pytest.fixture
def anchor(company):
    return DiscoveryCandidate.objects.create(
        campaign=None,
        matched_company=company,
        source_key="s2p19-company",
        opportunity_type="s2p19_evidence",
        source_url="https://example.test/",
        title="Cross-campaign evidence",
        observed_fact="The company publishes a product catalogue.",
        fingerprint="c" * 64,
        discovered_at=timezone.now(),
        retention_expires_at=timezone.now() + timedelta(days=365),
        provenance_metadata={
            "s2p19": {
                "campaign_assessments": [
                    {
                        "campaign_id": "retail-id",
                        "segment": "retail",
                        "potential": "to_examine",
                        "supporting_facts": [
                            {
                                "dimension": "commerce",
                                "category": "catalogue",
                                "excerpt": "Product catalogue",
                                "source_url": "https://example.test/",
                                "verification_status": "unverified",
                            }
                        ],
                        "reasons": ["Observed catalogue"],
                    },
                    {
                        "campaign_id": "industry-id",
                        "segment": "industry",
                        "potential": "unknown",
                        "supporting_facts": [],
                        "reasons": ["Insufficient evidence"],
                    },
                ],
                "evidence_quality": "sufficient",
                "intent_status": "observed",
                "source_run_id": "run-reference",
                "has_exploitable_website_fact": True,
            }
        },
    )


def add_v3_analysis(candidate):
    run = AgentRun.objects.create(workflow_type="discovery")
    return ProspectLLMAnalysis.objects.create(
        agent_run=run,
        source_run=run,
        candidate=candidate,
        provider="mock",
        model="test-v3",
        input_fingerprint="d" * 64,
        response_data={
            "schema_version": "commercial_hypotheses_v3",
            "selected_campaigns": ["retail", "industry"],
            "company": {"name": "Example"},
            "observed_facts": [],
            "fact_sources": [],
            "commercial_hypotheses": {
                "campaign_opportunities": [
                    {
                        "campaign": "retail",
                        "hypothesis": "Inventory may help",
                        "fact_ids": ["site:1"],
                        "solution_ids": ["retail_pos", "retired_id"],
                    }
                ],
                "qualification_questions": ["Which catalogue?"],
                "missing_information": [],
            },
        },
    )


def test_permissions_and_csrf(prospect, reviewer):
    client = APIClient(enforce_csrf_checks=True)
    list_url = reverse("commercial-prospects")
    review_url = reverse("commercial-review", kwargs={"pk": prospect.pk})
    assert client.get(list_url).status_code == 403
    no_permissions = get_user_model().objects.create_user(
        username="other", password="password"
    )
    client.force_authenticate(no_permissions)
    assert client.get(list_url).status_code == 403
    no_permissions.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="discovery", codename="view_discoverycandidate"
        ),
        Permission.objects.get(
            content_type__app_label="companies", codename="view_company"
        ),
    )
    no_permissions = get_user_model().objects.get(pk=no_permissions.pk)
    client.force_authenticate(no_permissions)
    assert client.get(list_url).status_code == 403
    client.force_authenticate(user=None)
    assert client.login(username=reviewer.username, password="password")
    session = client.get(reverse("commercial-session"))
    assert session.status_code == 200
    response = client.post(
        review_url,
        {"status": "accepted"},
        format="json",
        HTTP_X_CSRFTOKEN=session.json()["csrf_token"],
    )
    assert response.status_code == 201
    assert CommercialReviewEvent.objects.get().reviewer == reviewer


@override_settings(ALLOWED_HOSTS=["localhost"])
def test_same_origin_proxy_csrf_and_read_only_permissions(prospect):
    user = get_user_model().objects.create_user(
        username="read-only", password="password"
    )
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="discovery",
            codename__in=["view_discoverycandidate", "view_prospectllmanalysis"],
        )
    )
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="companies", codename="view_company"
        )
    )
    client = APIClient(enforce_csrf_checks=True, HTTP_HOST="localhost:5173")
    assert client.login(username="read-only", password="password")
    session = client.get(reverse("commercial-session")).json()
    assert session["can_review"] is False
    response = client.post(
        reverse("commercial-review", kwargs={"pk": prospect.pk}),
        {"status": "accepted"},
        format="json",
        HTTP_ORIGIN="http://localhost:5173",
        HTTP_X_CSRFTOKEN=session["csrf_token"],
    )
    assert response.status_code == 403
    assert not CommercialReviewEvent.objects.exists()


def test_company_grouping_preserves_candidate_histories_and_analysis(
    prospect, anchor, reviewer
):
    add_v3_analysis(anchor)
    historical_run = AgentRun.objects.create(workflow_type="discovery")
    ProspectLLMAnalysis.objects.create(
        agent_run=historical_run,
        source_run=historical_run,
        candidate=prospect,
        provider="mock",
        model="historical-v2",
        input_fingerprint="9" * 64,
        response_data={
            "schema_version": "commercial_hypotheses_v2_1",
            "observed_facts": [],
            "fact_sources": [],
            "commercial_hypotheses": {},
        },
    )
    previous = CommercialReviewEvent.objects.create(
        candidate=prospect,
        reviewer=reviewer,
        status="accepted",
        priority="high",
        identity_status="confirmed",
        identity_url="https://example.test/",
        note="Checked old evidence",
    )
    client = APIClient()
    client.force_authenticate(reviewer)

    response = client.get(
        reverse("commercial-prospects"),
        {"search": "Example", "sector": "retail"},
    )
    assert response.status_code == 200
    assert response.json()["count"] == 1
    row = response.json()["results"][0]
    assert row["id"] == str(prospect.matched_company_id)
    assert row["candidate_count"] == 2
    assert row["campaign_count"] == 2
    assert row["human_status"] == "mixed"
    assert row["analysis_count"] == 3
    assert row["latest_analysis_at"] is not None
    assert row["historical_fit_score"] is None

    detail = client.get(
        reverse("commercial-prospect", kwargs={"pk": prospect.matched_company_id})
    ).json()
    assert len(detail["candidates"]) == 2
    old_candidate = next(
        item for item in detail["candidates"] if item["id"] == str(prospect.id)
    )
    anchor_data = next(
        item for item in detail["candidates"] if item["id"] == str(anchor.id)
    )
    assert old_candidate["observed_facts"][0]["excerpt"] == prospect.observed_fact
    assert len(old_candidate["analyses"]) == 2
    assert all(
        analysis["schema_version"] == "commercial_hypotheses_v2_1"
        for analysis in old_candidate["analyses"]
    )
    assert old_candidate["review_history"][0]["note"] == previous.note
    assert old_candidate["campaign"]["segment"] == "retail"
    assert anchor_data["campaign"] is None
    assert anchor_data["source_key"] == "s2p19-company"
    assert anchor_data["evidence_quality"] == "sufficient"
    assert anchor_data["intent_status"] == "observed"
    assert anchor_data["has_exploitable_website_fact"] is True
    assert anchor_data["live_analysis_eligible"] is True
    assert anchor_data["analysis_eligibility"] == "eligible"
    assert anchor_data["campaign_assessments"][1]["segment"] == "industry"
    assert anchor_data["analyses"][0]["schema_version"] == "commercial_hypotheses_v3"
    assert detail["solution_catalog"]["labels"]["retail_pos"] == "Retail point of sale"
    assert "retired_id" not in detail["solution_catalog"]["labels"]
    assert anchor_data["analyses"][0]["response_data"]["commercial_hypotheses"][
        "campaign_opportunities"
    ][0]["solution_ids"] == ["retail_pos", "retired_id"]
    assert (
        anchor_data["analyses"][0]["response_data"]["commercial_hypotheses"][
            "campaign_opportunities"
        ][0]["campaign"]
        == "retail"
    )
    with patch(
        "apps.api.commercial.load_campaign_capabilities",
        side_effect=AnalysisInputError("invalid catalog"),
    ):
        without_catalog = client.get(
            reverse("commercial-prospect", kwargs={"pk": prospect.matched_company_id})
        ).json()
    assert without_catalog["solution_catalog"] is None
    old_analysis = next(
        item for item in without_catalog["candidates"] if item["id"] == str(anchor.id)
    )["analyses"][0]
    assert old_analysis["response_data"]["commercial_hypotheses"][
        "campaign_opportunities"
    ][0]["solution_ids"] == ["retail_pos", "retired_id"]


def test_anchor_assessed_campaigns_are_filterable_counted_and_sorted(
    anchor, prospect, reviewer
):
    standalone = Company.objects.create(
        name="Anchor only", region="Brussels", nace_codes=[]
    )
    anchor.matched_company = standalone
    anchor.save(update_fields=["matched_company"])
    client = APIClient()
    client.force_authenticate(reviewer)

    retail = client.get(
        reverse("commercial-prospects"), {"sector": "retail"}
    ).json()
    assert retail["count"] == 2
    industry = client.get(
        reverse("commercial-prospects"), {"sector": "industry"}
    ).json()
    assert industry["count"] == 1
    row = industry["results"][0]
    assert row["id"] == str(standalone.id)
    assert row["campaign_count"] == 2
    assert {campaign["segment"] for campaign in row["campaigns"]} == {
        "retail",
        "industry",
    }
    assert row["campaign_assessments"][1]["potential"] == "unknown"
    assert client.get(
        reverse("commercial-prospects"), {"sector": "odoo"}
    ).json()["count"] == 0

    ordered = client.get(
        reverse("commercial-prospects"), {"ordering": "-campaign_count"}
    ).json()["results"]
    assert [row["campaign_count"] for row in ordered] == [2, 1]
    assert ordered[0]["id"] == str(standalone.id)
    assert ordered[0]["historical_fit_score"] is None
    assert ordered[1]["historical_fit_score"] == 70
    assert [row["analysis_count"] for row in ordered] == [0, 1]
    by_analysis = client.get(
        reverse("commercial-prospects"), {"ordering": "-analysis_count"}
    ).json()["results"]
    assert by_analysis[0]["id"] == str(prospect.matched_company_id)
    by_fit = client.get(
        reverse("commercial-prospects"), {"ordering": "historical_fit_score"}
    ).json()["results"]
    assert by_fit[0]["historical_fit_score"] == 70
    detail = client.get(
        reverse("commercial-prospect", kwargs={"pk": standalone.id})
    ).json()
    assert {campaign["segment"] for campaign in detail["campaigns"]} == {
        "retail",
        "industry",
    }
    sectors = client.get(reverse("commercial-dashboard")).json()["sectors"]
    assert sectors == [
        {"campaign__segment": "industry", "count": 1},
        {"campaign__segment": "retail", "count": 2},
    ]


def test_review_targets_only_selected_candidate_and_is_additive(
    prospect, anchor, reviewer
):
    prior = CommercialReviewEvent.objects.create(
        candidate=prospect,
        reviewer=reviewer,
        status="accepted",
        priority="high",
        identity_status="confirmed",
        identity_url="https://example.test/",
        note="Old review",
    )
    client = APIClient()
    client.force_authenticate(reviewer)
    response = client.post(
        reverse("commercial-review", kwargs={"pk": anchor.pk}),
        {"status": "needs_research", "note": "Review transversal evidence"},
        format="json",
    )
    assert response.status_code == 201
    assert CommercialReviewEvent.objects.filter(candidate=prospect).count() == 1
    assert CommercialReviewEvent.objects.filter(candidate=anchor).count() == 1
    assert CommercialReviewEvent.objects.get(candidate=prospect) == prior
    detail = client.get(
        reverse("commercial-prospect", kwargs={"pk": prospect.matched_company_id})
    ).json()
    old_candidate = next(
        item for item in detail["candidates"] if item["id"] == str(prospect.id)
    )
    assert len(old_candidate["review_history"]) == 1
    assert old_candidate["review_history"][0]["note"] == "Old review"


def test_expired_evidence_is_not_listed_or_reviewed(prospect, reviewer):
    prospect.retention_expires_at = timezone.now() - timedelta(seconds=1)
    prospect.save()
    DiscoveryCandidate.objects.create(
        campaign=None,
        matched_company=prospect.matched_company,
        source_key="s2p19-company",
        opportunity_type="s2p19_evidence",
        source_url="https://example.test/",
        title="Anchor without retained source expiry",
        fingerprint="f" * 64,
        discovered_at=timezone.now(),
    )
    client = APIClient()
    client.force_authenticate(reviewer)
    assert client.get(reverse("commercial-prospects")).json()["count"] == 0
    assert (
        client.get(
            reverse("commercial-prospect", kwargs={"pk": prospect.matched_company_id})
        ).status_code
        == 404
    )
    assert (
        client.post(
            reverse("commercial-review", kwargs={"pk": prospect.pk}),
            {"status": "accepted"},
            format="json",
        ).status_code
        == 404
    )


def test_direct_website_candidate_is_included_without_analysis(company, reviewer):
    campaign = Campaign.objects.create(name="Retail", segment="retail")
    candidate = DiscoveryCandidate.objects.create(
        campaign=campaign,
        matched_company=company,
        source_key="website",
        source_url="https://example.test/catalogue",
        title="Direct website evidence",
        observed_fact="A product catalogue is available.",
        opportunity_type="qualified_opportunity",
        fingerprint="7" * 64,
        discovered_at=timezone.now(),
        retention_expires_at=timezone.now() + timedelta(days=365),
        provenance_metadata={"fact_id": "site:catalogue"},
    )
    client = APIClient()
    client.force_authenticate(reviewer)

    listing = client.get(reverse("commercial-prospects")).json()
    assert listing["count"] == 1
    assert listing["results"][0]["candidate_ids"] == [str(candidate.id)]
    detail = client.get(
        reverse("commercial-prospect", kwargs={"pk": company.id})
    ).json()
    source = detail["candidates"][0]
    assert source["source_key"] == "website"
    assert source["campaign"]["segment"] == "retail"
    assert source["observed_fact"] == "A product catalogue is available."
    assert source["observed_facts"][0]["excerpt"] == source["observed_fact"]
    assert source["analyses"] == []
    assert source["provenance_metadata"]["fact_id"] == "site:catalogue"


def test_anchor_without_non_name_website_fact_is_not_live_analysis_eligible(
    company, reviewer
):
    anchor = DiscoveryCandidate.objects.create(
        campaign=None,
        matched_company=company,
        source_key="s2p19-company",
        opportunity_type="s2p19_evidence",
        source_url="https://example.test/",
        title="Company identity only",
        observed_fact="Example",
        fingerprint="8" * 64,
        discovered_at=timezone.now(),
        retention_expires_at=timezone.now() + timedelta(days=365),
        provenance_metadata={
            "s2p19": {
                "has_exploitable_website_fact": False,
                "campaign_assessments": [
                    {
                        "campaign_id": "retail-id",
                        "segment": "retail",
                        "potential": "unknown",
                        "supporting_facts": [
                            {
                                "category": "company_name",
                                "excerpt": "Example",
                                "source_url": "https://example.test/",
                            },
                            {
                                "category": "operations",
                                "excerpt": "Filtered operational evidence.",
                                "source_url": "https://example.test/",
                            },
                        ],
                    }
                ],
            }
        },
    )
    client = APIClient()
    client.force_authenticate(reviewer)

    detail = client.get(
        reverse("commercial-prospect", kwargs={"pk": company.id})
    ).json()
    anchor_data = next(
        item for item in detail["candidates"] if item["id"] == str(anchor.id)
    )
    assert anchor_data["has_exploitable_website_fact"] is False
    assert anchor_data["live_analysis_eligible"] is False
    assert anchor_data["analysis_eligibility"] == "no_exploitable_website_fact"


def test_missing_exact_v3_gate_result_is_not_inferred_from_campaign_assessments(
    company, reviewer
):
    anchor = DiscoveryCandidate.objects.create(
        campaign=None,
        matched_company=company,
        source_key="s2p19-company",
        opportunity_type="s2p19_evidence",
        source_url="https://example.test/",
        title="Unverified gate result",
        fingerprint="6" * 64,
        discovered_at=timezone.now(),
        retention_expires_at=timezone.now() + timedelta(days=365),
        provenance_metadata={
            "s2p19": {
                "campaign_assessments": [
                    {
                        "campaign_id": "retail-id",
                        "segment": "retail",
                        "supporting_facts": [
                            {
                                "category": "operations",
                                "excerpt": "Could be filtered by v3.",
                                "source_url": "https://example.test/",
                            }
                        ],
                    }
                ]
            }
        },
    )
    client = APIClient()
    client.force_authenticate(reviewer)

    detail = client.get(
        reverse("commercial-prospect", kwargs={"pk": company.id})
    ).json()
    anchor_data = next(
        item for item in detail["candidates"] if item["id"] == str(anchor.id)
    )
    assert anchor_data["has_exploitable_website_fact"] is None
    assert anchor_data["live_analysis_eligible"] is None
    assert anchor_data["analysis_eligibility"] == "not_checked"


def test_dashboard_counts_companies_and_excludes_simulated_companies(
    prospect, anchor, reviewer
):
    simulated = Company.objects.create(
        name="Simulation",
        enterprise_number="9876543210",
        website="https://simulation.test/",
        region="Antwerp",
        nace_codes=[],
        is_simulated=True,
    )
    DiscoveryCandidate.objects.create(
        campaign=None,
        matched_company=simulated,
        source_key="simulated-s2p19-company",
        opportunity_type="s2p19_evidence",
        source_url="https://simulation.test/",
        title="Simulated evidence",
        fingerprint="e" * 64,
        discovered_at=timezone.now(),
        provenance_metadata={},
    )
    client = APIClient()
    client.force_authenticate(reviewer)
    dashboard = client.get(reverse("commercial-dashboard")).json()
    assert dashboard["candidates"] == 1
    assert dashboard["statuses"] == [{"human_status": "pending", "count": 1}]
    assert client.get(reverse("commercial-prospects")).json()["count"] == 2


def test_server_pagination_filter_and_stable_ordering(prospect, reviewer):
    company2 = Company.objects.create(
        name="Second",
        enterprise_number="1111111111",
        region="Brussels",
        nace_codes=[],
    )
    campaign = prospect.campaign
    DiscoveryCandidate.objects.bulk_create(
        [
            DiscoveryCandidate(
                campaign=campaign,
                matched_company=Company.objects.create(
                    name=f"Company {i}",
                    enterprise_number=f"{i:010d}",
                    region="Brussels",
                    nace_codes=[],
                ),
                source_key="persisted-website-facts",
                source_url="https://example.test/",
                title=f"Candidate {i}",
                fingerprint=f"{i:064x}",
                discovered_at=timezone.now(),
            )
            for i in range(25)
        ]
    )
    DiscoveryCandidate.objects.create(
        campaign=campaign,
        matched_company=company2,
        source_key="persisted-website-facts",
        source_url="https://second.test/",
        title="Second",
        fingerprint="f" * 64,
        discovered_at=timezone.now(),
    )
    client = APIClient()
    client.force_authenticate(reviewer)
    first = client.get(reverse("commercial-prospects"), {"ordering": "name"}).json()
    second = client.get(
        reverse("commercial-prospects"), {"ordering": "name", "page": 2}
    ).json()
    assert first["count"] == 27
    assert len(first["results"]) == 20
    assert len(second["results"]) == 7
    assert first["results"][0]["name"] == "Company 0"
    assert {item["id"] for item in first["results"]}.isdisjoint(
        {item["id"] for item in second["results"]}
    )
