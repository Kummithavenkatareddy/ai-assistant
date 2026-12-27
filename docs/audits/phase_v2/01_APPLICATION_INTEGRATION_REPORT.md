# Phase V2-A — Application Composition Root & Lifecycle Integration Report

## 1. Composition Root Wiring (`bootstrap/composition.py`)
`build_runtime()` now constructs and binds the adaptive browser observation stack directly through SAM's canonical composition root (zero new agents, zero competing orchestrators, zero startup model/network calls):

- **`AppRuntime.adaptive_scene_adapter`:** lazy `BrowserSceneShadowAdapter(analyzer=make_local_gateway_scene_analyzer())` bound to local-only `providers.llm.gateway` (no cloud fallback).
- **`BrowserTaskManager.get_instance().attach_adaptive_scene_adapter(...)`:** binds both `adaptive_scene_adapter` and the runtime-owned `PerceptionService`.
- **Production default preservation:** Because `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0` and `SAM_VISUAL_SCENE_OBSERVER_ENABLED=0` by default, the adapter remains completely dormant until explicitly enabled for a controlled session.

### Live Boot Verification (`task-504` / `summary_v2a.json`)
- **Runtime ID:** `rt_9e59d1ed49`
- **Startup time:** `2,346.3 ms`
- **Attached components verified live:**
  - `adaptive_scene_adapter_attached`: **`True`**
  - `perception_service_attached`: **`True`**
  - `safety_controller_attached`: **`True`**
  - Agents: `MainAgent`, `PydanticAIPlannerAgent`, `ExecutionAgent`, `VerifierAgent`
  - Control plane: `Orchestrator`, `DeterministicScheduler`, `UnifiedInputPipeline`, `TaskStateStore`

## 2. End-to-End Voice-Initiated Application Pipeline Trace (`task-519`)
Automated audio acceptance (Kokoro CPU synthesized user utterance → Whisper Large-v3 Intel NPU → canonical pipeline; clearly distinct from physical owner microphone testing):

1. **Synthesized utterance:** `"Search buses from Hyderabad to Bengaluru on December 28"` (Kokoro CPU, cold `2,897.5 ms`).
2. **Whisper Large-v3 NPU transcription:** `"Search buses from Hyderabad to Bengaluru on December 28."` (`device=NPU`, cold `MISS` `212.2 s` / `1,066.2 ms`; **subsequent warm run `HIT` `8.41 s`!!** — `25.2×` faster cache reuse).
3. **Canonical submission:** `rt.pipeline.submit("voice", transcribed_text, metadata={"session_id": "v2a_voice_sess", ...})` → **`req_1696e67e`** (`voice_to_pipeline_ms: 589.1 ms`).
4. **Full traced call chain (actual runtime logs from `task-519`):**
   - `MainAgent` → `Orchestrator` → `PlannerAgent` (`task_ae965fb37e6e588197de48e87456603d:v1:step_1`)
   - `DeterministicScheduler` → `ExecutionAgent` (`exec_task_ae965fb37e6e588197de48e87456603d:v1:step_1_1`, `tool='browser.perform_web_task'`)
   - `BrowserTaskManager` (`btask_7b974076b3`, `bsess_ab1a90b1`, launched managed Chrome `brinst_bd002141` over CDP `127.0.0.1:50356`)
   - When `shutdown_runtime(rt)` executed 0.5 s after submit, `BrowserTaskManager._assert_live_authority()` **cleanly failed closed** (`EXECUTOR_STEP_CANCELLED`) — zero orphaned actions dispatched after runtime shutdown.

## 3. Live OVMS Adaptive Scene Triage Probe (`W1_TRAVEL_SEARCH`)
On the real localhost `/travel` cookie-overlay page (`task-519`):
- `triggered`: `True` (`deterministic_obstruction:TARGET_OBSTRUCTED`)
- `vlm_invoked`: `True`
- `geom_kind`: `TARGET_OBSTRUCTED`
- `triage_overlay`: `cookie` (`blocking=yes`)
- `vlm_latency_ms`: `3,399.7 ms` (first cold call after runtime startup; warm repeated session calls measured `1,584.5–1,621.7 ms` in `05_VOICE_AND_SESSION_RESPONSIVENESS.csv`).

## 4. Supported Controlled-Session Configuration
- **Production defaults (unchanged):**
  - `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0`
  - `SAM_VISUAL_SCENE_OBSERVER_ENABLED=0`
  - `SAM_VISUAL_SCENE_SHADOW_MODE=1`
  - `SAM_BROWSER_EXECUTION_MODE=structured`
  - `SAM_VISUAL_ESCALATION_ENABLED=0`
  - Cloud vision flags: `0`
- **Controlled V2-A localhost session overrides:**
  - `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=1`
  - `SAM_VISUAL_SCENE_OBSERVER_ENABLED=1`
  - `SAM_EXTERNAL_LOCAL_ENDPOINT=1`, `SAM_MODEL_PROFILE=UNIFIED_MULTIMODAL`, `SAM_LLM_MODE=LOCAL_FIRST`
  - `SAM_VISION_BASE_URL` / `SAM_REASONING_BASE_URL`: `http://127.0.0.1:8101/v1` (`Qwen3-VL-4B-Instruct`)
  - Keep `SAM_VISUAL_ESCALATION_ENABLED=0` and all cloud fallback flags `0`.
