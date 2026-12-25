# 05 — Security, Privacy & Model Routing Validation

**Phase:** `P0-A`

---

## 1. Security Hardening Applied & Audited (`§7` Model Routing)

### Gaps Identified & Closed During Audit
1. **`capabilities/browser/decision_engine.py` (`_call_local_qwen`) Bypassed Canonical Gateway:**
   - **Finding:** `_call_local_qwen()` previously called `get_provider(prov_name).chat(...)` directly, bypassing `providers/llm/gateway.py` cooldown tracking, cancellation tokens, telemetry, and secret screening.
   - **Fix:** Routed `_call_local_qwen()` through `gateway.generate_chat(..., provider=prov_name, allow_cloud_fallback=False, privacy_sensitive=privacy_sensitive, cancellation_token=cancellation_token, stream=False)` so local browser reasoning shares canonical gateway policy enforcement.
2. **`providers/llm/local_conversation_provider.py` (`_ExternalReasoningRuntimeProxy`):**
   - **Finding:** Previously instantiated and closed a new `LocalProvider` on every `generate()` call (losing HTTP keep-alive pooling) and did not check post-response `cancellation_token.is_cancelled` or `is_provider_available`.
   - **Fix:** Cached thread-safe `_get_provider()` instance with `.close()`, checked `is_provider_available(self._provider_key)`, clamped timeouts (`>= 1.0s` / `get_local_inference_timeout()`), and enforced pre- and post-call `cancellation_token` discard.
3. **`core/vision_manager.py` Unknown/Sensitive Context & Unchecked QA Path:**
   - **Finding:** Fallback to `self.active_provider` in `describe_screen`, `describe_region`, and `find_element` did not fail closed when `context_key == "unknown"` or active window title indicated sensitive apps (`1password`, `keepass`, `bank`, `incognito`, etc.), and `answer_visual_question()` bypassed `_analyze_with_local_model()` and `is_cloud_inference_allowed()`.
   - **Fix:** Added `_is_cloud_egress_safe()` failing closed on `"unknown"` context, disabled cloud policy, or sensitive markers, and routed `answer_visual_question()` local-first through `_analyze_with_local_model()` + `_is_cloud_egress_safe()`.
4. **`providers/llm/gateway.py` (`generate_vision`):**
   - **Finding:** Did not inspect `image_sensitivity` metadata/kwarg for `"unknown"` / `"confidential"` / `"restricted"`, and lacked post-call cancellation discard on synchronous `.vision()` return.
   - **Fix:** Fails closed (`privacy_sensitive = True; allow_cloud_fallback = False`) on `image_sensitivity in ("unknown", "confidential", "private", "restricted", "secret")`, and checks `cancellation_token.is_cancelled` immediately after `.vision()` returns.
5. **`providers/llm/adapters.py` (`OpenAICompatibleAdapter.vision`):**
   - **Finding:** Accepted unbounded `image_data` strings without checking remote URL schemes or size caps.
   - **Fix:** Rejects `http://`, `https://`, and `file://` URL strings (`"Remote or file image URLs are not permitted"`) and enforces `MAX_VISION_IMAGE_BASE64_BYTES = 10 * 1024 * 1024` (`10 MiB`).

---

## 2. Routing & Policy Invariants Matrix

| Security / Routing Invariant | Enforcement Point | Verification |
|---|---|---|
| Strict Offline (`Profile E`) produces zero cloud calls | `gateway._get_fallback_queue()`, `visual_fallback.discover_eligible_vision_providers()` | `test_paid_fallback_disabled_by_default_and_strict_offline_blocks_cloud` **PASSED** |
| Paid fallback (`openai`) disabled by default | `config/settings.py:is_paid_fallback_enabled()`, `gateway._get_fallback_queue()` | Verified `openai` excluded unless `SAM_ALLOW_PAID_FALLBACK=1` |
| Gemini & OpenRouter free-model billing / capability checks | `openrouter_provider.py:discover_free_vision_models()` checks `pricing == 0`, `"image"` modality, `"structured_outputs"`; `gemini_provider.py` routes via explicit `GEMINI_API_KEY` | `test_openrouter_free_vision_catalog_filter` **PASSED** (`paid/vision-model` & text-only models filtered) |
| Unknown image sensitivity fails closed | `gateway.generate_vision(image_sensitivity="unknown")`, `VisionManager._is_cloud_egress_safe("unknown")` | `test_p0a_unknown_sensitivity_and_late_cancellation_fail_closed` & `test_p0a_vision_manager_unknown_or_sensitive_context_blocks_cloud` **PASSED** |
| Confidential images never escalate to cloud | `gateway.generate_vision(privacy_sensitive=True)` & `_contains_secret_or_credential()` | `test_privacy_and_cancellation_never_escalate_to_cloud_in_vision` **PASSED** |
| Cancellation prevents subsequent calls & discards late results | `gateway.generate_chat()`, `gateway.generate_vision()`, `_ExternalReasoningRuntimeProxy.generate()` | `test_p0a_unknown_sensitivity_and_late_cancellation_fail_closed` & `test_p0a_proxy_cancellation_and_adapter_image_bounds` **PASSED** |

---

## 3. Independent Runtime (`sam-model-runtime`) Security & Residual Risks (`§8`)

### Verified Endpoint & Lifecycle Controls
- **Loopback-Only Binding by Default:** `--host 127.0.0.1` default; non-loopback `--host` rejected (`rc == 2`) unless `--allow-remote` explicitly supplied (`test_loopback_non_remote_guard` **PASSED**).
- **Endpoint/Model Integrity:** SAM's inference endpoints come strictly from `config/settings.py` / `.env`, never webpage content or LLM outputs; OVMS rejects unrecognized model IDs (`test_unauthorized_model_id_rejected` **PASSED**).
- **Bounded Decoding & Memory:** `runtime_manager.py` launches OVMS with `--cache_size 2`, `--max_num_seqs 2`, `--max_image_decode_pixels 16777216`, and `adapters.py` bounds vision base64 payloads at `10 MiB` and rejects remote/file image URLs.
- **Process Ownership & Isolation:** `run/pids.json` checks `{pid, create_time, "ovms" in proc.name()}` before stopping; stopping SAM does not stop `sam-model-runtime`, and `restart-model` cleans up cleanly (`0` orphaned OVMS processes).
- **No Raw Prompt/Image Logging:** OVMS `INFO` logs record queue metrics and timestamps only; SAM error sanitization strips keys/tokens.

### Documented Local-Process Trust Risk
- **Unauthenticated Localhost Port (`127.0.0.1:8101`):** Loopback binding prevents external network exposure on Windows, **not** cross-process access from other local processes running under the same Windows user session. A rogue local desktop script running as the same user could send completions to `http://127.0.0.1:8101/v1`. This risk is accepted for local single-user workstation execution (KV cache/input bounds limit DoS impact; OVMS holds zero OS tools or shell execution capability).
