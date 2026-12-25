# 05 — SAM Model Provider Integration (Phase P-ENV)

## 1. Integration Architecture

SAM integrates external OpenVINO Model Server endpoints cleanly through its **existing** provider/gateway/config abstractions without creating any duplicate gateway or agent framework:

```text
  Agents / BrowserDecisionEngine / VisionManager / ConversationSession
                                │
             is_external_local_endpoint_enabled() ?
               ├── True ──► LocalProvider("local_1" / "local_2")
               │               └─► OpenAICompatibleAdapter
               │                      ├─ Reasoning: http://127.0.0.1:8101/v1
               │                      └─ Vision:    http://127.0.0.1:8102/v1 (or 8101 unified)
               │               (Zero in-process LLM/VLM weights loaded in SAM)
               └── False / SAM_LOCAL_INPROCESS_FALLBACK=1 ──► LocalConversationRuntime (OpenVINO rollback)
```

---

## 2. Exact SAM Files Modified & Responsibilities

1. [`config/settings.py`](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py#L525-L715)
   - Added role & profile configuration helpers: `get_model_profile()`, `is_external_local_endpoint_enabled()`, `is_paid_fallback_enabled()`, `is_cloud_inference_allowed()`, `get_local_inference_timeout()`.
   - Added separate reasoning & vision getters: `get_reasoning_provider()`, `get_reasoning_base_url()`, `get_reasoning_model()`, `get_reasoning_fallback_order()`, `get_vision_provider()`, `get_vision_base_url()`, `get_vision_model()`, `get_vision_fallback_order()`.
   - Updated `get_local_endpoint_1/2()` and `get_local_model_1/2()` so unified profile (`UNIFIED_MULTIMODAL` / `B`) automatically maps `local_2` onto `local_1` unless overridden.
2. [`config/settings.json`](file:///c:/Users/kvred/projects/ai-assistant/config/settings.json) & [`.env.example`](file:///c:/Users/kvred/projects/ai-assistant/.env.example)
   - Updated `local_1` (`127.0.0.1:8101/v1`, `Qwen3-4B-Instruct-2507`), `local_2` (`127.0.0.1:8102/v1`, `Qwen3-VL-4B-Instruct`), and documented `SAM_MODEL_PROFILE`, `SAM_LOCAL_ENDPOINT_MODE`, `SAM_LOCAL_INPROCESS_FALLBACK`, `SAM_ALLOW_PAID_FALLBACK=false`, `SAM_ALLOW_CLOUD_FALLBACK=true`.
   - Kept default `llm.mode="CLOUD"` and `external_endpoint_mode=false` so existing default behavior and rollback remain untouched unless opted in.
3. [`providers/llm/local_provider.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/local_provider.py)
   - Fixed `_refresh_adapter()` bug where all `LocalProvider` instances (`local_2` included) were previously overwritten with `local_1`'s endpoint/model and `provider_name="local"`. Now `local_1` binds cleanly to reasoning config (`8101/v1`) and `local_2` binds cleanly to vision config (`8102/v1`).
   - Fixed `LocalProvider.vision()` to use `self.default_model` (`Qwen3-VL-4B-Instruct`) instead of hardcoded `"Qwen2.5-VL-7B-int4"`.
4. [`providers/llm/adapters.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/adapters.py)
   - Added `response_format` (`json` / `dict` schema), optional `temperature`, `system_instruction`, `usage`, and response `model` passthrough in `OpenAICompatibleAdapter.vision()` and `dict` `response_format` passthrough in `.chat()`.
5. [`providers/llm/openrouter_provider.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/openrouter_provider.py)
   - Added `discover_free_vision_models()` to query OpenRouter `/api/v1/models`, verify `pricing.prompt == "0"` and `pricing.completion == "0"`, verify `"image" in input_modalities`, and check structured-output parameters with TTL cache (`900s`) and offline fallback to verified free vision IDs (`google/gemma-4-31b-it:free`, `google/gemma-4-26b-a4b-it:free`, `nvidia/nemotron-3.5-super-vl:free`, `openrouter/free`).
6. [`providers/llm/gateway.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/gateway.py)
   - Updated `_get_fallback_queue()` to respect active model profiles (`A`–`E`), block cloud under `STRICT_OFFLINE`, gate `openai` behind `is_paid_fallback_enabled()`, and added HTTP 400 (`BAD_REQUEST` / `CONTEXT_LENGTH_EXCEEDED`) classification.
   - Added privacy, secret-credential, `allow_cloud_fallback`, and `cancellation_token` guards directly inside `generate_vision()` matching `generate_chat()`.
7. [`providers/llm/local_conversation_provider.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/local_conversation_provider.py), [`interaction/voice/session.py`](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/session.py), [`agents/main_agent.py`](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py), [`capabilities/browser/decision_engine.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/decision_engine.py)
   - Added `_ExternalReasoningRuntimeProxy` (importing `LocalProvider` directly to remain dependency-acyclic per `test_architecture_rules.py`).
   - Prevented duplicate in-process `LocalConversationRuntime` initialization across `MainAgent`, `ConversationSession` wake warmup, `LocalConversationProvider`, and `LLMDecisionProvider` whenever `is_external_local_endpoint_enabled()` is True.
8. [`capabilities/browser/visual_fallback.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/visual_fallback.py)
   - Extended `discover_eligible_vision_providers()` with `"local_vision"`, paid-gated `"openai_vision"`, and `STRICT_OFFLINE` cloud exclusion, while preserving privacy-blocking behavior.
9. [`core/vision_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/core/vision_manager.py#L125-L195)
   - Fixed the unreachable dead code inside `VisionManager._analyze_with_local_model()` (caused by premature `return LocalVisionState.LOCAL_VISION_ERROR, None` inside the first `except` block). Restored scene parsing, confidence threshold gate (`0.65`), `LOCAL_VISION_TIMEOUT` handling, and `local_2`/`local_1` provider resolution.

---

## 3. Rollback Mechanism

To revert cleanly to legacy in-process OpenVINO weights without code changes:
- Set `SAM_LOCAL_INPROCESS_FALLBACK=1` (or `SAM_LOCAL_ENDPOINT_MODE=0` and `SAM_MODEL_PROFILE=LEGACY`).
- All existing OpenVINO `LocalConversationRuntime` paths under `interaction/voice/local_conversation_runtime.py` and `_get_shared_local_qwen_runtime()` remain intact.
