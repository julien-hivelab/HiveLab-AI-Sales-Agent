import logging
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.discovery.brave_search import BraveSearchProvider
from apps.discovery.pilot_limits import BudgetedBraveSearchProvider, PilotLimitReached
from apps.discovery.pilot_queries import (
    BRAVE_PILOT_MAX_QUERIES,
    BRAVE_PILOT_MAX_REQUESTS,
    BRAVE_PILOT_MAX_RESULTS,
    BRAVE_PILOT_PAGE_SIZE,
)
from apps.discovery.providers import (
    SimulatedWebSearchProvider,
    WebSearchProvider,
    WebSearchProviderError,
)
from apps.discovery.retention import (
    CANDIDATE_RETENTION_CATEGORIES,
    SourceRetentionError,
    get_approved_policy,
    require_brave_storage_approval,
)
from apps.discovery.schemas import (
    DiscoveryLanguage,
    DiscoveryRegion,
    ProviderPage,
    SearchOrigin,
    SearchQuery,
    SearchResult,
)
from apps.discovery.services import (
    DiscoveryError,
    build_search_queries,
    contains_term,
    get_discovery_config,
)

logger = logging.getLogger(__name__)


class WebSearchError(ValueError):
    pass


class WebSearchConfigurationError(WebSearchError):
    pass


@dataclass(frozen=True)
class WebSearchReport:
    results: tuple[SearchResult, ...]
    stats: dict[str, object]


def create_web_search_provider() -> WebSearchProvider:
    provider_name = settings.WEB_SEARCH_PROVIDER
    if provider_name == "simulated":
        return SimulatedWebSearchProvider()
    if provider_name == "brave":
        if not settings.WEB_SEARCH_ENABLED:
            raise WebSearchConfigurationError(
                "Brave Search is disabled; set WEB_SEARCH_ENABLED=true explicitly."
            )
        if not settings.BRAVE_SEARCH_API_KEY:
            raise WebSearchConfigurationError(
                "BRAVE_SEARCH_API_KEY is required for the Brave provider."
            )
        return BraveSearchProvider(
            api_key=settings.BRAVE_SEARCH_API_KEY,
            timeout_seconds=settings.WEB_SEARCH_TIMEOUT_SECONDS,
            max_response_bytes=settings.WEB_SEARCH_MAX_RESPONSE_BYTES,
        )
    raise WebSearchConfigurationError(
        f"Unsupported web search provider: {provider_name!r}."
    )


class WebSearchService:
    def search(
        self,
        *,
        campaign_segments: list[str],
        regions: list[DiscoveryRegion],
        provider: WebSearchProvider | None = None,
        max_queries: int | None = None,
        max_requests: int | None = None,
        max_results: int | None = None,
        page_size: int | None = None,
        pagination_enabled: bool | None = None,
        query_plan: list[SearchQuery] | None = None,
        agent_run: AgentRun | None = None,
    ) -> WebSearchReport:
        if not campaign_segments:
            raise WebSearchError("At least one campaign is required.")
        if not regions:
            raise WebSearchError("At least one region is required.")

        max_queries = (
            settings.WEB_SEARCH_MAX_QUERIES if max_queries is None else max_queries
        )
        max_requests = (
            settings.WEB_SEARCH_MAX_REQUESTS if max_requests is None else max_requests
        )
        max_results = (
            settings.WEB_SEARCH_MAX_RESULTS if max_results is None else max_results
        )
        page_size = settings.WEB_SEARCH_PAGE_SIZE if page_size is None else page_size
        pagination_enabled = (
            settings.WEB_SEARCH_PAGINATION_ENABLED
            if pagination_enabled is None
            else pagination_enabled
        )
        for name, value in (
            ("max_queries", max_queries),
            ("max_requests", max_requests),
            ("max_results", max_results),
            ("page_size", page_size),
        ):
            if value < 1:
                raise WebSearchConfigurationError(f"{name} must be positive.")
        provider_name_hint = (
            getattr(provider, "provider_name", settings.WEB_SEARCH_PROVIDER)
            if provider is not None
            else settings.WEB_SEARCH_PROVIDER
        )
        if provider_name_hint == "brave":
            if not settings.WEB_SEARCH_ENABLED:
                raise WebSearchConfigurationError(
                    "Brave Search is disabled; set WEB_SEARCH_ENABLED=true explicitly."
                )
            if agent_run is None:
                raise WebSearchConfigurationError(
                    "A Brave search requires an AgentRun for pilot quota tracking."
                )
            try:
                require_brave_storage_approval()
                get_approved_policy(
                    "brave",
                    CANDIDATE_RETENTION_CATEGORIES,
                )
            except SourceRetentionError as exc:
                raise WebSearchConfigurationError(str(exc)) from exc
        campaigns = {
            campaign.segment: campaign
            for campaign in Campaign.objects.filter(
                segment__in=campaign_segments,
                enabled=True,
            )
        }
        missing = set(campaign_segments) - campaigns.keys()
        if missing:
            raise WebSearchError(
                "Unknown or disabled campaign(s): " + ", ".join(sorted(missing))
            )

        query_index: dict[
            tuple[str, DiscoveryRegion, DiscoveryLanguage, str],
            SearchQuery,
        ] = {}
        excluded_keywords: dict[str, list[str]] = {}
        for segment in dict.fromkeys(campaign_segments):
            campaign = campaigns[segment]
            try:
                config = get_discovery_config(campaign)
            except DiscoveryError as exc:
                raise WebSearchError(str(exc)) from exc
            for query in build_search_queries(campaign, config, regions):
                query_key = (
                    query.campaign,
                    query.region,
                    query.language,
                    query.query,
                )
                query_index.setdefault(query_key, query)
            excluded_keywords[segment] = config.exclude_keywords

        if query_plan is None:
            queries = list(query_index.values())
        else:
            queries = []
            seen_plan_queries = set()
            for query in query_plan:
                if query.campaign not in campaigns or query.region not in regions:
                    raise WebSearchError(
                        "A planned query references an unselected campaign or region."
                    )
                query_key = (
                    query.campaign,
                    query.region,
                    query.language,
                    query.query,
                )
                if query_key in seen_plan_queries:
                    raise WebSearchError("The query plan contains duplicate entries.")
                seen_plan_queries.add(query_key)
                queries.append(query)
        provider_instance = (
            provider if provider is not None else create_web_search_provider()
        )
        close_provider = provider is None
        provider_name = getattr(
            provider_instance, "provider_name", type(provider_instance).__name__
        )
        if provider_name == "brave":
            if not isinstance(provider_instance, BudgetedBraveSearchProvider):
                if agent_run is None:
                    raise WebSearchConfigurationError(
                        "A Brave search requires an AgentRun for pilot quota tracking."
                    )
                provider_instance = BudgetedBraveSearchProvider(
                    provider_instance,
                    agent_run,
                )
            max_queries = min(
                max_queries,
                settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
            )
            max_requests = min(
                max_requests,
                settings.WEB_SEARCH_MAX_REQUESTS,
                settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
                BRAVE_PILOT_MAX_REQUESTS,
            )
            max_queries = min(
                max_queries,
                settings.WEB_SEARCH_MAX_QUERIES,
                BRAVE_PILOT_MAX_QUERIES,
            )
            max_results = min(
                max_results,
                settings.WEB_SEARCH_MAX_RESULTS,
                BRAVE_PILOT_MAX_RESULTS,
            )
            page_size = min(
                page_size,
                settings.WEB_SEARCH_PAGE_SIZE,
                BRAVE_PILOT_PAGE_SIZE,
            )
        selected_queries = queries[:max_queries]
        stats: dict[str, object] = {
            "provider": provider_name,
            "campaigns": list(dict.fromkeys(campaign_segments)),
            "queries_available": len(queries),
            "queries_selected": len(selected_queries),
            "queries_skipped_by_limit": len(queries) - len(selected_queries),
            "requests": 0,
            "pages": 0,
            "raw_results": 0,
            "unique_results": 0,
            "duplicate_urls": 0,
            "excluded_results": 0,
            "failed_requests": 0,
            "request_limit_reached": False,
            "result_limit_reached": False,
            "pagination_limit_reached": False,
            "pagination_enabled": pagination_enabled,
            "pagination_disabled": False,
            "quota_headers": {},
            "errors": [],
        }
        unique_results: dict[str, SearchResult] = {}
        stop_search = False

        try:
            for query_index, query in enumerate(selected_queries):
                cursor = None
                visited_cursors: set[str] = set()
                while True:
                    requests_made = int(stats["requests"])
                    if requests_made >= max_requests:
                        stats["request_limit_reached"] = True
                        stop_search = True
                        break
                    remaining = max_results - int(stats["raw_results"])
                    if remaining <= 0:
                        stats["result_limit_reached"] = True
                        stop_search = True
                        break

                    request_limit = min(page_size, remaining)
                    stats["requests"] = requests_made + 1
                    try:
                        page = provider_instance.search(
                            [query],
                            limit=request_limit,
                            cursor=cursor,
                        )
                    except PilotLimitReached:
                        stats["requests"] = requests_made
                        stats["request_limit_reached"] = True
                        stop_search = True
                        break
                    except WebSearchProviderError as exc:
                        stats["failed_requests"] = int(stats["failed_requests"]) + 1
                        self._record_error(stats, query, exc)
                        if exc.status_code in {401, 403, 429} or (
                            exc.status_code is not None and exc.status_code >= 500
                        ):
                            stop_search = True
                        break

                    if not isinstance(page, ProviderPage):
                        raise WebSearchError(
                            "Web search provider returned an invalid page."
                        )
                    if len(page.items) > request_limit:
                        self._record_error(
                            stats,
                            query,
                            WebSearchError(
                                "Web search provider exceeded the requested page size."
                            ),
                        )
                        stop_search = True
                        break
                    stats["pages"] = int(stats["pages"]) + 1
                    page_metadata = page.metadata
                    quota_headers = stats["quota_headers"]
                    if isinstance(quota_headers, dict):
                        quota_headers.update(
                            {
                                key: value
                                for key, value in page_metadata.items()
                                if key.casefold().startswith("x-ratelimit-")
                            }
                        )
                    if page_metadata.get("pagination_limit_reached") is True:
                        stats["pagination_limit_reached"] = True

                    stats["raw_results"] = int(stats["raw_results"]) + len(page.items)
                    for result in page.items:
                        if not isinstance(result, SearchResult):
                            raise WebSearchError(
                                "Web search provider returned a malformed result."
                            )
                        if self._is_excluded(result, excluded_keywords[query.campaign]):
                            stats["excluded_results"] = (
                                int(stats["excluded_results"]) + 1
                            )
                            continue
                        normalized = self._normalize_result(
                            result,
                            query,
                            provider_name,
                        )
                        result_key = self._canonical_url(str(normalized.url))
                        existing = unique_results.get(result_key)
                        if existing is None:
                            unique_results[result_key] = normalized
                            continue
                        stats["duplicate_urls"] = int(stats["duplicate_urls"]) + 1
                        merged_origins = list(existing.origins)
                        for origin in normalized.origins:
                            if origin not in merged_origins:
                                merged_origins.append(origin)
                        unique_results[result_key] = existing.model_copy(
                            update={"origins": merged_origins}
                        )

                    if stats["raw_results"] >= max_results:
                        stats["result_limit_reached"] = True
                        stop_search = True
                        break
                    next_cursor = page.next_cursor
                    if next_cursor is None:
                        break
                    if next_cursor == cursor or next_cursor in visited_cursors:
                        self._record_error(
                            stats,
                            query,
                            WebSearchError(
                                "Provider returned a repeated pagination cursor."
                            ),
                        )
                        break
                    if not pagination_enabled:
                        stats["pagination_disabled"] = True
                        break
                    visited_cursors.add(next_cursor)
                    cursor = next_cursor

                if stop_search:
                    break
                if int(stats["requests"]) >= max_requests and query_index + 1 < len(
                    selected_queries
                ):
                    stats["request_limit_reached"] = True
                    break
        finally:
            if close_provider:
                close = getattr(provider_instance, "close", None)
                if callable(close):
                    close()

        stats["unique_results"] = len(unique_results)
        logger.info(
            "Web search completed provider=%s requests=%s results=%s errors=%s",
            provider_name,
            stats["requests"],
            stats["unique_results"],
            len(stats["errors"]),
        )
        return WebSearchReport(
            results=tuple(unique_results.values()),
            stats=stats,
        )

    @staticmethod
    def _record_error(
        stats: dict[str, object],
        query: SearchQuery,
        error: Exception,
    ) -> None:
        errors = stats["errors"]
        if not isinstance(errors, list):
            raise RuntimeError("Invalid web search error statistics.")
        error_data: dict[str, object] = {
            "campaign": query.campaign,
            "query": query.query,
            "message": str(error),
        }
        if isinstance(error, WebSearchProviderError):
            error_data["status_code"] = error.status_code
            error_data["retry_after"] = error.retry_after
            error_data["retryable"] = error.retryable
            quota_headers = stats["quota_headers"]
            if isinstance(quota_headers, dict):
                quota_headers.update(error.quota_headers)
        errors.append(error_data)

    @staticmethod
    def _is_excluded(result: SearchResult, excluded_keywords: list[str]) -> bool:
        text = f"{result.title} {result.excerpt}"
        return any(contains_term(text, keyword) for keyword in excluded_keywords)

    @staticmethod
    def _normalize_result(
        result: SearchResult,
        query: SearchQuery,
        provider_name: str,
    ) -> SearchResult:
        provenance = result.provenance.model_copy(
            update={"source_key": provider_name, "url": result.url}
        )
        return result.model_copy(
            update={
                "provenance": provenance,
                "origins": [
                    SearchOrigin(
                        campaign=query.campaign,
                        region=query.region,
                        language=query.language,
                        query=query.query,
                    )
                ],
                "verified": False,
            }
        )

    @staticmethod
    def _canonical_url(url: str) -> str:
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").casefold()
        port = parsed.port
        netloc = hostname
        if port is not None and not (
            (parsed.scheme.casefold() == "https" and port == 443)
            or (parsed.scheme.casefold() == "http" and port == 80)
        ):
            netloc = f"{hostname}:{port}"
        path = parsed.path or "/"
        return urlunsplit((parsed.scheme.casefold(), netloc, path, parsed.query, ""))
