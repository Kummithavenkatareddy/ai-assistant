# 01 — Phase P0-A Baseline & Working Tree Inventory

**Phase:** `P0-A` (Model Runtime Acceptance, Baseline Stabilization & Perception Readiness)  
**Date:** 2026-12-16  
**Status:** Verified at Phase P0-A entry & completion

---

## 1. Repository State, Branch, Commit & Reference Versions

| Repository / Asset | Path | Branch / Tag | Commit / Version | License Notes |
|---|---|---|---|---|
| **SAM (`ai-assistant`)** | `c:\Users\kvred\projects\ai-assistant` | `automation/browser` | `fc3ad1916176f6bbadcd81349e77446cf91909e0` (`fc3ad19`) + uncommitted P-ENV & P0-A working tree changes | Internal SAM repository |
| **SAM Model Runtime (`sam-model-runtime`)** | `c:\Users\kvred\projects\sam-model-runtime` | Local standalone sibling directory | OVMS `v2026.5.1.e44fe29f8` (`ovms.exe` + Python `3.14.3` venv) | Sibling runtime directory outside `ai-assistant/` |
| **Reasoning Baseline Model** | `ai-assistant/models/conversation/qwen3-4b-instruct-2507-int4-ov` | `anubhav200/Qwen3-4B-Instruct-2507-openvino-int4` | `local-existing` (`2,184.8 MB`, INT4 IR) | `apache-2.0` |
| **Unified Multimodal Default (Profile B)** | `sam-model-runtime/models/qwen3-vl-4b-instruct-int4-ov` | `OpenVINO/Qwen3-VL-4B-Instruct-int4-ov` | `3ffb805d532a250e5010c5aa5ce6579e60b31d71` (`2,964.0 MB`, INT4_ASYM VLM_CB) | `apache-2.0` |
| **Browser Automation Dependency** | Python site-packages (`playwright`) | Installed wheel | `playwright==1.60.0` (uses system Chrome via CDP / `channel="chrome"`) | `Apache-2.0` |

### Verified Host Hardware & Runtime Software

- **CPU:** Intel Core Ultra 7 258V (8 cores / 8 threads)
- **GPU (iGPU):** Intel Arc 140V GPU (`32.0.101.8801`, 16 GB reported shared system memory — not dedicated VRAM)
- **NPU:** Intel AI Boost (`32.0.100.4841`)
- **System RAM:** `32,384.6 MB` (~31.63 GiB); OpenVINO devices verified: `['CPU', 'GPU', 'NPU']`
- **Python / Runtime:** Python `3.14.3` in SAM's venv and isolated `sam-model-runtime\.venv`; Node.js `v24.14.0`
- **Voice Assets:** Whisper INT8 OpenVINO (`models/stt/openvino-whisper-large-v3-int8`), Kokoro ONNX (`models/kokoro/kokoro-v1.0.onnx` + `voices-v1.0.bin`), Hey Sam ONNX wake word (`models/wakeword/hey_sam.onnx`)

---

## 2. Working Tree Inventory (`ai-assistant`)

Uncommitted P-ENV changes preserved intact plus narrow P0-A stabilization fixes:

### Modified Tracked Files

- `.env.example` — Updated documented external endpoint examples to Profile B (`UNIFIED_MULTIMODAL`, `http://127.0.0.1:8101/v1`, `Qwen3-VL-4B-Instruct`).
- `config/settings.py` — Pinned `load_dotenv(dotenv_path=os.path.join(BASE_DIR, ".env"))` to repo root and gated `.env` loading off during `TESTING=1` for deterministic CI/unit isolation.
- `config/settings.json` — Preserved deterministic repo/test defaults (`mode="CLOUD"`, `model_profile="LEGACY"`, `external_endpoint_mode=false`, `paid_fallback_enabled=false`, `allow_cloud_fallback=true`).
- `providers/llm/adapters.py` — Added pooled `requests.Session`, base64 size cap (`MAX_VISION_IMAGE_BASE64_BYTES = 10 MiB`), and remote/file URL rejection in `OpenAICompatibleAdapter.vision()`.
- `providers/llm/gateway.py` — Added `image_sensitivity` fail-closed checks (`unknown`, `confidential`, `private`, `restricted`) and post-call `cancellation_token` discard in `generate_vision()`.
- `providers/llm/local_conversation_provider.py` — Hardened `_ExternalReasoningRuntimeProxy` with cached thread-safe `LocalProvider`, cooldown check (`is_provider_available`), clamped timeouts, and post-call cancellation discard.
- `providers/llm/local_provider.py`, `providers/llm/openrouter_provider.py`, `agents/main_agent.py`, `interaction/voice/session.py`, `capabilities/browser/visual_fallback.py` — Preserved P-ENV endpoint/catalog integration intact.
- `core/vision_manager.py` — P-ENV `_analyze_with_local_model()` fix verified; P0-A added `_is_cloud_egress_safe()` fail-closed guard on unknown/sensitive window contexts across `describe_screen`, `describe_region`, `find_element`, and `answer_visual_question`.
- `capabilities/browser/decision_engine.py` — Routed `_call_local_qwen()` through canonical `providers.llm.gateway.generate_chat(..., allow_cloud_fallback=False)` enforcing cooldowns, cancellation, and privacy gates.
- `capabilities/browser/context_builder.py` — Narrow prompt clarity improvements for `[CLICKABLE_TRIGGER]`, accurate `eligible_actions` button reasons, and Rule 5 ambiguous destructive clarification.
- `capabilities/browser/validator.py` — Added `_detect_ambiguous_destructive_targets()` grounding `REQUEST_USER` and confirmation-gating blind clicks across competing ambiguous destructive buttons.
- `capabilities/browser/drivers/controller.py` — Fixed `stop()` to invoke `_stop_impl()` even when Playwright was initialized without `_worker`.
- `tests/execution/test_authoritative_dom_first_browser.py`, `tests/services/test_phase10rb_voice_responsiveness.py`, `tests/services/test_voice_session.py`, `tests/providers/test_phase_p_env_integration.py` — Lifecycle fixture updates and new P0-A security/routing/lifecycle tests.

### Untracked Documentation & Test Assets Preserved

- `docs/audits/continuous_perception_study/` (12 architecture investigation reports)
- `docs/audits/phase_p_env/` (8 Phase P-ENV reports + CSV)
- `docs/audits/phase_p0a/` (9 Phase P0-A reports + sustained CSV)
- `tests/providers/test_phase_p_env_integration.py`

### Interactive vs. Test Configuration Separation

- Interactive `.env` (gitignored, all existing secrets/unrelated keys preserved) configures Profile B (`SAM_MODEL_PROFILE=UNIFIED_MULTIMODAL`, `SAM_LOCAL_ENDPOINT_MODE=1`, `http://127.0.0.1:8101/v1`, `Qwen3-VL-4B-Instruct`, `SAM_ALLOW_PAID_FALLBACK=false`).
- Under `TESTING=1`, `config/settings.py` skips loading `.env` so test suites deterministically evaluate against `config/settings.json` + explicit `monkeypatch` overrides regardless of working directory.
