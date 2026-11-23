import json
import logging
from hashlib import sha256

import httpx
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from apps.discovery.providers import WebSearchProviderError
from apps.discovery.schemas import (
    ProviderPage,
    SearchOrigin,
    SearchQuery,
    SearchResult,
    SourceProvenance,
)

logger = logging.getLogger(__name__)

BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_MAX_PAGE_SIZE = 20
BRAVE_MAX_OFFSET = 9
BRAVE_QUOTA_HEADERS = {
    "x-ratelimit-limit",
    "x-ratelimit-policy",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
}


class BraveSearchProvider:
    provider_name = "brave"

    def __init__(
        self,
        *,
        api_key: str,
        timeout_seconds: float,
        max_response_bytes: int = 1_048_576,
        client: httpx.Client | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("A Brave Search API key is required.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if max_response_bytes < 1:
            raise ValueError("max_response_bytes must be positive.")

        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
        )
        self._owns_client = client is None
        self.requests_made = 0

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def search(
        self,
        queries: list[SearchQuery],
        *,
        limit: int,
        cursor: str | None = None,
    ) -> ProviderPage[SearchResult]:
        if len(queries) != 1:
            raise ValueError("Brave provider accepts exactly one search query.")
        if limit < 1:
            raise ValueError("limit must be positive.")

        query = queries[0]
        offset = self._parse_offset(cursor)
        self.requests_made += 1
        params = {
            "q": query.query,
            "count": min(limit, BRAVE_MAX_PAGE_SIZE),
            "offset": offset,
            "search_lang": query.language.value,
            "country": "BE",
        }

        try:
            with self._client.stream(
                "GET",
                BRAVE_SEARCH_URL,
                params=params,
                headers={"X-Subscription-Token": self._api_key},
                timeout=self._timeout_seconds,
                follow_redirects=False,
            ) as response:
                quota_headers = self._quota_headers(response.headers)
                if not 200 <= response.status_code < 300:
                    retry_after = response.headers.get("Retry-After")
                    raise WebSearchProviderError(
                        f"Brave Search returned HTTP {response.status_code}.",
                        status_code=response.status_code,
                        retry_after=retry_after,
                        quota_headers=quota_headers,
                    )

                content = bytearray()
                for chunk in response.iter_bytes():
                    if len(content) + len(chunk) > self._max_response_bytes:
                        raise WebSearchProviderError(
                            "Brave Search response exceeded the configured size limit.",
                            status_code=response.status_code,
                            quota_headers=quota_headers,
                        )
                    content.extend(chunk)
        except httpx.RequestError as exc:
            raise WebSearchProviderError(
                f"Brave Search request failed: {type(exc).__name__}.",
                retryable=True,
            ) from exc
        finally:
            logger.info("Brave Search request count: %d", self.requests_made)

        try:
            payload = json.loads(content)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise WebSearchProviderError("Brave Search returned invalid JSON.") from exc

        try:
            web_results = payload["web"]["results"]
            more_results_available = payload["query"]["more_results_available"]
        except (KeyError, TypeError) as exc:
            raise WebSearchProviderError(
                "Brave Search response is missing required pagination or result data."
            ) from exc
        if not isinstance(web_results, list) or not isinstance(
            more_results_available, bool
        ):
            raise WebSearchProviderError(
                "Brave Search response contains invalid result or pagination data."
            )

        results = [
            self._make_result(result, query)
            for result in web_results
            if isinstance(result, dict)
        ]
        if len(results) != len(web_results):
            raise WebSearchProviderError(
                "Brave Search response contains a malformed result."
            )

        pagination_limit_reached = more_results_available and offset == BRAVE_MAX_OFFSET
        next_cursor = (
            str(offset + 1)
            if more_results_available and not pagination_limit_reached
            else None
        )
        metadata: dict[str, str | int | bool | None] = {
            **quota_headers,
            "provider_requests": self.requests_made,
            "pagination_limit_reached": pagination_limit_reached,
        }
        return ProviderPage[SearchResult](
            items=results,
            next_cursor=next_cursor,
            total_estimate=None,
            metadata=metadata,
        )

    @staticmethod
    def _parse_offset(cursor: str | None) -> int:
        if cursor is None:
            return 0
        try:
            offset = int(cursor)
        except ValueError as exc:
            raise ValueError("Invalid Brave Search offset cursor.") from exc
        if str(offset) != cursor or not 0 <= offset <= BRAVE_MAX_OFFSET:
            raise ValueError("Invalid Brave Search offset cursor.")
        return offset

    @staticmethod
    def _quota_headers(headers: httpx.Headers) -> dict[str, str]:
        return {
            key: value
            for key, value in headers.items()
            if key.casefold() in BRAVE_QUOTA_HEADERS
        }

    @staticmethod
    def _make_result(result: dict[str, object], query: SearchQuery) -> SearchResult:
        try:
            title = result["title"]
            url = result["url"]
            excerpt = result.get("description", "")
            if not isinstance(title, str) or not isinstance(url, str):
                raise TypeError("Result title and URL must be strings.")
            if not isinstance(excerpt, str):
                raise TypeError("Result description must be a string.")

            title = title[:500]
            excerpt = excerpt[:2000]
            source_id = sha256(url.encode("utf-8")).hexdigest()
            provenance = SourceProvenance(
                source_key="brave",
                external_id=source_id,
                url=url,
                title=title,
                retrieved_at=timezone.now(),
                excerpt=excerpt,
            )
            return SearchResult(
                title=title,
                url=url,
                excerpt=excerpt,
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
        except (KeyError, TypeError, PydanticValidationError) as exc:
            raise WebSearchProviderError(
                "Brave Search returned a malformed result."
            ) from exc
