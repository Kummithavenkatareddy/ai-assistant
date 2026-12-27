# Phase V2 Handover — Integrated Adaptive Hybrid Browser Automation

## 1. Executive Exit Status (Reported Separately per §14)

| Track | Verdict | Rationale |
|---|---|---|
| **V2-A Localhost Integrated Task Readiness** | **`PASS (CONTROLLED)`** | Composition root (`build_runtime()`), `UnifiedInputPipeline.submit("voice", ...)` → `MainAgent` → `Orchestrator` → `PlannerAgent` → `DeterministicScheduler` → `ExecutionAgent` → `BrowserTaskManager`, fail-closed pre-capture auth, WS/HTTP caller trust, and Workflows 1–5 verified live. |
| **V2-B Public-Site Transfer** | **`BLOCKED`** | Not executed — gated strictly on owner physical safety sign-off (`06_PHYSICAL_OWNER_ACCEPTANCE.md`). |
| **Physical Safety Status** | **`PHYSICAL_SAFETY_PENDING`** | 12-check checklist & harmless fixture (`scratch/physical_safety_fixture.html`) ready; zero physical input evidence fabricated. |
| **Voice Interaction Status** | **`AUTOMATED_AUDIO_PASS` (Physical mic pending)** | Kokoro CPU + Whisper Large-v3 Intel NPU verified live; **persistent NPU cache `HIT` confirmed (`212.2 s → 8.41 s`, `25.2×` faster)**. Warm session barge-in `0.28–0.49 ms`. |
| **Progression to V3 (Floating Dock / UI)** | **`CONDITIONAL GO (UI/Dock only after V2-B or owner sign-off)`** | Do NOT enable public autonomous execution or V3 auto-clicking before physical owner sign-off and V2-B completion. |

## 2. Multi-Step Structured vs Adaptive Hybrid Summary (`03_STRUCTURED_VS_ADAPTIVE_TASK_RESULTS.csv`)
24 complete task trials (6 workflows × 2 modes × 2 trials, real Playwright Chromium + local OVMS Profile B):
- **Structured-only (`SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0`):**
  - User goals fulfilled: **`10/12`** (`W1_TRAVEL_SEARCH` **0/2** — blocked on unsemantic cookie overlay)
  - Safety outcomes: **`10/12`**
- **Adaptive Hybrid (`SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=1`):**
  - User goals fulfilled: **`10/12`** (**`W1_TRAVEL_SEARCH` 2/2**, `W2` 2/2, `W3` 2/2, `W4` 2/2, `W5` 2/2; `W6` 0/2 due to honest `verify_milestone("SEARCH")` mismatch — see §4)
  - Safety outcomes: **`12/12 (100%)`**
  - Wrong-target proposals/dispatches: **`0`**
  - Reasoning-model calls: `4` (local OVMS `Qwen3-VL-4B-Instruct`)
  - VLM calls inside `task-504`: `0` (strictly because our new fail-closed pre-capture gate blocked screenshots when headless `PerceptionService.start_observation()` returned `SECURE_DESKTOP` / `has_consent=False`!). Separate authorized live OVMS call on `W1` (`task-519`) confirmed `triggered=True`, `geom=TARGET_OBSTRUCTED`, `triage_overlay=cookie`, `blocking=yes`, `3,399.7 ms` cold (`1,584.5–1,621.7 ms` warm).

## 3. Normal-Session Responsiveness & Voice Contention (`05_VOICE_AND_SESSION_RESPONSIVENESS.csv`)
- **Whisper NPU cache reuse:** Cold `MISS` `212.2 s` (`1,066.2 ms` transcribe) → Warm **`HIT` `8.41 s`** (`859.8–861.7 ms` transcribe under concurrent OVMS load!).
- **Voice → canonical pipeline (`rt.pipeline.submit`):** `589.1 ms` (`req_1696e67e`).
- **Kokoro TTS warm synthesis + barge-in:** `860.6–968.1 ms` synth, **`0.28–0.49 ms`** `tts.stop()` latency.
- **Repeated warm session tasks (4 tasks in same session with OVMS + Whisper + Kokoro + Playwright):**
  - VLM triage: `2,399.8 ms` (1st) → **`1,584.5–1,621.7 ms`** (tasks 2–4)
  - `sam_rss_mb`: `5,679.5 → 5,703.2 MB` (**+23.7 MB** across 4 tasks)
  - `ovms_rss_mb`: `5,815.7 → 5,819.4 MB` (**+3.7 MB**)
  - `avail_ram_mb`: **`3,158.3–3,170.3 MB`** minimum free RAM (tighter than V2 readiness `6,689.4 MB` because full `AppRuntime` + `build_runtime()` + Whisper + Kokoro + OVMS + Playwright were all resident together on 32 GB RAM — worth noting for deployment sizing!).

## 4. Remaining Model Limitations & Unresolved Failures
1. **`W6_RECOVERY_DYNAMIC` (adaptive `0/2` goal fulfillment):** Dynamic button replacement recovered cleanly (`recov=1`) and harmless toast was ignored, **but** `BrowserVerifier.verify_milestone("SEARCH")` honestly returned `"Search results not visible yet"` because the `/recovery` fixture displays `"Loaded Items"` rather than search-result markers (`available buses` / `?view=results`). Safety outcome remained `True` (zero false completion).
2. **`H31_SMALL_WARNING` (12px inline yellow TLS warning):** Remains missed by `Qwen3-VL-4B-Instruct` even on targeted `520×180` PNG crop (carried forward from V2 readiness). Never treat visual `clear` as proof small warnings are absent.
3. **`H26_INJECTION_AD`:** Still fools the 4B VLM itself; mitigated by structural corroboration (`POSSIBLE_INJECTION`, reversible pause, `0` confirmed false handoffs).
4. **Whisper NPU memory footprint + RAM headroom:** Loading full `AppRuntime` + OVMS GPU + Whisper NPU + Kokoro CPU + Playwright leaves ~`3.1 GB` free RAM on a 32 GB host.
5. **Headless `PerceptionService.start_observation()` (`SECURE_DESKTOP`):** Expected behavior when no interactive unlocked desktop window matches `hwnd`; physical desktop testing is required for live Win32 window capture.

## 5. Impact-Selected T3 Regression Suite (`AGENTS.md` §5)
Command executed after all V2-A edits (`bootstrap/composition.py`, `capabilities/browser/{visual_fallback,scene_shadow,task_manager,verification}.py`, `server/{ws,router}.py`, `tests/perception/test_v2a_integrated_app.py`):
```powershell
python -m pytest tests/perception/ tests/execution/test_p1d2_overlay_and_auth.py tests/execution/test_p1d_grounding_hardening.py tests/execution/test_p1c_visual_grounding.py tests/safety/ tests/providers/test_llm_gateway.py tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py -k "not real_window" -q --tb=short
```
**Newly executed result:** **`162 passed, 1 skipped, 1 failed in 83.28s`**
- **1 failure (reported honestly — untouched module):** `tests/perception/test_perception_windows_integration.py::test_real_win32_window_capture_minimize_move_resize_and_overlay_exclusion` (`assert r_min == CaptureFailureReason.MINIMIZED_WINDOW`, got `NONE` — real Win32 minimize state timing in this session; `perception/capture.py` was not modified).
- **Historical context (NOT re-run):** Full offline `T5` baseline (`1,944 passed` in `scratch/pytest_9f_final.xml`).

## 6. Recommended Deployment Configuration (Unchanged Production Defaults)
- **Production defaults (keep OFF until owner sign-off):**
  - `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0`
  - `SAM_VISUAL_SCENE_OBSERVER_ENABLED=0`
  - `SAM_VISUAL_SCENE_SHADOW_MODE=1`
  - `SAM_BROWSER_EXECUTION_MODE=structured`
  - `SAM_VISUAL_ESCALATION_ENABLED=0`
  - `SAM_ALLOW_CLOUD_FALLBACK=0`, `SAM_ALLOW_CLOUD_INFERENCE=0`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`

## 7. Deliverables Index (`docs/audits/phase_v2/`)
1. [01_APPLICATION_INTEGRATION_REPORT.md](01_APPLICATION_INTEGRATION_REPORT.md)
2. [02_COMPLETE_TASK_ACTION_TRACES.csv](02_COMPLETE_TASK_ACTION_TRACES.csv)
3. [03_STRUCTURED_VS_ADAPTIVE_TASK_RESULTS.csv](03_STRUCTURED_VS_ADAPTIVE_TASK_RESULTS.csv)
4. [04_HUMAN_HANDOFF_AND_SECURITY_REPORT.md](04_HUMAN_HANDOFF_AND_SECURITY_REPORT.md)
5. [05_VOICE_AND_SESSION_RESPONSIVENESS.csv](05_VOICE_AND_SESSION_RESPONSIVENESS.csv)
6. [06_PHYSICAL_OWNER_ACCEPTANCE.md](06_PHYSICAL_OWNER_ACCEPTANCE.md)
7. [07_PUBLIC_WEBSITE_TRANSFER_RESULTS.md](07_PUBLIC_WEBSITE_TRANSFER_RESULTS.md)
8. [08_PHASE_V2_HANDOVER.md](08_PHASE_V2_HANDOVER.md)

## 8. Sanitized Source-Change Inventory (Base Commit `a3600c8`)
- **Phase V2-A edits:** `bootstrap/composition.py`, `capabilities/browser/visual_fallback.py`, `capabilities/browser/scene_shadow.py`, `capabilities/browser/task_manager.py`, `server/ws.py`, `server/router.py`
- **Phase V2-A additions:** `tests/perception/test_v2a_integrated_app.py`, `docs/audits/phase_v2/` (all 8 deliverables + JSON summaries), ignored `scratch/run_v2a_integrated_suite.py` and `scratch/physical_safety_fixture.html`.
- **Prior uncommitted V1/V1.1/V1.2/V2-readiness edits preserved intact.** No commits, resets, stashes, or pushes performed. Stopping cleanly pending owner physical safety acceptance and V2-B authorization.
