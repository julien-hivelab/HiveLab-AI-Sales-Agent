import hashlib
from decimal import Decimal
from typing import Protocol

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.discovery.models import (
    BravePilotBudget,
    BraveRequestAttempt,
    DiscoveryPilotUsage,
    WebsitePilotBudget,
    WebsitePilotCompanyUsage,
)
from apps.discovery.providers import WebSearchProviderError
from apps.discovery.schemas import ProviderPage, SearchQuery, SearchResult


class PilotLimitReached(RuntimeError):
    pass


S2_P13_BUDGET_KEYS = frozenset(
    {
        WebsitePilotBudget.Key.S2_P13_RETAIL,
        WebsitePilotBudget.Key.S2_P13_WHOLESALE,
        WebsitePilotBudget.Key.S2_P13_INDUSTRY,
    }
)


def website_pilot_http_limit(budget_key: str) -> int:
    if budget_key == WebsitePilotBudget.Key.S2_P18:
        return 600
    if budget_key == WebsitePilotBudget.Key.S2_P09 or budget_key in S2_P13_BUDGET_KEYS:
        return 60
    return 30


def website_pilot_global_limits(budget_key: str) -> tuple[int, int, int]:
    if budget_key == WebsitePilotBudget.Key.S2_P18:
        return 100, 300, 150
    companies = 5 if budget_key == WebsitePilotBudget.Key.S2_P12 else 10
    pages = 15 if budget_key == WebsitePilotBudget.Key.S2_P12 else 30
    return (
        min(settings.DISCOVERY_PILOT_MAX_COMPANIES, companies),
        min(settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES, pages),
        min(settings.DISCOVERY_PILOT_MAX_CANDIDATES, 15),
    )


def lock_brave_pilot_budget() -> BravePilotBudget:
    key = BravePilotBudget.Key.INITIAL_CALIBRATION
    BravePilotBudget.objects.get_or_create(key=key)
    return BravePilotBudget.objects.select_for_update().get(key=key)


def lock_website_pilot_budget(
    key: str = WebsitePilotBudget.Key.S2_P06,
) -> WebsitePilotBudget:
    if key not in WebsitePilotBudget.Key.values:
        raise ValueError(f"Unknown website pilot budget key: {key!r}.")
    WebsitePilotBudget.objects.get_or_create(key=key)
    return WebsitePilotBudget.objects.select_for_update().get(key=key)


class SearchProvider(Protocol):
    provider_name: str

    def search(
        self,
        queries: list[SearchQuery],
        *,
        limit: int,
        cursor: str | None = None,
    ) -> ProviderPage[SearchResult]: ...


def reserve_brave_request(
    *,
    agent_run: AgentRun,
    query: SearchQuery,
) -> BraveRequestAttempt:
    with transaction.atomic():
        budget = lock_brave_pilot_budget()
        DiscoveryPilotUsage.objects.get_or_create(agent_run=agent_run)
        usage = DiscoveryPilotUsage.objects.select_for_update().get(agent_run=agent_run)
        limit = settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS
        if usage.request_attempts >= limit or budget.request_attempts >= limit:
            raise PilotLimitReached(
                f"Brave request limit reached ({limit}); further requests stopped."
            )

        unit_price = settings.BRAVE_SEARCH_PRICE_PER_1000_USD
        max_budget = settings.BRAVE_PILOT_MAX_BUDGET_USD
        if (
            not settings.BRAVE_SEARCH_PRICE_CONFIRMED
            or not settings.BRAVE_SEARCH_PRICE_REFERENCE
            or unit_price is None
            or max_budget is None
        ):
            raise PilotLimitReached(
                "A confirmed Brave price and maximum pilot budget are required."
            )
        if budget.request_attempts and (
            budget.price_per_1000_usd != unit_price
            or budget.max_budget_usd != max_budget
            or budget.price_reference != settings.BRAVE_SEARCH_PRICE_REFERENCE
        ):
            raise PilotLimitReached(
                "The confirmed Brave price or budget changed after the first "
                "attempt; further requests stopped."
            )
        if not budget.request_attempts:
            budget.price_per_1000_usd = unit_price
            budget.max_budget_usd = max_budget
            budget.price_reference = settings.BRAVE_SEARCH_PRICE_REFERENCE
        reserved_spend = (
            Decimal(budget.request_attempts + 1)
            * budget.price_per_1000_usd
            / Decimal(1000)
        )
        if reserved_spend > budget.max_budget_usd:
            raise PilotLimitReached(
                "The Brave pilot budget would be exceeded; further requests stopped."
            )

        usage.request_attempts += 1
        usage.save(update_fields=["request_attempts", "updated_at"])
        budget.request_attempts += 1
        budget.save(
            update_fields=[
                "request_attempts",
                "price_per_1000_usd",
                "max_budget_usd",
                "price_reference",
                "updated_at",
            ]
        )
        query_hash = hashlib.sha256(query.query.encode()).hexdigest()
        return BraveRequestAttempt.objects.create(
            usage=usage,
            campaign_segment=query.campaign,
            query_fingerprint=query_hash,
        )


def finish_brave_request(
    attempt: BraveRequestAttempt,
    *,
    status: str,
    response_status: int | None = None,
) -> None:
    BraveRequestAttempt.objects.filter(pk=attempt.pk).update(
        status=status,
        response_status=response_status,
        finished_at=timezone.now(),
    )


def reserve_enrichment_page(
    agent_run: AgentRun,
    *,
    company_key: str = "test-company",
    global_pilot: bool = False,
    budget_key: str = WebsitePilotBudget.Key.S2_P06,
) -> None:
    with transaction.atomic():
        pilot_budget = lock_website_pilot_budget(budget_key) if global_pilot else None
        DiscoveryPilotUsage.objects.get_or_create(agent_run=agent_run)
        usage = DiscoveryPilotUsage.objects.select_for_update().get(agent_run=agent_run)
        limit = settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES
        if usage.enrichment_pages_attempted >= limit:
            raise PilotLimitReached(
                f"Enrichment page limit reached ({limit}); further pages stopped."
            )
        if pilot_budget is not None:
            if not company_key.strip():
                raise ValueError("A company key is required for website pilot quotas.")
            company_usage = WebsitePilotCompanyUsage.objects.filter(
                budget=pilot_budget,
                company_key=company_key,
            ).first()
            if company_usage is None:
                company_limit, _, _ = website_pilot_global_limits(budget_key)
                if pilot_budget.companies_attempted >= company_limit:
                    raise PilotLimitReached(
                        f"Website company limit reached ({company_limit}); "
                        "further companies stopped."
                    )
                company_usage = WebsitePilotCompanyUsage.objects.create(
                    budget=pilot_budget,
                    company_key=company_key,
                )
                pilot_budget.companies_attempted += 1
            else:
                company_usage = (
                    WebsitePilotCompanyUsage.objects.select_for_update().get(
                        pk=company_usage.pk
                    )
                )
            company_page_limit = min(
                settings.DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY,
                3,
            )
            if company_usage.pages_attempted >= company_page_limit:
                raise PilotLimitReached(
                    f"Website page limit reached for company ({company_page_limit})."
                )
            _, pilot_page_limit, _ = website_pilot_global_limits(budget_key)
            if pilot_budget.pages_attempted >= pilot_page_limit:
                raise PilotLimitReached(
                    f"Website pilot page limit reached ({pilot_page_limit})."
                )
            company_usage.pages_attempted += 1
            company_usage.save(update_fields=["pages_attempted", "updated_at"])
            pilot_budget.pages_attempted += 1
            pilot_budget.save(
                update_fields=[
                    "companies_attempted",
                    "pages_attempted",
                    "updated_at",
                ]
            )
        usage.enrichment_pages_attempted += 1
        usage.save(update_fields=["enrichment_pages_attempted", "updated_at"])


def reserve_enrichment_http_request(
    agent_run: AgentRun,
    *,
    global_pilot: bool = False,
    budget_key: str = WebsitePilotBudget.Key.S2_P06,
) -> None:
    with transaction.atomic():
        pilot_budget = lock_website_pilot_budget(budget_key) if global_pilot else None
        DiscoveryPilotUsage.objects.get_or_create(agent_run=agent_run)
        usage = DiscoveryPilotUsage.objects.select_for_update().get(agent_run=agent_run)
        limit = settings.DISCOVERY_PILOT_MAX_HTTP_REQUESTS
        profile_limit = website_pilot_http_limit(budget_key)
        pilot_limit = (
            profile_limit
            if budget_key == WebsitePilotBudget.Key.S2_P18
            else min(limit, profile_limit)
        )
        if usage.enrichment_http_requests_attempted >= limit or (
            pilot_budget is not None
            and pilot_budget.http_requests_attempted >= pilot_limit
        ):
            raise PilotLimitReached(
                f"Enrichment HTTP request limit reached ({pilot_limit}); further "
                "requests stopped."
            )
        if pilot_budget is not None:
            pilot_budget.http_requests_attempted += 1
            pilot_budget.save(update_fields=["http_requests_attempted", "updated_at"])
        usage.enrichment_http_requests_attempted += 1
        usage.save(update_fields=["enrichment_http_requests_attempted", "updated_at"])


def reserve_search_request(agent_run: AgentRun, *, limit: int) -> None:
    with transaction.atomic():
        DiscoveryPilotUsage.objects.get_or_create(agent_run=agent_run)
        usage = DiscoveryPilotUsage.objects.select_for_update().get(agent_run=agent_run)
        if usage.request_attempts >= limit:
            raise PilotLimitReached(
                f"Search request limit reached ({limit}); further requests stopped."
            )
        usage.request_attempts += 1
        usage.save(update_fields=["request_attempts", "updated_at"])


class BudgetedSearchProvider:
    def __init__(
        self,
        provider: SearchProvider,
        agent_run: AgentRun,
        *,
        max_requests: int,
    ) -> None:
        self._provider = provider
        self._agent_run = agent_run
        self._max_requests = max_requests
        self.provider_name = provider.provider_name

    def search(
        self,
        queries: list[SearchQuery],
        *,
        limit: int,
        cursor: str | None = None,
    ) -> ProviderPage[SearchResult]:
        if len(queries) != 1:
            raise ValueError("Budgeted search accepts exactly one query.")
        reserve_search_request(self._agent_run, limit=self._max_requests)
        return self._provider.search(queries, limit=limit, cursor=cursor)


class BudgetedBraveSearchProvider:
    def __init__(self, provider: SearchProvider, agent_run: AgentRun) -> None:
        self._provider = provider
        self._agent_run = agent_run
        self.provider_name = provider.provider_name

    def search(
        self,
        queries: list[SearchQuery],
        *,
        limit: int,
        cursor: str | None = None,
    ) -> ProviderPage[SearchResult]:
        if self.provider_name != "brave":
            return self._provider.search(queries, limit=limit, cursor=cursor)
        if len(queries) != 1:
            raise ValueError("Brave provider accepts exactly one query.")

        attempt = reserve_brave_request(
            agent_run=self._agent_run,
            query=queries[0],
        )
        try:
            page = self._provider.search(queries, limit=limit, cursor=cursor)
        except WebSearchProviderError as exc:
            finish_brave_request(
                attempt,
                status=BraveRequestAttempt.Status.FAILED,
                response_status=exc.status_code,
            )
            raise
        except Exception:
            finish_brave_request(
                attempt,
                status=BraveRequestAttempt.Status.FAILED,
            )
            raise
        finish_brave_request(
            attempt,
            status=BraveRequestAttempt.Status.COMPLETED,
        )
        return page

    def close(self) -> None:
        close = getattr(self._provider, "close", None)
        if callable(close):
            close()
