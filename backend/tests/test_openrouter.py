import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Base
from app.openrouter import OpenRouterClient
from app.registry import seed_registry


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


def test_complete_parses_usage_cost_and_served_provider():
    def handler(request):
        body = json.loads(request.content)
        assert body["provider"] == {"order": ["meta"], "allow_fallbacks": False}
        return httpx.Response(
            200,
            json={
                "model": "meta/muse-ember-1.1:free",
                "provider": "Meta",
                "choices": [{"message": {"content": "READY"}}],
                "usage": {
                    "prompt_tokens": 14,
                    "completion_tokens": 16,
                    "total_tokens": 30,
                    "cost": 0,
                    "cost_details": {"upstream_inference_cost": 0},
                },
            },
        )

    with OpenRouterClient(
        "test-key", transport=httpx.MockTransport(handler)
    ) as client:
        result = client.complete(
            "meta/muse-ember-1.1:free",
            [{"role": "user", "content": "Reply READY"}],
            provider_order=["meta"],
        )

    assert result.outcome == "success"
    assert result.output == "READY"
    assert result.served_host == "Meta"
    assert result.input_tokens == 14
    assert result.output_tokens == 16
    assert result.provider_reported_cost == Decimal(0)
    assert result.cost_details == {"upstream_inference_cost": 0}
    assert result.status_code == 200


def test_complete_can_disable_model_reasoning():
    def handler(request):
        body = json.loads(request.content)
        assert body["reasoning"] == {"enabled": False}
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "READY"}}]},
        )

    with OpenRouterClient(
        "test-key", transport=httpx.MockTransport(handler)
    ) as client:
        result = client.complete(
            "nousresearch/hermes-4-405b",
            [{"role": "user", "content": "Reply READY"}],
            reasoning_enabled=False,
        )

    assert result.outcome == "success"


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (429, "unavailable_rate_limit"),
        (400, "hard_failure"),
        (503, "unavailable_call_error"),
    ],
)
def test_complete_maps_http_errors(status_code, expected):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            status_code,
            json={"error": {"message": "provider error"}},
        )
    )
    with OpenRouterClient("test-key", transport=transport) as client:
        result = client.complete("vendor/model", [{"role": "user", "content": "Hi"}])
    assert result.outcome == expected
    assert result.error_detail == "provider error"
    assert result.status_code == status_code


def test_complete_maps_timeout_to_unavailable_call_error():
    def handler(request):
        raise httpx.ReadTimeout("upstream timed out", request=request)

    with OpenRouterClient(
        "test-key", transport=httpx.MockTransport(handler)
    ) as client:
        result = client.complete("vendor/model", [{"role": "user", "content": "Hi"}])
    assert result.outcome == "unavailable_call_error"
    assert "timed out" in result.error_detail


def test_verify_registry_ids_fetches_openrouter_models():
    session = _session()
    seed_registry(session)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "recursive/flint-v1.1:free"},
                    {"id": "meta/muse-ember-1.1:free"},
                    {"id": "google/gemma-4-31b-it"},
                ]
            },
        )
    )
    with OpenRouterClient(transport=transport) as client:
        missing = client.verify_registry_ids(session)
    assert missing == [
        "liquid/lfm-3-1.7b:free",
        "meta-llama/llama-3.1-8b-instruct",
        "meta-llama/llama-3.3-70b-instruct",
        "mistralai/mistral-small-3.2-24b-instruct",
        "nousresearch/hermes-4-405b",
    ]
    session.close()


def test_get_free_model_quota_parses_key_metadata():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "data": {
                    "free_model_daily_requests": {
                        "used": 3,
                        "limit": 50,
                        "remaining": 47,
                    }
                }
            },
        )
    )
    with OpenRouterClient("test-key", transport=transport) as client:
        quota = client.get_free_model_quota()
    assert (quota.used, quota.limit, quota.remaining) == (3, 50, 47)


def test_preferred_provider_uses_model_owner_when_available():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "data": {
                    "endpoints": [
                        {"tag": "google-vertex/global", "status": 0},
                        {"tag": "meta", "status": 0},
                    ]
                }
            },
        )
    )
    with OpenRouterClient(transport=transport) as client:
        assert client.preferred_provider("meta/muse-ember-1.1:free") == "meta"
