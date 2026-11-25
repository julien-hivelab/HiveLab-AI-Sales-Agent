import json
from datetime import UTC, datetime

import httpx
import pytest
from django.core.management import call_command
from django.test import override_settings

from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.brave_search import BraveSearchProvider
from apps.discovery.pilot_queries import BRAVE_PILOT_QUERY_PLAN
from apps.discovery.providers import (
    SimulatedWebSearchProvider,
    WebSearchProviderError,
)
from apps.discovery.schemas import (
    DiscoveryLanguage,
    DiscoveryRegion,
    SearchQuery,
    SearchResult,
    SourceProvenance,
)
from apps.discovery.services import build_search_queries, get_discovery_config
from apps.discovery.web_search import (
    WebSearchConfigurationError,
    WebSearchService,
    create_web_search_provider,
)
from apps.signals.models import CompanySignal

pytestmark = pytest.mark.django_db


def seed_campaigns() -> None:
    call_command("seed_campaigns", verbosity=0)


def configure_odoo_campaign(
    *,
    keywords: list[str] | None = None,
    exclude_keywords: list[str] | None = None,
) -> Campaign:
    seed_campaigns()
    campaign = Campaign.objects.get(segment=Campaign.Segment.ODOO)
    discovery = campaign.filters["discovery"]
    discovery.update(
        {
            "regions": ["wallonia"],
            "languages": ["fr"],
            "include_keywords_by_language": {
                "fr": keywords if keywords is not None else ["migration ERP"]
            },
            "query_templates_by_language": {"fr": ['"{keyword}" {region}']},
            "exclude_keywords": exclude_keywords or [],
        }
    )
    campaign.save(update_fields=["filters"])
    return campaign


def make_result(url: str, title: str, excerpt: str = "") -> SearchResult:
    provenance = SourceProvenance(
        source_key="simulated",
        external_id=url,
        url=url,
        title=title,
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        excerpt=excerpt,
    )
    return SearchResult(
        title=title,
        url=url,
        excerpt=excerpt,
        relevance_score=0.75,
        provenance=provenance,
    )


def make_query() -> SearchQuery:
    return SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query='"migration ERP" wallonia',
    )


def brave_response(
    *,
    title: str = "Résultat simulé",
    url: str = "https://example.test/article",
    more_results_available: bool = False,
) -> dict[str, object]:
    return {
        "web": {
            "results": [
                {
                    "title": title,
                    "url": url,
                    "description": "Extrait factuel simulé.",
                }
            ]
        },
        "query": {"more_results_available": more_results_available},
    }


def test_campaign_query_defaults_are_localized_configurable_and_campaign_specific():
    seed_campaigns()
    odoo = Campaign.objects.get(segment=Campaign.Segment.ODOO)
    retail = Campaign.objects.get(segment=Campaign.Segment.RETAIL)
    odoo_config = get_discovery_config(odoo)
    retail_config = get_discovery_config(retail)

    queries = build_search_queries(
        odoo,
        odoo_config,
        [DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
    )
    assert any("migration ERP" in query.query for query in queries)
    assert any("ERP-migratie" in query.query for query in queries)
    assert any("ERP migration" in query.query for query in queries)
    assert {query.language for query in queries} == set(odoo_config.languages)
    assert {query.region for query in queries} == {
        DiscoveryRegion.WALLONIA,
        DiscoveryRegion.BRUSSELS,
    }
    assert all(query.campaign == "odoo" for query in queries)
    assert any(
        "winkelopening" in query.query
        for query in build_search_queries(
            retail, retail_config, [DiscoveryRegion.WALLONIA]
        )
    )


def test_seed_campaigns_preserves_custom_localized_defaults():
    configure_odoo_campaign(keywords=["custom French keyword"])
    campaign = Campaign.objects.get(segment=Campaign.Segment.ODOO)
    campaign.filters["discovery"]["query_templates_by_language"] = {
        "fr": ["custom {keyword} {region}"]
    }
    campaign.save(update_fields=["filters"])

    call_command("seed_campaigns", verbosity=0)

    campaign.refresh_from_db()
    discovery = campaign.filters["discovery"]
    assert discovery["include_keywords_by_language"] == {
        "fr": ["custom French keyword"]
    }
    assert discovery["query_templates_by_language"] == {
        "fr": ["custom {keyword} {region}"]
    }


def test_simulated_provider_paginates_deduplicates_and_marks_results_unverified():
    configure_odoo_campaign()
    query = make_query()
    provider = SimulatedWebSearchProvider(
        results_by_query={
            query.query: [
                make_result("https://example.test/a#top", "A"),
                make_result("https://example.test/b", "B"),
                make_result("https://example.test/a#other", "A duplicate"),
            ]
        }
    )
    with override_settings(WEB_SEARCH_PAGINATION_ENABLED=True):
        report = WebSearchService().search(
            campaign_segments=["odoo"],
            regions=[DiscoveryRegion.WALLONIA],
            provider=provider,
            max_queries=1,
            max_requests=5,
            max_results=10,
            page_size=1,
        )

    assert [str(result.url) for result in report.results] == [
        "https://example.test/a#top",
        "https://example.test/b",
    ]
    assert report.results[0].verified is False
    assert report.results[0].origins[0].campaign == "odoo"
    assert report.results[0].origins[0].query == query.query
    assert report.results[0].provenance.source_key == "simulated"
    assert report.stats["requests"] == 3
    assert report.stats["raw_results"] == 3
    assert report.stats["duplicate_urls"] == 1
    assert report.stats["unique_results"] == 2
    assert provider.requests_made == 3


def test_brave_pilot_plan_stops_pagination_after_six_twenty_result_pages():
    seed_campaigns()
    query_plan = list(BRAVE_PILOT_QUERY_PLAN)
    results_by_query = {
        query.query: [
            make_result(
                f"https://example.test/{index}",
                f"Fictional result {index}",
            )
            for index in range(query_index * 40, (query_index + 1) * 40)
        ]
        for query_index, query in enumerate(query_plan)
    }
    provider = SimulatedWebSearchProvider(results_by_query=results_by_query)

    with override_settings(WEB_SEARCH_PAGINATION_ENABLED=False):
        report = WebSearchService().search(
            campaign_segments=["odoo", "retail", "industry"],
            regions=[DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
            provider=provider,
            query_plan=query_plan,
            max_queries=6,
            max_requests=6,
            max_results=120,
            page_size=20,
        )

    assert len(query_plan) == 6
    assert {query.campaign for query in query_plan} == {
        "odoo",
        "retail",
        "industry",
    }
    assert [query.campaign for query in query_plan].count("odoo") == 2
    assert [query.campaign for query in query_plan].count("retail") == 2
    assert [query.campaign for query in query_plan].count("industry") == 2
    assert report.stats["requests"] == 6
    assert report.stats["raw_results"] == 120
    assert report.stats["unique_results"] == 120
    assert report.stats["pagination_disabled"] is True
    assert provider.requests_made == 6
    assert all(result.verified is False for result in report.results)


def test_service_applies_query_request_result_limits_and_exclusions():
    configure_odoo_campaign(
        keywords=["migration ERP", "intégration ERP"],
        exclude_keywords=["recruitment"],
    )
    query = make_query()
    provider = SimulatedWebSearchProvider(
        results_by_query={
            query.query: [
                make_result(
                    "https://example.test/recruitment",
                    "ERP recruitment",
                    "Hiring profiles",
                ),
                make_result("https://example.test/one", "ERP migration project"),
            ]
        }
    )
    report = WebSearchService().search(
        campaign_segments=["odoo"],
        regions=[DiscoveryRegion.WALLONIA],
        provider=provider,
        max_queries=1,
        max_requests=2,
        max_results=2,
        page_size=5,
    )

    assert report.stats["queries_available"] == 2
    assert report.stats["queries_selected"] == 1
    assert report.stats["queries_skipped_by_limit"] == 1
    assert report.stats["excluded_results"] == 1
    assert report.stats["result_limit_reached"] is True
    assert len(report.results) == 1
    assert "recruitment" not in str(report.results[0].url)


def test_simulated_provider_supports_empty_results_failures_and_request_caps():
    configure_odoo_campaign()
    query = make_query()
    empty_provider = SimulatedWebSearchProvider(empty_queries={query.query})
    empty_report = WebSearchService().search(
        campaign_segments=["odoo"],
        regions=[DiscoveryRegion.WALLONIA],
        provider=empty_provider,
        max_queries=1,
    )
    assert empty_report.results == ()
    assert empty_report.stats["requests"] == 1

    failed_provider = SimulatedWebSearchProvider(failures={query.query: 503})
    failed_report = WebSearchService().search(
        campaign_segments=["odoo"],
        regions=[DiscoveryRegion.WALLONIA],
        provider=failed_provider,
        max_queries=1,
    )
    assert failed_report.stats["failed_requests"] == 1
    assert failed_report.stats["errors"][0]["status_code"] == 503

    limited_provider = SimulatedWebSearchProvider(max_requests=0)
    with pytest.raises(WebSearchProviderError, match="request limit"):
        limited_provider.search([query], limit=1)


def test_default_provider_is_local_and_brave_requires_explicit_configuration(
    monkeypatch,
):
    with override_settings(WEB_SEARCH_PROVIDER="simulated", WEB_SEARCH_ENABLED=False):
        assert isinstance(create_web_search_provider(), SimulatedWebSearchProvider)

    def forbid_client(*args, **kwargs):
        raise AssertionError("A disabled provider must not create an HTTP client.")

    monkeypatch.setattr(httpx, "Client", forbid_client)
    with override_settings(WEB_SEARCH_PROVIDER="brave", WEB_SEARCH_ENABLED=False):
        with pytest.raises(WebSearchConfigurationError, match="disabled"):
            create_web_search_provider()
    with override_settings(
        WEB_SEARCH_PROVIDER="brave",
        WEB_SEARCH_ENABLED=True,
        BRAVE_SEARCH_API_KEY="",
    ):
        with pytest.raises(WebSearchConfigurationError, match="API_KEY"):
            create_web_search_provider()


def test_web_search_does_not_create_companies_or_signals():
    configure_odoo_campaign()
    before = (Company.objects.count(), CompanySignal.objects.count())

    report = WebSearchService().search(
        campaign_segments=["odoo"],
        regions=[DiscoveryRegion.WALLONIA],
        max_queries=1,
    )

    assert report.results
    assert (Company.objects.count(), CompanySignal.objects.count()) == before


def test_service_keeps_campaigns_isolated_in_query_provenance():
    seed_campaigns()

    report = WebSearchService().search(
        campaign_segments=["odoo", "retail", "industry"],
        regions=[DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
        max_queries=100,
        max_requests=100,
        max_results=100,
    )

    assert {result.origins[0].campaign for result in report.results} == {
        "odoo",
        "retail",
        "industry",
    }
    assert all(result.verified is False for result in report.results)
    assert all(result.provenance.source_key == "simulated" for result in report.results)
    assert report.stats["requests"] == 100


def test_brave_adapter_uses_documented_parameters_and_paginates_without_redirects():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        offset = int(request.url.params["offset"])
        payload = brave_response(
            title=f"Result {offset}",
            url=f"https://example.test/{offset}",
            more_results_available=offset == 0,
        )
        return httpx.Response(
            200,
            json=payload,
            headers={"X-RateLimit-Remaining": "7"},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = BraveSearchProvider(
        api_key="test-key",
        timeout_seconds=2,
        client=client,
    )
    first = provider.search([make_query()], limit=25)
    second = provider.search([make_query()], limit=10, cursor=first.next_cursor)
    client.close()

    assert first.next_cursor == "1"
    assert second.next_cursor is None
    assert first.items[0].verified is False
    assert first.items[0].origins[0].query == make_query().query
    assert first.metadata["x-ratelimit-remaining"] == "7"
    assert len(requests) == 2
    assert requests[0].url.params["count"] == "20"
    assert requests[0].url.params["offset"] == "0"
    assert requests[0].url.params["country"] == "BE"
    assert requests[0].url.params["search_lang"] == "fr"
    assert requests[0].headers["X-Subscription-Token"] == "test-key"


@pytest.mark.parametrize("status_code", [429, 503])
def test_brave_adapter_surfaces_http_errors_without_retries(status_code):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status_code,
            headers={
                "Retry-After": "30",
                "X-RateLimit-Remaining": "0",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = BraveSearchProvider(
        api_key="test-key",
        timeout_seconds=1,
        client=client,
    )
    with pytest.raises(WebSearchProviderError) as error:
        provider.search([make_query()], limit=5)
    client.close()

    assert error.value.status_code == status_code
    assert error.value.retry_after == "30"
    assert error.value.quota_headers["x-ratelimit-remaining"] == "0"
    assert provider.requests_made == 1
    assert len(calls) == 1


def test_brave_adapter_rejects_oversized_and_malformed_responses():
    payload = json.dumps(brave_response()).encode()

    def oversized_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload)

    client = httpx.Client(transport=httpx.MockTransport(oversized_handler))
    provider = BraveSearchProvider(
        api_key="test-key",
        timeout_seconds=1,
        max_response_bytes=10,
        client=client,
    )
    with pytest.raises(WebSearchProviderError, match="size limit"):
        provider.search([make_query()], limit=5)
    client.close()

    def malformed_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"web": {"results": []}})

    client = httpx.Client(transport=httpx.MockTransport(malformed_handler))
    provider = BraveSearchProvider(
        api_key="test-key",
        timeout_seconds=1,
        client=client,
    )
    with pytest.raises(WebSearchProviderError, match="pagination"):
        provider.search([make_query()], limit=5)
    client.close()
