"""Phase P-ENV Integration, Security, Profile, and VisionManager Fix Tests."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from capabilities.browser.context_builder import BrowserContextBuilder
from capabilities.browser.decision_engine import LLMDecisionProvider, _get_shared_local_qwen_runtime
from capabilities.browser.visual_fallback import VisualFallbackResolver, discover_eligible_vision_providers
from config import settings
from contracts.browser import BrowserObservation, BrowserTaskContext
from core.cancellation.token import CancellationToken
from core.vision_manager import LocalVisionState, VisionManager
from providers.llm.factory import get_provider
from providers.llm.gateway import RoutingPolicy, _get_fallback_queue, generate_chat, generate_vision, reset_provider_cooldowns
from providers.llm.local_conversation_provider import LocalConversationProvider, _ExternalReasoningRuntimeProxy
from providers.llm.local_provider import LocalProvider
from providers.llm.openrouter_provider import discover_free_vision_models


@pytest.fixture(autouse=True)
def _clean_env_and_cooldowns(monkeypatch):
    reset_provider_cooldowns()
    for key in (
        "SAM_MODEL_PROFILE",
        "SAM_LOCAL_ENDPOINT_MODE",
        "SAM_LOCAL_INPROCESS_FALLBACK",
        "SAM_ALLOW_PAID_FALLBACK",
        "SAM_ALLOW_CLOUD_FALLBACK",
        "SAM_REASONING_BASE_URL",
        "SAM_REASONING_MODEL",
        "SAM_VISION_BASE_URL",
        "SAM_VISION_MODEL",
        "SAM_UNIFIED_MODEL",
        "LOCAL_VISION_ENDPOINT",
        "OLLAMA_HOST",
    ):
        monkeypatch.delenv(key, raising=False)
    yield
    reset_provider_cooldowns()


def test_local_provider_separates_reasoning_and_vision_endpoints(monkeypatch):
    monkeypatch.setenv("SAM_MODEL_PROFILE", "SEPARATE_LOCAL")
    monkeypatch.setenv("SAM_REASONING_BASE_URL", "http://127.0.0.1:8101/v1")
    monkeypatch.setenv("SAM_REASONING_MODEL", "Qwen3-4B-Instruct-2507")
    monkeypatch.setenv("SAM_VISION_BASE_URL", "http://127.0.0.1:8102/v1")
    monkeypatch.setenv("SAM_VISION_MODEL", "Qwen3-VL-4B-Instruct")

    p1 = LocalProvider(provider_name="local_1")
    p2 = LocalProvider(provider_name="local_2")

    p1._refresh_adapter()
    p2._refresh_adapter()

    assert p1.endpoint == "http://127.0.0.1:8101/v1"
    assert p1.default_model == "Qwen3-4B-Instruct-2507"
    assert p1.adapter.provider_name == "local_1"

    assert p2.endpoint == "http://127.0.0.1:8102/v1"
    assert p2.default_model == "Qwen3-VL-4B-Instruct"
    assert p2.adapter.provider_name == "local_2"


def test_unified_profile_shares_endpoint_without_code_changes(monkeypatch):
    monkeypatch.setenv("SAM_MODEL_PROFILE", "UNIFIED_MULTIMODAL")
    monkeypatch.setenv("SAM_REASONING_BASE_URL", "http://127.0.0.1:8101/v1")
    monkeypatch.setenv("SAM_UNIFIED_MODEL", "Qwen3-VL-4B-Instruct")

    assert settings.is_external_local_endpoint_enabled() is True
    assert settings.get_local_endpoint_1() == "http://127.0.0.1:8101/v1"
    assert settings.get_local_endpoint_2() == "http://127.0.0.1:8101/v1"
    assert settings.get_local_model_1() == "Qwen3-VL-4B-Instruct"
    assert settings.get_local_model_2() == "Qwen3-VL-4B-Instruct"
    assert settings.get_vision_provider() == "local_1"


def test_external_endpoint_mode_skips_inprocess_weights_and_supports_rollback(monkeypatch):
    monkeypatch.setenv("SAM_MODEL_PROFILE", "SEPARATE_LOCAL")
    monkeypatch.setenv("SAM_ALLOW_REAL_LOCAL_MODEL", "1")
    assert settings.is_external_local_endpoint_enabled() is True
    assert _get_shared_local_qwen_runtime() is None

    lcp = LocalConversationProvider()
    assert isinstance(lcp.runtime, _ExternalReasoningRuntimeProxy)

    # Browser LLMDecisionProvider routes external local_1 via canonical gateway.generate_chat (never bypasses cooldowns/cancellation)
    mock_gw = MagicMock(return_value={"text": json.dumps({
        "decision": "WAIT",
        "operation": "wait",
        "element_id": "",
        "value": "",
        "expected_postcondition": "Wait for suggestions",
        "confidence": 0.9,
        "observation_id": "obs_1",
        "milestone": "INTERACT",
    })})
    with patch("providers.llm.gateway.generate_chat", mock_gw):
        engine_prov = LLMDecisionProvider()
        raw = engine_prov._call_local_qwen("Pick action")
        assert '"WAIT"' in raw
        assert mock_gw.called
        assert mock_gw.call_args.kwargs.get("provider") == "local_1"
        assert mock_gw.call_args.kwargs.get("allow_cloud_fallback") is False

    # Explicit rollback flag restores legacy in-process path eligibility
    monkeypatch.setenv("SAM_LOCAL_INPROCESS_FALLBACK", "1")
    assert settings.is_external_local_endpoint_enabled() is False


def test_vision_manager_analyze_with_local_model_fixed(monkeypatch):
    vm = VisionManager(provider_name="gemini", cache_ttl=10.0)
    capture = SimpleNamespace(resolution=(1280, 720), timestamp="2026-12-16T00:00:00Z")
    img = Image.new("RGB", (64, 64), color=(12, 34, 56))

    # 1. Valid structured local vision result -> LOCAL_VISION_SUCCESS
    good_prov = MagicMock()
    good_prov.vision.return_value = {
        "text": json.dumps({
            "summary": "Browser form with Search box and Submit button",
            "visible_elements": [
                {"type": "button", "label": "Submit", "confidence": 0.92},
                {"type": "input", "label": "Search", "confidence": 0.88},
            ],
            "important_text": ["Search", "Submit"],
        }),
        "provider": "local_2",
    }
    with patch("providers.llm.factory.get_provider", return_value=good_prov):
        state, scene = vm._analyze_with_local_model(img, "Describe UI", capture)
        assert state == LocalVisionState.LOCAL_VISION_SUCCESS
        assert scene is not None
        assert len(scene.elements) == 2

    # 2. Low mean confidence -> LOCAL_VISION_NO_RESULT (does NOT bypass gate)
    low_prov = MagicMock()
    low_prov.vision.return_value = {
        "text": json.dumps({
            "summary": "Unclear screen",
            "visible_elements": [{"type": "button", "label": "Maybe", "confidence": 0.25}],
        }),
    }
    with patch("providers.llm.factory.get_provider", return_value=low_prov):
        state, scene = vm._analyze_with_local_model(img, "Describe UI", capture)
        assert state == LocalVisionState.LOCAL_VISION_NO_RESULT
        assert scene is None

    # 3. Timeout -> LOCAL_VISION_TIMEOUT
    timeout_prov = MagicMock()
    timeout_prov.vision.side_effect = TimeoutError("Timed out after 45s")
    with patch("providers.llm.factory.get_provider", return_value=timeout_prov):
        state, scene = vm._analyze_with_local_model(img, "Describe UI", capture)
        assert state == LocalVisionState.LOCAL_VISION_TIMEOUT
        assert scene is None


def test_paid_fallback_disabled_by_default_and_strict_offline_blocks_cloud(monkeypatch):
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestKeyForUnitTestOnly1234567890")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test-key")

    q_default = _get_fallback_queue(policy=RoutingPolicy.CLOUD_AGENT)
    assert "openai" not in q_default

    monkeypatch.setenv("SAM_ALLOW_PAID_FALLBACK", "1")
    q_paid = _get_fallback_queue(policy=RoutingPolicy.CLOUD_AGENT)
    assert "openai" in q_paid

    # Profile E (STRICT_OFFLINE) must strip all cloud providers and block cloud vision
    monkeypatch.setenv("SAM_MODEL_PROFILE", "E")
    q_off_chat = _get_fallback_queue(policy=RoutingPolicy.CLOUD_AGENT)
    q_off_vis = _get_fallback_queue(policy=RoutingPolicy.LOCAL_VISION_AGENT)
    assert q_off_chat == ["local_1"]
    assert q_off_vis == ["local_2", "local_1"]
    assert "gemini_vision" not in discover_eligible_vision_providers(privacy_sensitive=False)
    assert "local_vision" in discover_eligible_vision_providers(privacy_sensitive=False)


def test_privacy_and_cancellation_never_escalate_to_cloud_in_vision(monkeypatch):
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestKeyForUnitTestOnly1234567890")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    img = Image.new("RGB", (32, 32), color=(0, 0, 0))

    with patch("providers.llm.gateway.get_provider") as gp:
        res_priv = generate_vision("Inspect secret token password=mysecretpass", img, privacy_sensitive=True)
        assert res_priv["status"] == "blocked"
        assert res_priv["reason"] == "privacy_policy_cloud_blocked"
        gp.assert_not_called()

        tok = CancellationToken(name="cancel-vis")
        tok.cancel("user abort")
        res_cancel = generate_vision("Describe screen", img, cancellation_token=tok)
        assert res_cancel["status"] == "cancelled"
        gp.assert_not_called()


def test_openrouter_free_vision_catalog_filter(monkeypatch):
    fake_catalog = {
        "data": [
            {
                "id": "paid/vision-model",
                "pricing": {"prompt": "0.001", "completion": "0.002"},
                "architecture": {"input_modalities": ["text", "image"]},
                "supported_parameters": ["response_format"],
            },
            {
                "id": "free/text-only:free",
                "pricing": {"prompt": "0", "completion": "0"},
                "architecture": {"input_modalities": ["text"]},
                "supported_parameters": ["response_format"],
            },
            {
                "id": "google/gemma-4-31b-it:free",
                "pricing": {"prompt": "0", "completion": "0"},
                "architecture": {"input_modalities": ["text", "image"]},
                "supported_parameters": ["response_format"],
            },
            {
                "id": "nvidia/nemotron-3.5-super-vl:free",
                "pricing": {"prompt": "0", "completion": "0"},
                "architecture": {"input_modalities": ["text", "image"]},
                "supported_parameters": ["response_format", "structured_outputs"],
            },
        ]
    }
    mock_sess = MagicMock()
    mock_sess.get.return_value = MagicMock(status_code=200, json=lambda: fake_catalog)
    with patch("providers.llm.openrouter_provider.get_openrouter_http_session", return_value=mock_sess):
        models = discover_free_vision_models(require_structured_outputs=True)
        assert "paid/vision-model" not in models
        assert "free/text-only:free" not in models
        assert "google/gemma-4-31b-it:free" in models
        assert "nvidia/nemotron-3.5-super-vl:free" in models


def test_p0a_unknown_sensitivity_and_late_cancellation_fail_closed(monkeypatch):
    """Unknown image sensitivity fails closed on cloud vision; cancelled in-flight responses are discarded."""
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestKeyForUnitTestOnly1234567890")
    img = Image.new("RGB", (32, 32), color=(10, 20, 30))

    with patch("providers.llm.gateway.get_provider") as gp:
        res_unknown = generate_vision("Inspect widget", img, image_sensitivity="unknown")
        assert res_unknown["status"] == "blocked"
        assert res_unknown["reason"] == "privacy_policy_cloud_blocked"
        gp.assert_not_called()

        tok = CancellationToken(name="late-cancel-vis")
        late_prov = MagicMock()
        def _slow_vis(**kwargs):
            tok.cancel("mid-flight cancel")
            return {"text": "late cloud secret output", "model": "mock"}
        late_prov.vision.side_effect = _slow_vis
        gp.return_value = late_prov
        res_late = generate_vision("Describe screen", img, image_sensitivity="public", cancellation_token=tok)
        assert res_late["status"] == "cancelled"
        assert res_late["text"] == ""


def test_p0a_proxy_cancellation_and_adapter_image_bounds(monkeypatch):
    """_ExternalReasoningRuntimeProxy discards cancelled output; OpenAICompatibleAdapter bounds & sanitizes images."""
    from providers.llm.adapters import OpenAICompatibleAdapter
    from providers.llm.local_conversation_provider import _ExternalReasoningRuntimeProxy

    tok = CancellationToken(name="proxy-mid-cancel")
    mock_prov = MagicMock()
    def _chat_side(**kwargs):
        tok.cancel("barge-in")
        return {"text": "stale answer"}
    mock_prov.chat.side_effect = _chat_side

    proxy = _ExternalReasoningRuntimeProxy("local_1")
    with patch.object(proxy, "_get_provider", return_value=mock_prov):
        assert proxy.generate("Hi", cancellation_token=tok) == ""

    ad = OpenAICompatibleAdapter("local_1", "http://127.0.0.1:8101/v1", "Qwen3-VL-4B-Instruct")
    bad_url = ad.vision("Describe", "https://evil.example/payload.png")
    assert bad_url.success is False
    assert "not permitted" in bad_url.error

    oversized = "A" * (OpenAICompatibleAdapter.MAX_VISION_IMAGE_BASE64_BYTES + 128)
    bad_size = ad.vision("Describe", oversized)
    assert bad_size.success is False
    assert "exceeds bound" in bad_size.error


def test_p0a_vision_manager_unknown_or_sensitive_context_blocks_cloud(monkeypatch):
    """VisionManager fails closed for cloud fallback when active window context is unknown or sensitive."""
    vm = VisionManager(provider_name="gemini", cache_ttl=10.0)
    monkeypatch.setenv("SAM_ALLOW_CLOUD_FALLBACK", "true")
    monkeypatch.setenv("SAM_MODEL_PROFILE", "LOCAL_REASONING_CLOUD_VISION")
    img = Image.new("RGB", (32, 32), color=(0, 0, 0))
    cap = SimpleNamespace(image=img, resolution=(32, 32), timestamp="2026-12-16T00:00:00Z")

    cloud_spy = MagicMock()
    vm._providers["gemini"] = cloud_spy
    with patch("core.vision_manager.capture_entire_screen", return_value=cap), \
         patch.object(vm, "_analyze_with_local_model", return_value=(LocalVisionState.LOCAL_VISION_ERROR, None)), \
         patch.object(vm, "_get_context_key", return_value="unknown"):
        sc = vm.describe_screen("What is here?", allow_cloud_fallback=True)
        assert sc.summary == "No visual elements detected."
        cloud_spy.analyze.assert_not_called()

    with patch("core.vision_manager.capture_entire_screen", return_value=cap), \
         patch.object(vm, "_analyze_with_local_model", return_value=(LocalVisionState.LOCAL_VISION_ERROR, None)), \
         patch.object(vm, "_get_context_key", return_value="1Password Vault Login"):
        ans = vm.answer_visual_question("Read window", allow_cloud_fallback=True)
        assert ans == ""
        cloud_spy.analyze.assert_not_called()
