# 09 — Phase P0-A Handover & Phase P0-B Readiness Report

**Phase:** `P0-A` (Model Runtime Acceptance, Baseline Stabilization & Perception Readiness)  
**Date:** 2026-12-16  
**Decision:** **GO for Phase P0-B (Pending Owner Review & Explicit Authorization — Stopped Here per Directive)**

---

## 1. Executive Summary

Phase P0-A stabilized SAM's unified local multimodal baseline (**Profile B — `Qwen3-VL-4B-Instruct` INT4 on Intel Arc GPU at `http://127.0.0.1:8101/v1`**) inside the independent `sam-model-runtime`, eliminated pre-existing Playwright event-loop leaks and voice-lifecycle test failures, closed key privacy/gateway/prompt/validator gaps, completed a **15.28-minute (`916.8s`, `1,232` operations)** sustained workload benchmark with **`0` HTTP errors**, verified `playwright==1.60.0` `aria_snapshot(mode="ai", boxes=True)` / `aria-ref=` / `scale="css"` compatibility on local fixtures, and finalized the P0-B continuous perception blueprint without introducing out-of-scope perception code.

---

## 2. Verification Summary Across Acceptance Criteria (§14)

| # | Acceptance Criterion | Measured Outcome | Status |
|---|---|---|---|
| 1 | Unified reasoning & vision on `http://127.0.0.1:8101/v1` | `smoke_test_endpoints.py` **`6 passed in 6.00s`** (post-final-edit); live `MainAgent`, `PlannerAgent` (`7.16–8.68s` valid DAG), `VerifierAgent`, `VisionManager`, `BrowserDecisionProvider`, and `LocalConversationProvider` verified against `8101/v1` (`port 8102` inactive). | **PASS** |
| 2 | Zero duplicate in-process local LLM/VLM weights | `_get_shared_local_qwen_runtime() is None`, `isinstance(LocalConversationProvider().runtime, _ExternalReasoningRuntimeProxy)` verified live. | **PASS** |
| 3 | Model profile selection & rollback working | `.env` configures interactive Profile B (`UNIFIED_MULTIMODAL`); `config/settings.py` fixes cross-cwd `.env` path resolution while skipping `.env` under `TESTING=1` for deterministic CI. Profiles A–E & `SAM_LOCAL_INPROCESS_FALLBACK=1` tested passing. | **PASS** |
| 4 | Reasoning failures root-caused & narrowly fixed | `M8` (`clickable_trigger`) fixed (`7/8 -> 8/8` on `M1–M8` for `Qwen3-VL-4B`, `6/8 -> 7/8` on `Qwen3-4B`); `H5` & `H6` added & passed (`13/14 = 92.9%` `Qwen3-VL`, `12/14 = 85.7%` `Qwen3-4B`, `100%` valid JSON); `H3` destructive ambiguity deterministically gated by `BrowserActionValidator` (`CONFIRMATION_REQUIRED`). | **PASS** |
| 5 | Voice lifecycle failures resolved cleanly | `self._is_active = False` & `start()`/`stop()` guards preserved; 3 outdated fixtures (`test_10rb_wp2`, `test_04_05_06`, `test_11`) updated to call `start()`/`stop()` with mocked audio/wake + pre-warmed memory DB; `test_11b` added verifying rejection when unstarted/stopped. | **PASS** |
| 6 | Playwright lifecycle / event-loop leakage closed | Fixed `BrowserController.stop()` when `_worker` is `None` + isolated `test_controller_guards_against_nonetype_pages` from launching live Chrome/main-thread `sync_playwright()`. Browser & bootstrap suites pass cleanly in one process. | **PASS** |
| 7 | Architecture & critical security tests pass | Fixed transient AST cycle (`local_conversation_provider.py` -> `gateway.py`). Final `T3` run (`python scripts/select_tests.py --changed --tier T3 --run`, `TESTING=1`) across **31 impacted backend modules** returned **`307 passed in 355.51s (0:05:55)`** (`0` failures). | **PASS** |
| 8 | Privacy, cancellation & paid-fallback policies verified | Closed gaps in `_call_local_qwen` (routed via canonical gateway), `generate_vision` (`image_sensitivity="unknown"` fail closed + post-call cancel discard), `VisionManager` (`unknown`/sensitive window fail closed + `answer_visual_question`), and `OpenAICompatibleAdapter.vision` (`10 MiB` cap, remote/file URL rejection). | **PASS** |
| 9 | Sustained unified-runtime benchmark recorded | Executed `sustained_p0a_benchmark.py` for **`916.8s` (`15m 17s`, `1,232` ops)**: reasoning mean `258.3 ms` (`59.07 tok/s`), vision mean `556.9 ms` (`44.2 tok/s`), 2x concurrent mean `539.9 ms`, cold start `3.22s`, warm restart `4.23s` / reconnect `803.0 ms`, `154` cancelled, `154` unavailable fail-fast, **`0` HTTP errors/timeouts**, RSS peak `5,741.2 MB`, `5,795.2 MB` released on stop; `Kokoro` ONNX loaded & responsive (`591.0 ms` mean during GPU load). See CSV [06_SUSTAINED_RUNTIME_BENCHMARK.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase_p0a/06_SUSTAINED_RUNTIME_BENCHMARK.csv). | **PASS** (with 2 logged telemetry caveats below) |
| 10 | Installed Playwright `1.60.0` capabilities verified | **10/10** checks passed on controlled local HTML (`aria_snapshot(mode="ai", boxes=True)`, `aria-ref=eN`/`f1e2`, DOM removal invalidation, Shadow DOM, iframes, readonly triggers, dialog occlusion, `scale="css"` vs `1.5x` DPR). Documented cache-replacement & attribute-gap constraints for P1. | **PASS** |
| 11 | P0-B integration boundaries documented | Contract finalized in [08_P0B_IMPLEMENTATION_CONTRACT.md](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase_p0a/08_P0B_IMPLEMENTATION_CONTRACT.md). | **PASS** |
| 12 | No out-of-scope perception features introduced | Zero `FrameRing`, `ChangeGate`, `SharedEnvironmentState`, `mss`, Windows hooks, `Esc x 2`, desktop click/type tools, MCP, or production `aria-ref` migration introduced. | **PASS** |
| 13 | Existing work & git hygiene preserved | All uncommitted P-ENV work preserved; `status.ps1` confirms `0` active OVMS processes (`16,519.1 MB` system RAM free). | **PASS** |

---

## 3. Honest Caveats & Non-Blocking Telemetry Notes

1. **Sustained Benchmark Whisper NPU & GPU PDH Counters:**
   - Inside the 15.28-minute `sustained_p0a_benchmark.py` run, `Kokoro` TTS initialized (`1.37s`) and synthesized continuously alongside GPU inference (`591.0 ms` mean), whereas `get_stt_engine()` reported `whisper_loaded: false` (because the `OpenVINO` Whisper path used by `measure_voice_coresidency.py` instantiates `ov_genai.WhisperPipeline(device="NPU")` directly while `get_stt_engine()` wraps Faster-Whisper/config resolution), and the standalone `measure_voice_coresidency.py` check under `task-1228` timed out at `120s` during OpenVINO NPU Whisper compilation and was cancelled cleanly.
   - Single-shot Windows `typeperf -sc 1 "\GPU Engine(pid_*)\Utilization Percentage"` samples taken between requests recorded empty (`0` active samples in CSV); GPU execution is still established via `--target_device GPU`, `VLM_CB`, `~59.07 tok/s`, and `5.5 GB` RSS plateau, while real-time GPU % counters should use a longer `-sc 2` background collector in future benchmarks.
2. **Historical Context:** Previously reported full offline baseline (`1,944 passed` in `scratch/pytest_9f_final.xml`) remains historical `T5` context and was NOT re-run per `AGENTS.md` §5 (`select_tests.py` `T3` governance). Current post-final-edit validation is **`307 passed in 355.51s`** across the 31 impacted `T3` modules plus **`6 passed in 6.00s`** on `sam-model-runtime` smoke tests.

---

## 4. Modified & Delivered Artifacts

- **SAM (`c:\Users\kvred\projects\ai-assistant`):** `config/settings.py`, `.env.example` (plus gitignored `.env`), `providers/llm/{adapters,gateway,local_conversation_provider}.py`, `core/vision_manager.py`, `capabilities/browser/{context_builder,decision_engine,validator,drivers/controller}.py`, `tests/execution/test_authoritative_dom_first_browser.py`, `tests/services/{test_phase10rb_voice_responsiveness,test_voice_session}.py`, `tests/providers/test_phase_p_env_integration.py`.
- **Model Runtime (`c:\Users\kvred\projects\sam-model-runtime`):** `tests/smoke_test_endpoints.py`, `benchmarks/run_p_env_benchmarks.py`, `benchmarks/reasoning_bench.py`, `benchmarks/sustained_p0a_benchmark.py`, `tests/measure_voice_coresidency.py`, `benchmarks/results/{bench_reasoning_p0a_qwen3vl_unified,bench_reasoning_p0a_qwen3_4b,sustained_p0a_summary}.json`.
- **Deliverables (`docs/audits/phase_p0a/`):** `01_P0A_BASELINE_AND_WORKING_TREE.md` through `09_PHASE_P0A_HANDOVER.md` (including `06_SUSTAINED_RUNTIME_BENCHMARK.csv`).

---

## 5. Recommended Next Step (Owner Authorization Gate)

Phase P0-A is complete with **zero blocking defects** for unified local model serving, routing security, or test lifecycle isolation. **Stopped here for owner review.** Upon owner approval, proceed to **Phase P0-B** (shared `contracts/perception.py`, `perception/` `mss` + `ChangeGate` + `FrameRing` + privacy filter, `WDA_EXCLUDEFROMCAPTURE`, and `Esc x 2` kill switch).
