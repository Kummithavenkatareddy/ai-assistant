# 02 — Unified Model Runtime Validation (`Profile B`, Port `8101`)

**Phase:** `P0-A`  
**Model:** `OpenVINO/Qwen3-VL-4B-Instruct-int4-ov` (`Qwen3-VL-4B-Instruct`, GPU, `cache_size=2` GB, `max_num_seqs=2`)  
**Endpoint:** `http://127.0.0.1:8101/v1`

---

## 1. Script & Configuration Alignment for Profile B

In Phase P-ENV, `Qwen3-VL-4B-Instruct` benchmarks had been recorded on port `8102`. To formalize **Profile B (`UNIFIED_MULTIMODAL`)** on `http://127.0.0.1:8101/v1`:

1. **Profile Auto-Detection in Smoke & Benchmark Tooling (`sam-model-runtime`):**
   - [sam-model-runtime/tests/smoke_test_endpoints.py](file:///c:/Users/kvred/projects/sam-model-runtime/tests/smoke_test_endpoints.py): Added `_resolve_bases()` reading `run/pids.json`; when `role=unified` is active on `8101`, both `REASONING_BASE` and `VISION_BASE` automatically resolve to `http://127.0.0.1:8101`. Added `test_unauthorized_model_id_rejected` and `test_unified_profile_b_does_not_activate_8102`.
   - [sam-model-runtime/benchmarks/run_p_env_benchmarks.py](file:///c:/Users/kvred/projects/sam-model-runtime/benchmarks/run_p_env_benchmarks.py): Added `--profile {A,B}` and `_detect_profile_defaults()` loading `configs/profiles.json` + `run/pids.json`, defaulting Profile B reasoning and vision to `http://127.0.0.1:8101/v1` (`Qwen3-VL-4B-Instruct`).
2. **Working-Directory-Independent `.env` Resolution (`ai-assistant`):**
   - Fixed a verified bug in [config/settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py#L4-L14) where `load_dotenv()` previously missed `ai-assistant/.env` whenever SAM or diagnostic scripts were launched from another working directory (causing `get_model_profile()` to fall back silently to `LEGACY`). It now loads `os.path.join(BASE_DIR, ".env")` explicitly when `TESTING != "1"`.

---

## 2. Live 14-Point Profile B Verification Checklist

All checks executed live against `sam-model-runtime` (`role=unified`, `device=GPU`, `cache_size=2`, `http://127.0.0.1:8101/v1`) with `SAM_ALLOW_CLOUD_FALLBACK=false` and `SAM_ALLOW_PAID_FALLBACK=false`:

| # | Requirement | Verified Evidence | Status |
|---|---|---|---|
| 1 | Server liveness & model readiness | `/v2/health/live == 200`, `/v2/health/ready == 200`, `start-model.ps1 -Role unified` ready in `2.68–5.72s` | **PASS** |
| 2 | Loaded model ID | `/v1/models` returned `["Qwen3-VL-4B-Instruct"]` | **PASS** |
| 3 | Actual GPU acceleration | Launched with `--target_device GPU --pipeline_type VLM_CB`; sustained ~`32–58 tok/s`, GPU PDH engine utilization confirmed active, RAM RSS `~3.37–5.75 GB` | **PASS** |
| 4 | Text generation | `smoke_test_endpoints.py::test_reasoning_text_json_and_streaming` + `LocalConversationProvider.chat(...)` returned `READY` (`LCP runtime ready: True, device: EXTERNAL_HTTP`) | **PASS** |
| 5 | Structured reasoning responses | `json_valid_rate = 1.0 (14/14)` on `M1–M8 + H1–H6` at `2,615.8 ms` avg | **PASS** |
| 6 | Text-plus-image inference | `smoke_test_endpoints.py::test_vision_base64_image_request` + base64 PNG vision calls (`521–2256 ms` typical) | **PASS** |
| 7 | `VisionManager` integration | `VisionManager()._analyze_with_local_model(...)` routed to `local_1` at `http://127.0.0.1:8101/v1` (`Qwen3-VL-4B-Instruct`); low-conf (`0.50 < 0.65`) properly gated as `LOCAL_VISION_NO_RESULT` (confidence gate confirmed active; P-ENV unreachable code remains fixed) | **PASS** |
| 8 | `BrowserDecisionEngine` integration | `LLMDecisionProvider(use_local_first=True).decide(...)` routed through `gateway.generate_chat(provider="LOCAL_1")` -> `127.0.0.1:8101/v1` (`BrowserActionType.FILL obs_1_e1` in `3,476.5 ms`) | **PASS** |
| 9 | `PlannerAgent` & `VerifierAgent` compatibility | Both bind `SamGatewayModel`; live `PlannerAgent.plan(PlannerContext(...))` produced valid DAG `[('step_1', 'desktop.open_app')]` in `7.16–8.68s` via `LOCAL_1` (`8101/v1`); `VerifierAgent` initialized `SamGatewayModel` (`sam_gateway_verifier`) cleanly and enforced `LEVEL_2` evidence invariant | **PASS** |
| 10 | `MainAgent` conversational routing | Live `MainAgent.classify(MainAgentContext("Hey Sam, open spotify"))` matched deterministic `L1_DETERMINISTIC` -> `IntentType.ACTIONABLE_TASK` (`conf=0.98`) without unnecessary LLM call | **PASS** |
| 11 | Voice-session model warmup behaviour | Under `is_external_local_endpoint_enabled() == True`, `ConversationSession.warmup_local_conversation_runtime()` uses `_ExternalReasoningRuntimeProxy("local_1")` cleanly with zero local OpenVINO weight loading | **PASS** |
| 12 | No duplicate in-process weights | `_get_shared_local_qwen_runtime() is None` and `isinstance(LocalConversationProvider().runtime, _ExternalReasoningRuntimeProxy)` verified live | **PASS** |
| 13 | No accidental port `8102` activation | `smoke_test_endpoints.py::test_unified_profile_b_does_not_activate_8102` verified `127.0.0.1:8102` has zero listeners; `settings.get_vision_provider() == "local_1"` and `settings.get_local_endpoint_2() == "http://127.0.0.1:8101/v1"` | **PASS** |
| 14 | No unauthorized cloud inference | Executed all checks with `SAM_ALLOW_CLOUD_FALLBACK=false` and `SAM_ALLOW_PAID_FALLBACK=false`; zero cloud requests triggered | **PASS** |

---

## 3. Profile Switching & Rollback Verification

- `smoke_test_endpoints.py` passed **`6 passed in 5.01s`** on Profile B unified endpoint (`8101`).
- Profiles **A–E** (`configs/profiles.json`) and `SAM_LOCAL_INPROCESS_FALLBACK=1` rollback remain preserved behind configuration in `config/settings.py` and verified offline in [tests/providers/test_phase_p_env_integration.py](file:///c:/Users/kvred/projects/ai-assistant/tests/providers/test_phase_p_env_integration.py).
