import json
from dataclasses import dataclass, field
from typing import Protocol

import httpx


class LLMProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class LLMCompletion:
    content: str
    input_tokens: int | None
    output_tokens: int | None
    metrics: dict[str, int | bool | str] = field(default_factory=dict)


class LLMProvider(Protocol):
    name: str

    def check_model_available(self, model: str) -> None: ...

    def close(self) -> None: ...

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_output_tokens: int,
        json_schema: dict[str, object],
    ) -> LLMCompletion: ...


def _url(base_url: str, suffix: str) -> str:
    return f"{base_url.rstrip('/')}/{suffix.lstrip('/')}"


def _response_json(response: httpx.Response, action: str) -> dict[str, object]:
    if response.is_error:
        raise LLMProviderError(
            f"{action} failed with HTTP status {response.status_code}."
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise LLMProviderError(f"{action} returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise LLMProviderError(f"{action} returned an invalid response shape.")
    return payload


def _token_count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class OpenAICompatibleProvider:
    name = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        timeout_seconds: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.Client(
            timeout=timeout_seconds,
            headers=headers,
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self.client.close()

    def check_model_available(self, model: str) -> None:
        try:
            response = self.client.get(_url(self.base_url, "models"))
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"Model availability check failed ({type(exc).__name__})."
            ) from exc
        payload = _response_json(response, "Model availability check")
        models = payload.get("data")
        available = (
            {
                entry.get("id")
                for entry in models
                if isinstance(entry, dict) and isinstance(entry.get("id"), str)
            }
            if isinstance(models, list)
            else set()
        )
        if model not in available and f"{model}:latest" not in available:
            raise LLMProviderError(
                f"Configured model {model!r} is not available at the endpoint."
            )

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_output_tokens: int,
        json_schema: dict[str, object],
    ) -> LLMCompletion:
        del json_schema
        try:
            response = self.client.post(
                _url(self.base_url, "chat/completions"),
                json={
                    "model": model,
                    "messages": messages,
                    "max_tokens": max_output_tokens,
                    "response_format": {"type": "json_object"},
                    "stream": False,
                },
            )
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"LLM completion failed ({type(exc).__name__})."
            ) from exc
        payload = _response_json(response, "LLM completion")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMProviderError("LLM completion contained no choices.")
        first_choice = choices[0]
        message = (
            first_choice.get("message") if isinstance(first_choice, dict) else None
        )
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMProviderError("LLM completion did not contain text content.")
        usage = payload.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return LLMCompletion(
            content=content,
            input_tokens=_token_count(usage.get("prompt_tokens")),
            output_tokens=_token_count(usage.get("completion_tokens")),
        )


class OllamaOpenAICompatibleProvider(OpenAICompatibleProvider):
    name = "ollama"


class OllamaNativeProvider:
    name = "ollama"

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float,
        think: bool | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.think = think
        self.client = httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self.client.close()

    def check_model_available(self, model: str) -> None:
        try:
            response = self.client.get(_url(self.base_url, "api/tags"))
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"Model availability check failed ({type(exc).__name__})."
            ) from exc
        payload = _response_json(response, "Ollama model availability check")
        models = payload.get("models")
        available = (
            {
                entry.get("name")
                for entry in models
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)
            }
            if isinstance(models, list)
            else set()
        )
        if model not in available and f"{model}:latest" not in available:
            raise LLMProviderError(
                f"Configured Ollama model {model!r} is not available."
            )

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_output_tokens: int,
        json_schema: dict[str, object],
    ) -> LLMCompletion:
        request_data = {
            "model": model,
            "messages": messages,
            "format": json_schema,
            "stream": False,
            "options": {"num_predict": max_output_tokens},
        }
        if self.think is not None:
            request_data["think"] = self.think
        try:
            response = self.client.post(
                _url(self.base_url, "api/chat"),
                json=request_data,
            )
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"Ollama completion failed ({type(exc).__name__})."
            ) from exc
        payload = _response_json(response, "Ollama completion")
        message = payload.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMProviderError("Ollama completion did not contain text content.")
        metrics: dict[str, int | bool | str] = {}
        for key in ("load_duration", "prompt_eval_duration", "eval_duration"):
            value = _token_count(payload.get(key))
            if value is not None:
                metrics[f"{key}_ns"] = value
        if isinstance(message, dict) and isinstance(message.get("thinking"), str):
            metrics["thinking_returned"] = bool(message["thinking"])
        if isinstance(payload.get("done_reason"), str):
            metrics["done_reason"] = payload["done_reason"]
        return LLMCompletion(
            content=content,
            input_tokens=_token_count(payload.get("prompt_eval_count")),
            output_tokens=_token_count(payload.get("eval_count")),
            metrics=metrics,
        )


class MockLLMProvider:
    name = "mock"

    def check_model_available(self, model: str) -> None:
        del model

    def close(self) -> None:
        return None

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_output_tokens: int,
        json_schema: dict[str, object],
    ) -> LLMCompletion:
        del model, max_output_tokens
        request = json.loads(messages[-1]["content"])
        if "campaign_opportunities" in json_schema.get("properties", {}):
            return LLMCompletion(
                content=json.dumps(
                    {
                        "campaign_opportunities": [],
                        "qualification_questions": [
                            "Which processes should be reviewed for each campaign?"
                        ],
                        "missing_information": [
                            "Mock mode does not infer a real commercial hypothesis."
                        ],
                    }
                ),
                input_tokens=0,
                output_tokens=0,
            )
        if "potential_opportunities" in json_schema.get("properties", {}):
            return LLMCompletion(
                content=json.dumps(
                    {
                        "potential_opportunities": [],
                        "suggested_odoo_apps": [],
                        "qualification_questions": [
                            "Which business processes should be reviewed?"
                        ],
                        "commercial_priority": "unknown",
                        "priority_reason": {
                            "criteria": ["limited_evidence"],
                            "fact_ids": [],
                        },
                        "missing_information": ["A real model has not been used."],
                    }
                ),
                input_tokens=0,
                output_tokens=0,
            )
        company = request["company"]
        source_id = "bce:company"
        result = {
            "business_summary": {
                "text": (
                    "Mock mode: no real commercial analysis was performed "
                    f"for {company['name']}."
                ),
                "source_ids": [source_id],
            },
            "business_model": {
                "label": "unknown",
                "rationale": "The mock provider makes no business inference.",
                "source_ids": [],
            },
            "relevant_processes": [],
            "potential_pain_points": [],
            "solutions": [],
            "verified_fact_source_ids": [
                source["source_id"]
                for source in request["sources"]
                if source["verification_status"] == "verified"
            ],
            "hypotheses": [],
            "first_contact_questions": [
                "Which sales, inventory, or production processes need improvement?"
            ],
            "confidence": "low",
            "confidence_reason": {
                "text": (
                    "Mock mode produces no inference; human review and additional "
                    "operational information are required."
                ),
                "source_ids": [source_id],
            },
            "human_recommendation": "request_more_evidence",
            "missing_information": [
                "No real model analysis was performed.",
                "Business processes, current tools, and needs are undocumented.",
            ],
        }
        return LLMCompletion(
            content=json.dumps(result, ensure_ascii=False),
            input_tokens=0,
            output_tokens=0,
        )
