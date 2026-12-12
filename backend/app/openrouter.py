from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from time import perf_counter
from typing import Any, Literal, Mapping, Sequence
from urllib.parse import quote

import httpx
from sqlalchemy.orm import Session

from .registry import verify_ids

GatewayOutcome = Literal[
    "success",
    "hard_failure",
    "unavailable_rate_limit",
    "unavailable_call_error",
]

API_BASE = "https://openrouter.ai/api/v1"


@dataclass(frozen=True)
class GatewayResult:
    outcome: GatewayOutcome
    requested_model: str
    output: str | None = None
    served_model: str | None = None
    served_host: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_reported_cost: Decimal | None = None
    cost_details: Mapping[str, Any] | None = None
    latency_ms: int = 0
    status_code: int | None = None
    error_detail: str | None = None


@dataclass(frozen=True)
class FreeModelQuota:
    used: int
    limit: int
    remaining: int


class OpenRouterClient:
    def __init__(
        self,
        api_key: str | None = None,
        timeout_seconds: float = 30,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.api_key = api_key or ""
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        self._client = httpx.Client(
            base_url=API_BASE,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    def __enter__(self) -> OpenRouterClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def list_models(self) -> list[dict[str, Any]]:
        response = self._client.get("/models")
        response.raise_for_status()
        payload = response.json()
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list) or not all(isinstance(row, dict) for row in models):
            raise ValueError("OpenRouter /models returned an invalid data list")
        return models

    def list_model_ids(self) -> set[str]:
        return {
            model["id"]
            for model in self.list_models()
            if isinstance(model.get("id"), str)
        }

    def verify_registry_ids(self, session: Session) -> list[str]:
        return verify_ids(session, self.list_model_ids())

    def get_free_model_quota(self) -> FreeModelQuota:
        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY is required to read account limits")
        response = self._client.get("/key")
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        quota = data.get("free_model_daily_requests") if isinstance(data, dict) else None
        if not isinstance(quota, dict):
            raise ValueError("OpenRouter /key did not return free-model quota data")
        values = (quota.get("used"), quota.get("limit"), quota.get("remaining"))
        if not all(isinstance(value, int) and not isinstance(value, bool) for value in values):
            raise ValueError("OpenRouter /key returned invalid free-model quota values")
        return FreeModelQuota(used=values[0], limit=values[1], remaining=values[2])

    def list_model_endpoints(self, model_id: str) -> list[dict[str, Any]]:
        owner, separator, slug = model_id.partition("/")
        if not separator or not owner or not slug:
            raise ValueError(f"Invalid OpenRouter model id: {model_id!r}")
        path = f"/models/{quote(owner, safe='')}/{quote(slug, safe=':')}/endpoints"
        response = self._client.get(path)
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        endpoints = data.get("endpoints") if isinstance(data, dict) else None
        if not isinstance(endpoints, list) or not all(isinstance(row, dict) for row in endpoints):
            raise ValueError(f"OpenRouter returned invalid endpoint data for {model_id}")
        return endpoints

    def preferred_provider(self, model_id: str) -> str | None:
        endpoints = self.list_model_endpoints(model_id)
        active = [
            endpoint
            for endpoint in endpoints
            if isinstance(endpoint.get("tag"), str)
            and endpoint["tag"]
            and endpoint.get("status") in (None, 0)
        ]
        owner = model_id.partition("/")[0]
        for endpoint in active:
            tag = endpoint["tag"]
            if tag == owner or tag.startswith(owner + "/"):
                return tag
        if active:
            return active[0]["tag"]
        return None

    def complete(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, str]],
        *,
        max_tokens: int = 512,
        temperature: float = 0,
        provider_order: Sequence[str] | None = None,
        reasoning_enabled: bool | None = None,
    ) -> GatewayResult:
        if not self.api_key:
            return GatewayResult(
                outcome="hard_failure",
                requested_model=model_id,
                error_detail="OPENROUTER_API_KEY is not set",
            )
        if max_tokens <= 0:
            raise ValueError("max_tokens must be positive")

        payload: dict[str, Any] = {
            "model": model_id,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if reasoning_enabled is not None:
            payload["reasoning"] = {"enabled": reasoning_enabled}
        if provider_order is not None:
            providers = [provider.strip() for provider in provider_order if provider.strip()]
            if not providers:
                raise ValueError("provider_order must contain at least one provider")
            payload["provider"] = {
                "order": providers,
                "allow_fallbacks": False,
            }

        started = perf_counter()
        try:
            response = self._client.post("/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            return GatewayResult(
                outcome="unavailable_call_error",
                requested_model=model_id,
                latency_ms=round((perf_counter() - started) * 1000),
                error_detail=f"OpenRouter request timed out: {exc}",
            )
        except httpx.RequestError as exc:
            return GatewayResult(
                outcome="unavailable_call_error",
                requested_model=model_id,
                latency_ms=round((perf_counter() - started) * 1000),
                error_detail=f"OpenRouter request failed: {exc}",
            )
        latency_ms = round((perf_counter() - started) * 1000)

        if response.status_code == 429:
            outcome: GatewayOutcome = "unavailable_rate_limit"
        elif response.status_code >= 500:
            outcome = "unavailable_call_error"
        elif not response.is_success:
            outcome = "hard_failure"
        else:
            outcome = "success"
        if outcome != "success":
            return GatewayResult(
                outcome=outcome,
                requested_model=model_id,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error_detail=self._response_error(response),
            )

        try:
            data = response.json()
        except ValueError as exc:
            return GatewayResult(
                outcome="unavailable_call_error",
                requested_model=model_id,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error_detail=f"OpenRouter returned invalid JSON: {exc}",
            )
        if not isinstance(data, dict):
            return GatewayResult(
                outcome="unavailable_call_error",
                requested_model=model_id,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error_detail="OpenRouter returned a non-object completion response",
            )
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        message = choice.get("message") if isinstance(choice, dict) else None
        output = self._completion_text(message)
        if output is None and isinstance(choice, dict):
            text = choice.get("text")
            if isinstance(text, str):
                output = text
        usage = self._usage(data)
        if output is None or not output.strip():
            return GatewayResult(
                outcome="hard_failure",
                requested_model=model_id,
                output=output,
                served_model=self._string_or_none(data.get("model")),
                served_host=self._string_or_none(data.get("provider")),
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                provider_reported_cost=usage["provider_reported_cost"],
                cost_details=usage["cost_details"],
                latency_ms=latency_ms,
                status_code=response.status_code,
                error_detail=self._empty_output_error(
                    status_code=response.status_code,
                    finish_reason=choice.get("finish_reason") if isinstance(choice, dict) else None,
                    reasoning_tokens=usage["reasoning_tokens"],
                    max_tokens=max_tokens,
                ),
            )

        return GatewayResult(
            outcome="success",
            requested_model=model_id,
            output=output,
            served_model=self._string_or_none(data.get("model")),
            served_host=self._string_or_none(data.get("provider")),
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
            provider_reported_cost=usage["provider_reported_cost"],
            cost_details=usage["cost_details"],
            latency_ms=latency_ms,
            status_code=response.status_code,
        )

    @staticmethod
    def _completion_text(message: Any) -> str | None:
        if not isinstance(message, dict):
            return None
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, str):
                    parts.append(part)
                elif isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
            if parts:
                return "".join(parts)
        return None

    @staticmethod
    def _usage(data: Mapping[str, Any]) -> dict[str, Any]:
        usage = data.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        details = usage.get("completion_tokens_details")
        if not isinstance(details, dict):
            details = {}
        reasoning_tokens = details.get("reasoning_tokens", usage.get("reasoning_tokens"))
        cost_details = usage.get("cost_details")
        return {
            "input_tokens": OpenRouterClient._integer_or_none(usage.get("prompt_tokens")),
            "output_tokens": OpenRouterClient._integer_or_none(usage.get("completion_tokens")),
            "provider_reported_cost": OpenRouterClient._decimal_or_none(usage.get("cost")),
            "cost_details": cost_details if isinstance(cost_details, dict) else None,
            "reasoning_tokens": OpenRouterClient._integer_or_none(reasoning_tokens),
        }

    @staticmethod
    def _empty_output_error(
        *,
        status_code: int,
        finish_reason: Any,
        reasoning_tokens: int | None,
        max_tokens: int,
    ) -> str:
        detail = f"Model returned empty output (HTTP {status_code})"
        notes: list[str] = []
        if isinstance(finish_reason, str) and finish_reason:
            notes.append(f"finish_reason={finish_reason}")
        if reasoning_tokens:
            notes.append(f"reasoning_tokens={reasoning_tokens}")
        if finish_reason == "length" or (
            reasoning_tokens is not None and reasoning_tokens >= max_tokens
        ):
            notes.append("completion budget was exhausted before any answer text")
        if notes:
            detail = f"{detail}; " + "; ".join(notes)
        return detail

    @staticmethod
    def _response_error(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return response.text[:500] or response.reason_phrase
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"][:500]
        return response.reason_phrase or f"OpenRouter returned HTTP {response.status_code}"

    @staticmethod
    def _string_or_none(value: Any) -> str | None:
        return value if isinstance(value, str) else None

    @staticmethod
    def _integer_or_none(value: Any) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @staticmethod
    def _decimal_or_none(value: Any) -> Decimal | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
