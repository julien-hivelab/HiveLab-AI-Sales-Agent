from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import close_old_connections, connection, connections
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.audit.orchestration import new_run_state
from apps.companies.models import Company
from apps.discovery.candidates import (
    CandidateReviewError,
    candidate_fingerprint,
    persist_search_candidates,
    review_candidate,
)
from apps.discovery.models import (
    BravePilotBudget,
    BraveRequestAttempt,
    DiscoveryCandidate,
    DiscoveryPilotUsage,
    SourceRetentionPolicy,
)
from apps.discovery.pilot_limits import (
    BudgetedBraveSearchProvider,
    PilotLimitReached,
    reserve_brave_request,
    reserve_enrichment_http_request,
    reserve_enrichment_page,
)
from apps.discovery.pilot_queries import BRAVE_PILOT_QUERY_PLAN
from apps.discovery.providers import ProviderPage, WebSearchProviderError
from apps.discovery.retention import SourceRetentionError
from apps.discovery.retention_purge import run_retention_purge
from apps.discovery.schemas import (
    DiscoveryLanguage,
    DiscoveryRegion,
    SearchOrigin,
    SearchQuery,
    SearchResult,
    SourceProvenance,
)
from apps.discovery.web_search import WebSearchConfigurationError, WebSearchService
from apps.enrichment.tasks import search_campaigns_task
from apps.signals.models import CompanySignal

pytestmark = pytest.mark.django_db(transaction=True)


def _seed_campaigns():
    call_command("seed_campaigns", verbosity=0)


def _approved_policy(source_key, **periods):
    approver = get_user_model().objects.create_user(
        username=f"retention-approver-{source_key}"
    )
    fields = {
        "search_results": "search_results_retention_days",
        "result_urls": "result_urls_retention_days",
        "result_titles": "result_titles_retention_days",
        "result_excerpts": "result_excerpts_retention_days",
        "fingerprints": "fingerprints_retention_days",
        "source_records": "source_records_retention_days",
        "page_content": "page_content_retention_days",
        "facts": "facts_retention_days",
        "signals": "signals_retention_days",
        "signal_evidence": "signal_evidence_retention_days",
        "company_data": "company_data_retention_days",
        "technical_metadata": "technical_metadata_retention_days",
        "audit_metadata": "audit_metadata_retention_days",
    }
    values = {fields[category]: days for category, days in periods.items()}
    return SourceRetentionPolicy.objects.create(
        source_key=source_key,
        approved=True,
        approval_reference="test-only policy fixture",
        approved_at=timezone.now(),
        approved_by=approver,
        **values,
    )


def _run() -> AgentRun:
    return AgentRun.objects.create(
        workflow_type="discovery_orchestration",
        status=AgentRun.Status.RUNNING,
        input_data={},
        result_data=new_run_state(["discovery", "web_search"]),
    )


def _brave_settings(**overrides):
    settings = {
        "WEB_SEARCH_ENABLED": True,
        "BRAVE_SEARCH_RESULT_STORAGE_APPROVED": True,
        "BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE": "test-only contract fixture",
        "BRAVE_SEARCH_PRICE_CONFIRMED": True,
        "BRAVE_SEARCH_PRICE_REFERENCE": "test-only tariff fixture",
        "BRAVE_SEARCH_PRICE_PER_1000_USD": Decimal("5"),
        "BRAVE_PILOT_MAX_BUDGET_USD": Decimal("0.03"),
    }
    return settings | overrides


def _result(
    *,
    url="https://search.example.test/result/1",
    title="Acme Systems | Odoo migration",
    excerpt="Project in Wallonia.",
    campaigns=("odoo",),
    retrieved_at=None,
):
    retrieved_at = retrieved_at or datetime(2026, 1, 1, tzinfo=UTC)
    origins = [
        SearchOrigin(
            campaign=campaign,
            region=DiscoveryRegion.WALLONIA,
            language=DiscoveryLanguage.FRENCH,
            query=f"ERP in wallonia ({campaign})",
        )
        for campaign in campaigns
    ]
    provenance = SourceProvenance(
        source_key="simulated-web-search",
        external_id=url,
        url=url,
        title=title,
        retrieved_at=retrieved_at,
        excerpt=excerpt,
    )
    return SearchResult(
        title=title,
        url=url,
        excerpt=excerpt,
        relevance_score=0.8,
        origins=origins,
        provenance=provenance,
    )


def test_persists_candidate_without_creating_company_or_signal():
    _seed_campaigns()
    run = _run()
    company = Company.objects.create(
        name="Acme Systems",
        enterprise_number="0123456749",
        domain="acme.example.test",
        region="wallonia",
    )
    result = _result(
        url="https://acme.example.test/case-study",
        excerpt="BCE 0123.456.749. ERP migration in Wallonia.",
    )
    before_company_count = Company.objects.count()

    counts = persist_search_candidates(agent_run=run, results=(result,))

    candidate = DiscoveryCandidate.objects.get()
    assert counts == {"created": 1, "duplicates": 0, "limit_reached": 0}
    assert candidate.review_status == DiscoveryCandidate.ReviewStatus.PENDING
    assert candidate.proposed_name == "Acme Systems"
    assert candidate.proposed_enterprise_number == "0123456749"
    assert candidate.matched_company == company
    assert "BCE number" in candidate.match_reason
    assert Company.objects.count() == before_company_count
    assert not CompanySignal.objects.filter(
        verification_status=CompanySignal.VerificationStatus.VERIFIED
    ).exists()


def test_unidentified_candidate_is_pending_without_fabricated_identity():
    _seed_campaigns()
    run = _run()
    result = _result(title="ERP migration services in Wallonia")

    persist_search_candidates(agent_run=run, results=(result,))

    candidate = DiscoveryCandidate.objects.get()
    assert candidate.review_status == DiscoveryCandidate.ReviewStatus.PENDING
    assert candidate.proposed_name == ""
    assert candidate.proposed_enterprise_number == ""
    assert candidate.matched_company is None
    assert Company.objects.count() == 0


def test_shared_domain_is_ambiguous_and_contradictory_bce_is_not_matched():
    _seed_campaigns()
    run = _run()
    Company.objects.create(name="First Ltd", domain="shared.example.test")
    Company.objects.create(name="Second Ltd", domain="shared.example.test")
    shared = _result(url="https://shared.example.test/article")
    persist_search_candidates(agent_run=run, results=(shared,))

    shared_candidate = DiscoveryCandidate.objects.get()
    assert shared_candidate.review_status == DiscoveryCandidate.ReviewStatus.AMBIGUOUS
    assert shared_candidate.matched_company is None

    known_bce = Company.objects.create(
        name="BCE Company",
        enterprise_number="0123456749",
        domain="bce-company.example.test",
        region="wallonia",
    )
    different_domain_company = Company.objects.create(
        name="Domain Company",
        domain="other.example.test",
    )
    conflicting = _result(
        url="https://other.example.test/article",
        title="BCE Company | ERP",
        excerpt="BCE 0123.456.749 Wallonia",
    )
    persist_search_candidates(agent_run=run, results=(conflicting,))

    conflict_candidate = DiscoveryCandidate.objects.exclude(
        pk=shared_candidate.pk
    ).get()
    assert conflict_candidate.review_status == DiscoveryCandidate.ReviewStatus.AMBIGUOUS
    assert conflict_candidate.matched_company is None
    assert known_bce.pk != different_domain_company.pk

    name_bce_conflict = _result(
        url="https://unknown.example.test/article",
        title="BCE Company | ERP",
        excerpt="BCE 0123.456.848 in Wallonia.",
    )
    persist_search_candidates(agent_run=run, results=(name_bce_conflict,))
    name_conflict_candidate = DiscoveryCandidate.objects.exclude(
        pk__in=[shared_candidate.pk, conflict_candidate.pk]
    ).get()
    assert (
        name_conflict_candidate.review_status
        == DiscoveryCandidate.ReviewStatus.AMBIGUOUS
    )
    assert name_conflict_candidate.matched_company is None


def test_same_result_is_deduplicated_per_campaign_but_retained_across_campaigns():
    _seed_campaigns()
    run = _run()
    result = _result(
        url="https://search.example.test/shared?utm_source=first",
        campaigns=("odoo", "retail"),
    )

    first = persist_search_candidates(agent_run=run, results=(result,))
    second = persist_search_candidates(agent_run=run, results=(result,))

    assert first == {"created": 2, "duplicates": 0, "limit_reached": 0}
    assert second == {"created": 0, "duplicates": 2, "limit_reached": 0}
    assert DiscoveryCandidate.objects.count() == 2
    assert set(
        DiscoveryCandidate.objects.values_list("campaign__segment", flat=True)
    ) == {
        "odoo",
        "retail",
    }
    assert candidate_fingerprint(
        campaign_segment="odoo",
        source_url="https://search.example.test/shared?utm_source=second#section",
    ) == candidate_fingerprint(
        campaign_segment="odoo",
        source_url="https://www.search.example.test/shared?utm_source=first",
    )
    assert candidate_fingerprint(
        campaign_segment="odoo",
        source_url=(
            "https://search.example.test/shared?page=2"
            "&email=contact%40example.test&session_id=private"
        ),
    ) == candidate_fingerprint(
        campaign_segment="odoo",
        source_url="https://search.example.test/shared?page=2",
    )


def test_distinct_results_from_known_domain_propose_the_same_company():
    _seed_campaigns()
    run = _run()
    company = Company.objects.create(
        name="Known Company",
        domain="known.example.test",
        region="wallonia",
    )
    results = (
        _result(
            url="https://known.example.test/news/one",
            title="Known Company | First update",
        ),
        _result(
            url="https://known.example.test/news/two",
            title="Known Company | Second update",
        ),
    )

    persist_search_candidates(agent_run=run, results=results)

    assert DiscoveryCandidate.objects.count() == 2
    assert set(
        DiscoveryCandidate.objects.values_list("matched_company_id", flat=True)
    ) == {company.pk}


def test_acceptance_and_rejection_are_transactional_and_idempotent():
    _seed_campaigns()
    run = _run()
    persist_search_candidates(
        agent_run=run,
        results=(
            _result(
                url="https://new.example.test/erp",
                title="New Company | ERP",
            ),
        ),
    )
    candidate = DiscoveryCandidate.objects.get()

    updated, company = review_candidate(
        candidate_id=str(candidate.pk),
        action=DiscoveryCandidate.ReviewStatus.ACCEPTED,
    )
    repeated, repeated_company = review_candidate(
        candidate_id=str(candidate.pk),
        action=DiscoveryCandidate.ReviewStatus.ACCEPTED,
    )

    assert updated.review_status == DiscoveryCandidate.ReviewStatus.ACCEPTED
    assert company is not None
    assert company.pk == repeated_company.pk
    assert repeated.pk == candidate.pk
    assert Company.objects.filter(name="New Company").count() == 1

    rejected_result = _result(
        url="https://rejected.example.test/erp",
        title="Rejected Company | ERP",
    )
    persist_search_candidates(agent_run=run, results=(rejected_result,))
    rejected = DiscoveryCandidate.objects.get(source_url=str(rejected_result.url))
    before = Company.objects.count()
    review_candidate(
        candidate_id=str(rejected.pk),
        action=DiscoveryCandidate.ReviewStatus.REJECTED,
    )
    with pytest.raises(CandidateReviewError, match="cannot be accepted"):
        review_candidate(
            candidate_id=str(rejected.pk),
            action=DiscoveryCandidate.ReviewStatus.ACCEPTED,
        )
    assert Company.objects.count() == before


def test_admin_exposes_candidate_review_and_accept_action():
    _seed_campaigns()
    run = _run()
    persist_search_candidates(
        agent_run=run,
        results=(
            _result(
                url="https://admin.example.test/erp",
                title="Admin Review Company | ERP",
            ),
        ),
    )
    candidate = DiscoveryCandidate.objects.get()
    admin_user = get_user_model().objects.create_superuser(
        username="candidate-reviewer",
        email="reviewer@example.test",
        password="test-password",
    )
    client = Client()
    client.force_login(admin_user)

    response = client.get(reverse("admin:discovery_discoverycandidate_changelist"))
    assert response.status_code == 200
    assert b"Admin Review Company" in response.content

    response = client.post(
        reverse("admin:discovery_discoverycandidate_changelist"),
        {
            "action": "accept_candidates",
            "_selected_action": [str(candidate.pk)],
            "index": "0",
        },
    )
    assert response.status_code == 302
    candidate.refresh_from_db()
    assert candidate.review_status == DiscoveryCandidate.ReviewStatus.ACCEPTED
    assert candidate.matched_company is not None


def test_concurrent_acceptance_creates_only_one_company():
    if connection.vendor != "postgresql":
        pytest.skip("Concurrent row/advisory locks are validated on PostgreSQL.")
    _seed_campaigns()
    run = _run()
    persist_search_candidates(
        agent_run=run,
        results=(
            _result(
                url="https://new.example.test/erp",
                title="Concurrent Company | ERP",
            ),
        ),
    )
    candidate_id = str(DiscoveryCandidate.objects.get().pk)
    barrier = Barrier(2)

    def accept():
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            return review_candidate(
                candidate_id=candidate_id,
                action=DiscoveryCandidate.ReviewStatus.ACCEPTED,
            )[1].pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        company_ids = list(executor.map(lambda _: accept(), range(2)))

    assert company_ids[0] == company_ids[1]
    assert Company.objects.filter(name="Concurrent Company").count() == 1


class _FakeBraveProvider:
    provider_name = "brave"

    def __init__(self):
        self.calls = 0

    def search(self, queries, *, limit, cursor=None):
        self.calls += 1
        return ProviderPage[SearchResult](items=[])


def test_brave_request_and_enrichment_page_caps_are_recorded_before_work():
    run = _run()
    query = SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query="ERP Wallonia",
    )
    fake_provider = _FakeBraveProvider()
    budgeted = BudgetedBraveSearchProvider(fake_provider, run)
    with override_settings(
        **_brave_settings(
            DISCOVERY_PILOT_MAX_BRAVE_REQUESTS=2,
            BRAVE_PILOT_MAX_BUDGET_USD=Decimal("0.01"),
        )
    ):
        budgeted.search([query], limit=1)
        budgeted.search([query], limit=1)
        with pytest.raises(PilotLimitReached, match="Brave request limit"):
            budgeted.search([query], limit=1)
    usage = DiscoveryPilotUsage.objects.get(agent_run=run)
    assert usage.request_attempts == 2
    assert fake_provider.calls == 2
    assert (
        usage.brave_request_attempts.filter(
            status=BraveRequestAttempt.Status.COMPLETED
        ).count()
        == 2
    )

    with override_settings(DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES=1):
        reserve_enrichment_page(run, global_pilot=True)
        with pytest.raises(PilotLimitReached, match="Enrichment page limit"):
            reserve_enrichment_page(run, global_pilot=True)
    usage.refresh_from_db()
    assert usage.enrichment_pages_attempted == 1


def test_enrichment_http_request_cap_is_enforced_for_retries():
    run = _run()
    retry_run = _run()
    with override_settings(DISCOVERY_PILOT_MAX_HTTP_REQUESTS=2):
        reserve_enrichment_http_request(run, global_pilot=True)
        reserve_enrichment_http_request(run, global_pilot=True)
        with pytest.raises(PilotLimitReached, match="HTTP request limit"):
            reserve_enrichment_http_request(retry_run, global_pilot=True)

    usage = DiscoveryPilotUsage.objects.get(agent_run=run)
    assert usage.enrichment_http_requests_attempted == 2
    retry_usage = DiscoveryPilotUsage.objects.filter(agent_run=retry_run).first()
    assert retry_usage is None


def test_enrichment_page_and_company_caps_survive_new_agent_runs():
    first_run = _run()
    retry_run = _run()
    with override_settings(
        DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES=2,
        DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY=1,
        DISCOVERY_PILOT_MAX_COMPANIES=1,
    ):
        reserve_enrichment_page(
            first_run,
            company_key="bce:0123456789",
            global_pilot=True,
        )
        with pytest.raises(PilotLimitReached, match="page limit reached for company"):
            reserve_enrichment_page(
                retry_run,
                company_key="bce:0123456789",
                global_pilot=True,
            )
        with pytest.raises(PilotLimitReached, match="company limit reached"):
            reserve_enrichment_page(
                retry_run,
                company_key="bce:0987654321",
                global_pilot=True,
            )


def test_brave_request_cap_is_atomic_under_concurrency():
    if connection.vendor != "postgresql":
        pytest.skip("Concurrent database quotas are validated on PostgreSQL.")
    run = _run()
    query = SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query="ERP Wallonia",
    )
    barrier = Barrier(8)

    def reserve(_):
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            reserve_brave_request(agent_run=run, query=query)
            return True
        except PilotLimitReached:
            return False
        finally:
            connections.close_all()

    with override_settings(
        **_brave_settings(
            DISCOVERY_PILOT_MAX_BRAVE_REQUESTS=3,
            BRAVE_PILOT_MAX_BUDGET_USD=Decimal("0.015"),
        )
    ):
        with ThreadPoolExecutor(max_workers=8) as executor:
            reservations = list(executor.map(reserve, range(8)))

    assert sum(reservations) == 3
    usage = DiscoveryPilotUsage.objects.get(agent_run=run)
    assert usage.request_attempts == 3
    assert usage.brave_request_attempts.count() == 3


def test_failed_brave_attempt_is_counted_again_on_retry():
    run = _run()
    query = SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query="ERP Wallonia",
    )

    class RetryOnceProvider(_FakeBraveProvider):
        def search(self, queries, *, limit, cursor=None):
            self.calls += 1
            if self.calls == 1:
                raise WebSearchProviderError("temporary", status_code=503)
            return ProviderPage[SearchResult](items=[])

    provider = RetryOnceProvider()
    budgeted = BudgetedBraveSearchProvider(provider, run)
    with override_settings(**_brave_settings()):
        with pytest.raises(WebSearchProviderError):
            budgeted.search([query], limit=1)
        budgeted.search([query], limit=1)

    usage = DiscoveryPilotUsage.objects.get(agent_run=run)
    assert usage.request_attempts == 2
    assert (
        usage.brave_request_attempts.filter(
            status=BraveRequestAttempt.Status.FAILED
        ).count()
        == 1
    )
    assert (
        usage.brave_request_attempts.filter(
            status=BraveRequestAttempt.Status.COMPLETED
        ).count()
        == 1
    )


def test_brave_budget_counts_uncertain_attempts_before_provider_call():
    run = _run()
    query = SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query="ERP Wallonia",
    )
    provider = _FakeBraveProvider()
    budgeted = BudgetedBraveSearchProvider(provider, run)

    with override_settings(
        **_brave_settings(
            BRAVE_PILOT_MAX_BUDGET_USD=Decimal("0.005"),
        )
    ):
        budgeted.search([query], limit=1)
        with pytest.raises(PilotLimitReached, match="budget would be exceeded"):
            budgeted.search([query], limit=1)

    assert provider.calls == 1
    assert BravePilotBudget.objects.get().request_attempts == 1


def test_brave_budget_cannot_be_changed_after_first_attempt():
    run = _run()
    query = SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query="ERP Wallonia",
    )
    provider = _FakeBraveProvider()
    budgeted = BudgetedBraveSearchProvider(provider, run)

    with override_settings(**_brave_settings()):
        budgeted.search([query], limit=1)
    with override_settings(
        **_brave_settings(
            BRAVE_SEARCH_PRICE_PER_1000_USD=Decimal("4"),
            BRAVE_PILOT_MAX_BUDGET_USD=Decimal("0.024"),
            BRAVE_SEARCH_PRICE_REFERENCE="different test tariff",
        )
    ):
        with pytest.raises(PilotLimitReached, match="price or budget changed"):
            budgeted.search([query], limit=1)

    budget = BravePilotBudget.objects.get()
    assert provider.calls == 1
    assert budget.request_attempts == 1
    assert budget.price_per_1000_usd == Decimal("5")
    assert budget.price_reference == "test-only tariff fixture"


def test_brave_request_cap_is_global_across_agent_runs():
    if connection.vendor != "postgresql":
        pytest.skip("Global concurrent quotas are validated on PostgreSQL.")
    runs = [_run(), _run()]
    query = SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query="ERP Wallonia",
    )
    barrier = Barrier(8)

    def reserve(_):
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            run = AgentRun.objects.get(pk=runs[_ % len(runs)].pk)
            reserve_brave_request(agent_run=run, query=query)
            return True
        except PilotLimitReached:
            return False
        finally:
            connections.close_all()

    with override_settings(
        **_brave_settings(
            DISCOVERY_PILOT_MAX_BRAVE_REQUESTS=2,
            BRAVE_PILOT_MAX_BUDGET_USD=Decimal("0.01"),
        )
    ):
        with ThreadPoolExecutor(max_workers=8) as executor:
            reservations = list(executor.map(reserve, range(8)))

    budget = BravePilotBudget.objects.get()
    assert sum(reservations) == 2
    assert budget.request_attempts == 2
    assert BraveRequestAttempt.objects.count() == 2


def test_web_search_service_requires_run_and_enforces_brave_tracking():
    _seed_campaigns()
    run = _run()
    provider = _FakeBraveProvider()
    with override_settings(
        **_brave_settings(
            DISCOVERY_PILOT_MAX_BRAVE_REQUESTS=1,
            BRAVE_PILOT_MAX_BUDGET_USD=Decimal("0.005"),
        )
    ):
        _approved_policy(
            "brave",
            search_results=2,
            result_urls=2,
            result_titles=2,
            result_excerpts=2,
            fingerprints=2,
            technical_metadata=2,
            audit_metadata=2,
        )
        with pytest.raises(WebSearchConfigurationError, match="AgentRun"):
            WebSearchService().search(
                campaign_segments=["odoo"],
                regions=[DiscoveryRegion.WALLONIA],
                provider=provider,
                max_queries=1,
            )
        assert provider.calls == 0

        report = WebSearchService().search(
            campaign_segments=["odoo"],
            regions=[DiscoveryRegion.WALLONIA],
            provider=provider,
            max_queries=5,
            max_requests=5,
            agent_run=run,
        )

    assert report.stats["requests"] == 1
    assert report.stats["queries_selected"] == 1
    assert report.stats["queries_skipped_by_limit"] > 0
    assert provider.calls == 1
    assert DiscoveryPilotUsage.objects.get(agent_run=run).request_attempts == 1


def test_brave_search_requires_contractual_storage_approval_before_provider_call():
    _seed_campaigns()
    run = _run()
    _approved_policy(
        "brave",
        search_results=2,
        result_urls=2,
        result_titles=2,
        result_excerpts=2,
        fingerprints=2,
        technical_metadata=2,
        audit_metadata=2,
    )
    provider = _FakeBraveProvider()

    with override_settings(
        **_brave_settings(
            BRAVE_SEARCH_RESULT_STORAGE_APPROVED=False,
            BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE="",
        )
    ):
        with pytest.raises(WebSearchConfigurationError, match="contractual approval"):
            WebSearchService().search(
                campaign_segments=["odoo"],
                regions=[DiscoveryRegion.WALLONIA],
                provider=provider,
                max_queries=1,
                agent_run=run,
            )

    assert provider.calls == 0
    assert not BravePilotBudget.objects.exists()


def test_brave_pilot_limits_six_requests_one_page_each_and_fifteen_candidates():
    _seed_campaigns()
    _approved_policy(
        "brave",
        search_results=2,
        result_urls=2,
        result_titles=2,
        result_excerpts=2,
        fingerprints=2,
        technical_metadata=2,
        audit_metadata=2,
    )
    run = _run()

    class TwentyResultPages:
        provider_name = "brave"

        def __init__(self):
            self.calls = 0

        def search(self, queries, *, limit, cursor=None):
            assert len(queries) == 1
            assert limit == 20
            assert cursor is None
            query = queries[0]
            start = self.calls * 20
            self.calls += 1
            items = []
            for index in range(start, start + 20):
                url = f"https://buyer-{index}.example.test/news"
                provenance = SourceProvenance(
                    source_key="brave",
                    external_id=f"brave-{index}",
                    url=url,
                    title=f"Fictional Buyer {index} | Odoo migration",
                    retrieved_at=timezone.now(),
                    excerpt="Fictional test result.",
                )
                items.append(
                    SearchResult(
                        title=provenance.title,
                        url=url,
                        excerpt=provenance.excerpt,
                        origins=[
                            SearchOrigin(
                                campaign=query.campaign,
                                region=query.region,
                                language=query.language,
                                query=query.query,
                            )
                        ],
                        verified=False,
                        provenance=provenance,
                    )
                )
            return ProviderPage[SearchResult](
                items=items,
                next_cursor="1",
            )

    provider = TwentyResultPages()
    overrides = _brave_settings(
        WEB_SEARCH_MAX_QUERIES=6,
        WEB_SEARCH_MAX_REQUESTS=6,
        WEB_SEARCH_MAX_RESULTS=120,
        WEB_SEARCH_PAGE_SIZE=100,
        WEB_SEARCH_PAGINATION_ENABLED=False,
        DISCOVERY_PILOT_MAX_BRAVE_REQUESTS=6,
        DISCOVERY_PILOT_MAX_CANDIDATES=15,
    )
    with override_settings(**overrides):
        report = WebSearchService().search(
            campaign_segments=["odoo", "retail", "industry"],
            regions=[DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
            provider=provider,
            query_plan=list(BRAVE_PILOT_QUERY_PLAN),
            max_queries=50,
            max_requests=50,
            max_results=1000,
            page_size=100,
            agent_run=run,
        )
    assert provider.calls == 6
    assert report.stats["requests"] == 6
    assert report.stats["raw_results"] == 120
    assert report.stats["pagination_disabled"] is True
    budget = BravePilotBudget.objects.get()
    assert budget.request_attempts == 6
    assert budget.candidates_retained == 0
    assert DiscoveryCandidate.objects.count() == 0
    assert Company.objects.count() == 0
    assert not CompanySignal.objects.filter(
        verification_status=CompanySignal.VerificationStatus.VERIFIED
    ).exists()


def test_candidate_cap_stops_new_persistence_explicitly():
    _seed_campaigns()
    run = _run()
    results = tuple(
        _result(
            url=f"https://search.example.test/result/{number}",
            title=f"Candidate {number} | ERP",
        )
        for number in range(3)
    )

    with override_settings(DISCOVERY_PILOT_MAX_CANDIDATES=2):
        counts = persist_search_candidates(agent_run=run, results=results)

    assert counts == {"created": 2, "duplicates": 0, "limit_reached": 1}
    assert DiscoveryCandidate.objects.count() == 2
    assert DiscoveryPilotUsage.objects.get(agent_run=run).candidates_retained == 2


def test_brave_candidate_requires_contractual_storage_approval_even_with_policy():
    _seed_campaigns()
    run = _run()
    _approved_policy(
        "brave",
        search_results=2,
        result_urls=2,
        result_titles=2,
        result_excerpts=2,
        fingerprints=2,
        technical_metadata=2,
        audit_metadata=2,
    )
    result = _result()
    result = result.model_copy(
        update={
            "provenance": result.provenance.model_copy(update={"source_key": "brave"})
        }
    )
    with pytest.raises(
        SourceRetentionError,
        match="explicit contractual approval",
    ):
        persist_search_candidates(agent_run=run, results=(result,))
    assert not DiscoveryCandidate.objects.exists()
    assert settings.WEB_SEARCH_ENABLED is False


def test_expired_provider_candidates_are_purgeable_without_deleting_simulated_data():
    _seed_campaigns()
    run = _run()
    expired_result = _result(url="https://simulated.example.test/expired")
    retained_result = _result(url="https://simulated.example.test/retained")
    persist_search_candidates(
        agent_run=run,
        results=(expired_result, retained_result),
    )
    DiscoveryCandidate.objects.filter(source_url=expired_result.url).update(
        retention_expires_at=timezone.now()
    )

    preview = run_retention_purge(dry_run=True)
    assert preview.counts["candidates"] == 1
    assert DiscoveryCandidate.objects.count() == 2
    run_retention_purge(dry_run=False)
    assert list(DiscoveryCandidate.objects.values_list("source_url", flat=True)) == [
        "https://simulated.example.test/retained"
    ]


@pytest.mark.parametrize("dry_run", [True, False])
def test_search_task_persists_only_review_candidates_and_respects_dry_run(
    dry_run,
    monkeypatch,
):
    _seed_campaigns()
    run = AgentRun.objects.create(
        workflow_type="discovery_orchestration",
        status=AgentRun.Status.PENDING,
        input_data={
            "campaigns": ["odoo"],
            "regions": ["wallonia"],
            "sources": ["discovery", "web_search"],
            "mode": "simulated",
            "dry_run": dry_run,
        },
        result_data=new_run_state(["discovery", "web_search"]),
    )
    monkeypatch.setattr("apps.enrichment.tasks._schedule_enrichment", lambda _: None)

    with patch(
        "apps.discovery.brave_search.httpx.Client",
        side_effect=AssertionError("Simulated search must not create an HTTP client."),
    ):
        search_campaigns_task.apply(args=[str(run.pk)], throw=True)

    if dry_run:
        assert not DiscoveryCandidate.objects.exists()
        assert not DiscoveryPilotUsage.objects.filter(agent_run=run).exists()
    else:
        assert 0 < DiscoveryCandidate.objects.count() <= 30
        usage = DiscoveryPilotUsage.objects.get(agent_run=run)
        assert usage.candidates_retained == DiscoveryCandidate.objects.count()
        assert all(
            candidate.review_status == DiscoveryCandidate.ReviewStatus.PENDING
            for candidate in DiscoveryCandidate.objects.all()
        )
        search_campaigns_task.apply(args=[str(run.pk)], throw=True)
        usage.refresh_from_db()
        assert usage.candidates_retained == DiscoveryCandidate.objects.count()
    assert Company.objects.count() == 0
    assert not CompanySignal.objects.filter(
        verification_status=CompanySignal.VerificationStatus.VERIFIED
    ).exists()
