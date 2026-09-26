"""
Comprehensive Test Suite for External Local-Model Endpoint Architecture.

Verifies:
1. Provider configuration (Local endpoint registered without local model files)
2. Local unavailable (Server offline -> Provider marked unavailable -> Sam does NOT crash)
3. Local available (Endpoint reachable -> Provider marked available)
4. Local request (Query -> HTTP request to configured endpoint)
5. Provider independence (OpenRouter, Gemini, Local configured independently)
6. Fallback architecture (Local offline/failure -> OpenRouter -> Gemini)
7. Parallel query capability (Concurrent query across multiple endpoints)
8. Response metadata preservation (Provider, model, latency_ms, success, error, endpoint)
"""

import os
import json
import time
import pytest
from unittest.mock import patch, MagicMock

import requests
from config.settings import (
    get_local_llm_endpoint,
    get_local_llm_model,
    get_llm_providers_config,
    get_llm_provider,
)
from ai.providers.adapters import (
    OpenAICompatibleAdapter,
    ProviderStatus,
    LLMResponse,
)
from ai.providers.local_provider import LocalProvider
from ai.providers.factory import get_provider
from ai.gateway import (
    generate_chat,
    generate_vision,
    health_check,
    get_provider_status,
    query_multiple_sync,
    reset_provider_cooldowns,
    RoutingPolicy,
)
from core.exceptions import LocalInferenceError
from core.llm_router import route_intent


@pytest.fixture(autouse=True)
def clean_state():
    reset_provider_cooldowns()
    yield
    reset_provider_cooldowns()


# ── 1. Provider Configuration Tests ──────────────────────────────────────────

class TestProviderConfiguration:
    def test_local_endpoint_configuration_defaults(self):
        """Verifies default local endpoint configuration."""
        endpoint = get_local_llm_endpoint()
        assert endpoint.startswith("http://127.0.0.1") or endpoint.startswith("http://localhost")
        assert "8000" in endpoint

    def test_local_endpoint_env_override(self):
        """Verifies LOCAL_LLM_ENDPOINT env var overrides configuration."""
        with patch.dict(os.environ, {"LOCAL_LLM_ENDPOINT": "http://192.168.1.50:9000/v1"}):
            endpoint = get_local_llm_endpoint()
            assert endpoint == "http://192.168.1.50:9000/v1"

    def test_local_model_env_override(self):
        """Verifies LOCAL_LLM_MODEL env var overrides configuration."""
        with patch.dict(os.environ, {"LOCAL_LLM_MODEL": "meta-llama/llama-3.1-8b"}):
            model = get_local_llm_model()
            assert model == "meta-llama/llama-3.1-8b"

    def test_llm_providers_registry(self):
        """Verifies all providers are registered with endpoints in registry."""
        registry = get_llm_providers_config()
        assert "openrouter" in registry
        assert "gemini" in registry
        assert "local" in registry
        assert registry["local"]["type"] == "openai_compatible"
        assert "http" in registry["local"]["endpoint"]


# ── 2. Local Unavailable & Failure Isolation Tests ───────────────────────────

class TestLocalUnavailable:
    def test_local_server_offline_marked_unavailable(self):
        """When local server is offline, adapter marks status UNAVAILABLE without crashing."""
        adapter = OpenAICompatibleAdapter(
            provider_name="local",
            endpoint="http://127.0.0.1:9999/v1",  # non-existent port
            default_model="Qwen3-1.7B-int4-ov",
        )
        with patch("requests.get", side_effect=requests.exceptions.ConnectionError("Connection refused")):
            status, reason = adapter.check_availability(timeout=0.1)
            assert status == ProviderStatus.UNAVAILABLE
            assert "offline" in reason.lower() or "refused" in reason.lower()

    def test_local_server_offline_does_not_crash_sam(self):
        """When local server is offline, chat request returns failure LLMResponse, not unhandled exception."""
        adapter = OpenAICompatibleAdapter(
            provider_name="local",
            endpoint="http://127.0.0.1:9999/v1",
            default_model="Qwen3-1.7B-int4-ov",
        )
        with patch("requests.post", side_effect=requests.exceptions.ConnectionError("Connection refused")):
            response = adapter.chat(prompt="Hello")
            assert isinstance(response, LLMResponse)
            assert response.success is False
            assert "Connection refused" in response.error

    def test_local_provider_raises_local_inference_error_for_gateway(self):
        """LocalProvider raises LocalInferenceError on offline server so Gateway can cascade."""
        provider = LocalProvider(endpoint="http://127.0.0.1:9999/v1")
        with patch("requests.post", side_effect=requests.exceptions.ConnectionError("Connection refused")):
            with pytest.raises(LocalInferenceError):
                provider.chat(prompt="Hello")


# ── 3. Local Available Tests ────────────────────────────────────────────────

class TestLocalAvailable:
    def test_local_server_healthy_marked_available(self):
        """When local server returns 200 OK on probe, provider is marked AVAILABLE."""
        adapter = OpenAICompatibleAdapter(
            provider_name="local",
            endpoint="http://127.0.0.1:8000/v1",
            default_model="Qwen3-1.7B-int4-ov",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"object": "list", "data": [{"id": "Qwen3-1.7B-int4-ov"}]}

        with patch("requests.get", return_value=mock_resp):
            status, reason = adapter.check_availability(timeout=1.0)
            assert status == ProviderStatus.AVAILABLE

    def test_gateway_health_check_with_live_local(self):
        """Gateway health_check reports local as True when reachable."""
        with patch("ai.providers.local_provider.LocalProvider.health", return_value=True), \
             patch("ai.providers.openrouter_provider.OpenRouterProvider.health", return_value=True), \
             patch("ai.providers.gemini_provider.GeminiProvider.health", return_value=True):
            hc = health_check()
            assert hc["local"] is True
            assert hc["openrouter"] is True


# ── 4. Local Request & Protocol Tests ───────────────────────────────────────

class TestLocalRequest:
    def test_chat_sends_openai_compatible_payload(self):
        """Verifies exact JSON payload sent to local HTTP endpoint."""
        adapter = OpenAICompatibleAdapter(
            provider_name="local",
            endpoint="http://127.0.0.1:8000/v1",
            default_model="Qwen3-1.7B-int4-ov",
        )

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "id": "chatcmpl-test",
            "model": "Qwen3-1.7B-int4-ov",
            "choices": [{"message": {"role": "assistant", "content": "I am a local model response."}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 10, "total_tokens": 25},
        }

        with patch("requests.post", return_value=mock_resp) as mock_post:
            res = adapter.chat(
                prompt="What is 2+2?",
                system_instruction="You are a calculator.",
                temperature=0.0,
                model="Qwen3-1.7B-int4-ov",
            )

            assert res.success is True
            assert res.response_text == "I am a local model response."
            assert res.provider == "local"
            assert res.model == "Qwen3-1.7B-int4-ov"
            assert res.usage["total_tokens"] == 25
            assert res.endpoint == "http://127.0.0.1:8000/v1"

            # Check HTTP call structure
            mock_post.assert_called_once()
            called_url = mock_post.call_args[0][0]
            assert called_url == "http://127.0.0.1:8000/v1/chat/completions"
            called_json = mock_post.call_args[1]["json"]
            assert called_json["model"] == "Qwen3-1.7B-int4-ov"
            assert called_json["messages"][0]["role"] == "system"
            assert called_json["messages"][1]["content"] == "What is 2+2?"

    def test_local_provider_wrapper_returns_expected_dict(self):
        """LocalProvider.chat returns backward-compatible dict for Sam components."""
        provider = LocalProvider(endpoint="http://127.0.0.1:8000/v1")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": '{"action": "open_app", "target": "chrome"}'}}],
            "model": "Qwen3-1.7B-int4-ov",
            "usage": {"total_tokens": 20},
        }

        with patch("requests.post", return_value=mock_resp):
            out = provider.chat(prompt="Open Chrome", response_format="json")
            assert "text" in out
            assert "chrome" in out["text"]
            assert out["tier"] == "LOCAL_ENDPOINT"
            assert out["model"] == "local:Qwen3-1.7B-int4-ov"


# ── 5. Provider Independence Tests ──────────────────────────────────────────

class TestProviderIndependence:
    def test_openrouter_gemini_local_independent(self):
        """All three providers can be created and queried without cross-contamination."""
        p_local = get_provider("local")
        p_or = get_provider("openrouter")
        p_gem = get_provider("gemini")

        assert isinstance(p_local, LocalProvider)
        assert p_local != p_or
        assert p_local != p_gem


# ── 6. Fallback Architecture Tests ──────────────────────────────────────────

class TestFallbackArchitecture:
    def test_local_offline_cascades_to_cloud_fallback(self):
        """When local endpoint is offline, gateway automatically cascades to cloud."""
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_key", "GEMINI_API_KEY": "test_key"}):
            with patch("ai.providers.local_provider.LocalProvider.chat", side_effect=LocalInferenceError("Local server down")), \
                 patch("ai.providers.openrouter_provider.OpenRouterProvider.chat") as mock_or_chat:
                
                mock_or_chat.return_value = {
                    "text": "Response from OpenRouter fallback",
                    "model": "qwen/qwen3.8-27b:free",
                    "usage": {"total_tokens": 12},
                }

                res = generate_chat(prompt="Calculate 10*10", policy=RoutingPolicy.FAST_LOCAL)
                assert res["provider"] == "openrouter"
                assert "OpenRouter" in res["text"]
                mock_or_chat.assert_called_once()

    def test_openrouter_fails_cascades_to_gemini(self):
        """When OpenRouter fails, gateway cascades to Gemini."""
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_key", "GEMINI_API_KEY": "test_key"}):
            with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception("HTTP 500")), \
                 patch("ai.providers.gemini_provider.GeminiProvider.chat") as mock_gem_chat:
                
                mock_gem_chat.return_value = {
                    "text": "Response from Gemini fallback",
                    "model": "gemini-2.5-flash",
                    "usage": {"total_tokens": 15},
                }

                res = generate_chat(prompt="Hello", policy=RoutingPolicy.CLOUD_AGENT)
                assert res["provider"] == "gemini"
                assert "Gemini" in res["text"]


# ── 7. Parallel Query Capability Tests ──────────────────────────────────────

class TestParallelQueryCapability:
    def test_query_multiple_sync_collects_all_responses(self):
        """Gateway queries multiple providers in parallel and aggregates LLMResponses."""
        def mock_chat_fn(prompt, **kwargs):
            return {"text": f"Echo: {prompt}", "model": "mock-model", "usage": {}}

        with patch("ai.providers.local_provider.LocalProvider.chat", side_effect=mock_chat_fn), \
             patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=mock_chat_fn), \
             patch("ai.providers.gemini_provider.GeminiProvider.chat", side_effect=mock_chat_fn):

            results = query_multiple_sync(
                providers=["local", "openrouter", "gemini"],
                prompt="Compare this query",
            )

            assert len(results) == 3
            providers_returned = {r["provider"] for r in results}
            assert "local" in providers_returned
            assert "openrouter" in providers_returned
            assert "gemini" in providers_returned

            for r in results:
                assert r["success"] is True
                assert "Compare this query" in r["text"]
                assert "latency_ms" in r

    def test_query_multiple_partial_failure_does_not_abort_others(self):
        """When one provider in parallel query fails, the others succeed normally."""
        with patch("ai.providers.local_provider.LocalProvider.chat", side_effect=Exception("Connection refused")), \
             patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", return_value={"text": "OR success", "model": "m"}), \
             patch("ai.providers.gemini_provider.GeminiProvider.chat", return_value={"text": "Gemini success", "model": "m"}):

            results = query_multiple_sync(
                providers=["local", "openrouter", "gemini"],
                prompt="Test fault tolerance",
            )

            assert len(results) == 3
            by_provider = {r["provider"]: r for r in results}
            assert by_provider["local"]["success"] is False
            assert "Connection refused" in by_provider["local"]["error"]
            assert by_provider["openrouter"]["success"] is True
            assert by_provider["gemini"]["success"] is True


# ── 8. Response Metadata Tests ──────────────────────────────────────────────

class TestResponseMetadata:
    def test_llm_response_contains_all_metadata(self):
        """Verifies LLMResponse preserves provider, model, latency, success, endpoint, request_id."""
        resp = LLMResponse(
            provider="local",
            model="Qwen3-1.7B-int4-ov",
            response_text="Hello world",
            latency_ms=45.2,
            success=True,
            endpoint="http://127.0.0.1:8000/v1",
            request_id="req-12345",
            usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        )

        d = resp.to_dict()
        assert d["text"] == "Hello world"
        assert d["provider"] == "local"
        assert d["model"] == "Qwen3-1.7B-int4-ov"
        assert d["latency_ms"] == 45.2
        assert d["success"] is True
        assert d["endpoint"] == "http://127.0.0.1:8000/v1"
        assert d["request_id"] == "req-12345"
        assert d["usage"]["total_tokens"] == 8

    def test_provider_status_inspection(self):
        """get_provider_status returns structured status without leaking secrets."""
        with patch("ai.providers.local_provider.LocalProvider.get_status", return_value=ProviderStatus.AVAILABLE):
            status = get_provider_status("local")
            assert status["provider"] == "local"
            assert status["status"] == "AVAILABLE"
            # Verify no secret key is exposed in status dict
            assert "key" not in str(status).lower()
