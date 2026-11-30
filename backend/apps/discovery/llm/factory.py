from urllib.parse import urlsplit

from django.conf import settings

from apps.discovery.llm.providers import (
    LLMProvider,
    LLMProviderError,
    MockLLMProvider,
    OllamaNativeProvider,
    OllamaOpenAICompatibleProvider,
    OpenAICompatibleProvider,
)

PROVIDER_NAMES = frozenset({"mock", "ollama", "openai_compatible"})


def _validate_endpoint(value: str, *, allow_http: bool) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ({"http", "https"} if allow_http else {"https"})
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        protocol = "HTTP(S)" if allow_http else "HTTPS"
        raise LLMProviderError(
            f"LLM endpoint must be a valid {protocol} base URL without credentials."
        )
    return value.rstrip("/")


def create_provider(provider_name: str) -> LLMProvider:
    provider_name = provider_name.strip().casefold()
    if provider_name not in PROVIDER_NAMES:
        raise LLMProviderError(f"Unsupported LLM provider {provider_name!r}.")
    if provider_name == "mock":
        return MockLLMProvider()
    if provider_name == "ollama":
        base_url = _validate_endpoint(
            settings.LLM_OLLAMA_BASE_URL,
            allow_http=True,
        )
        if settings.LLM_OLLAMA_API_MODE == "native":
            return OllamaNativeProvider(
                base_url=base_url,
                timeout_seconds=settings.LLM_HTTP_TIMEOUT_SECONDS,
                think=(
                    None
                    if settings.LLM_OLLAMA_THINK == "auto"
                    else settings.LLM_OLLAMA_THINK == "true"
                ),
            )
        if not base_url.endswith("/v1"):
            base_url = f"{base_url}/v1"
        return OllamaOpenAICompatibleProvider(
            base_url=base_url,
            api_key=None,
            timeout_seconds=settings.LLM_HTTP_TIMEOUT_SECONDS,
        )

    if not settings.LLM_OPENAI_COMPATIBLE_API_KEY:
        raise LLMProviderError(
            "LLM_OPENAI_COMPATIBLE_API_KEY is required for this provider."
        )
    base_url = _validate_endpoint(
        settings.LLM_OPENAI_COMPATIBLE_BASE_URL,
        allow_http=False,
    )
    return OpenAICompatibleProvider(
        base_url=base_url,
        api_key=settings.LLM_OPENAI_COMPATIBLE_API_KEY,
        timeout_seconds=settings.LLM_HTTP_TIMEOUT_SECONDS,
    )


def pricing_for(provider_name: str, model: str) -> dict[str, object] | None:
    return settings.LLM_MODEL_PRICING.get(f"{provider_name}:{model}")
