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
)
from apps.discovery.providers import WebSearchProviderError
from apps.discovery.schemas import ProviderPage, SearchQuery, SearchResult


class PilotLimitReached(RuntimeError):
    pass


def lock_brave_pilot_budget() -> BravePilotBudget:
    key = BravePilotBudget.Key.INITIAL_CALIBRATION
    BravePilotBudget.objects.get_or_create(key=key)
    return BravePilotBudget.objects.select_for_update().get(key=key)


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


def reserve_enrichment_page(agent_run: AgentRun) -> None:
    with transaction.atomic():
        DiscoveryPilotUsage.objects.get_or_create(agent_run=agent_run)
        usage = DiscoveryPilotUsage.objects.select_for_update().get(agent_run=agent_run)
        limit = settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES
        if usage.enrichment_pages_attempted >= limit:
            raise PilotLimitReached(
                f"Enrichment page limit reached ({limit}); further pages stopped."
            )
        usage.enrichment_pages_attempted += 1
        usage.save(update_fields=["enrichment_pages_attempted", "updated_at"])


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
