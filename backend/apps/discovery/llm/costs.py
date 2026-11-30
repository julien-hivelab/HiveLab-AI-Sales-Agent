from decimal import Decimal

from django.conf import settings

from apps.discovery.llm.factory import pricing_for
from apps.discovery.llm.providers import LLMProviderError

_ONE_MILLION = Decimal(1_000_000)


def max_output_tokens(input_token_upper_bound: int) -> int:
    limit = settings.LLM_MAX_TOKENS_PER_COMPANY - input_token_upper_bound
    if limit < 1:
        raise LLMProviderError(
            "Persisted input exceeds LLM_MAX_TOKENS_PER_COMPANY; no request was sent."
        )
    return min(limit, settings.LLM_MAX_OUTPUT_TOKENS)


def maximum_call_cost(
    provider: str,
    model: str,
    input_token_upper_bound: int,
    output_token_limit: int,
) -> Decimal:
    if provider in {"mock", "ollama"}:
        return Decimal("0")
    rates = pricing_for(provider, model)
    if rates is None:
        raise LLMProviderError(
            f"No LLM_MODEL_PRICING_JSON rates are configured for {provider}:{model}."
        )
    input_cost = (
        Decimal(input_token_upper_bound)
        * rates["input_usd_per_1m_tokens"]
        / _ONE_MILLION
    )
    output_cost = (
        Decimal(output_token_limit) * rates["output_usd_per_1m_tokens"] / _ONE_MILLION
    )
    return input_cost + output_cost


def estimated_call_cost(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> Decimal:
    if provider in {"mock", "ollama"}:
        return Decimal("0")
    rates = pricing_for(provider, model)
    if rates is None:
        raise LLMProviderError(
            f"No LLM_MODEL_PRICING_JSON rates are configured for {provider}:{model}."
        )
    return (
        Decimal(input_tokens) * rates["input_usd_per_1m_tokens"]
        + Decimal(output_tokens) * rates["output_usd_per_1m_tokens"]
    ) / _ONE_MILLION
