import hashlib
from typing import Protocol

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.discovery.models import BraveRequestAttempt, DiscoveryPilotUsage
from apps.discovery.providers import WebSearchProviderError
from apps.discovery.schemas import ProviderPage, SearchQuery, SearchResult


class PilotLimitReached(RuntimeError):
    pass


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
        DiscoveryPilotUsage.objects.get_or_create(agent_run=agent_run)
        usage = DiscoveryPilotUsage.objects.select_for_update().get(agent_run=agent_run)
        limit = settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS
        if usage.request_attempts >= limit:
            raise PilotLimitReached(
                f"Brave request limit reached ({limit}); further requests stopped."
            )
        usage.request_attempts += 1
        usage.save(update_fields=["request_attempts", "updated_at"])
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
