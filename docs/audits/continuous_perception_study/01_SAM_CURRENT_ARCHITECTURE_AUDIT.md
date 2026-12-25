# 01 — SAM Current Architecture Audit (AS-IS)

**Investigation Date:** 2026-12-16  
**Repository:** `c:\Users\kvred\projects\ai-assistant`  
**Branch:** `automation/browser`  
**Commit:** `fc3ad1916176f6bbadcd81349e77446cf91909e0` (`fc3ad19`, plus uncommitted Phase `15`–`16R-E2R3+V` working tree edits)  
**Version / Governance Baseline:** SAM V2 — Phase `9R-C9` Consolidated Architecture + Phase `16R-E2R3 + V` Browser & Virtual Cursor Closure  
**License:** No `LICENSE` file present at repository root  

---

## 1. Executive Summary of AS-IS State

SAM is a modular, security-hardened Windows desktop and browser automation backend (with a React + TypeScript frontend and Tauri 2 shell) built around a strict separation between **intent/planning**, **deterministic authorization**, and **tool execution**. Unlike ad-hoc agent scripts, SAM already enforces:

1. **Single Composition Root (`bootstrap/composition.py`):** Builds `AppRuntime` with isolated multi-runtime support (`isolated=True`), ordered startup (`bootstrap/lifecycle.py`), crash-recovery sweeping, and clean shutdown.
2. **Four Canonical PydanticAI Agents (`agents/`):** `MainAgent`, `PlannerAgent`, `PydanticAIExecutionAgent`, and `VerifierAgent`, bounded by `BoundedAgentCallRunner` (`max_workers=4`, `max_in_flight=8`).
3. **Deterministic Security Boundary (`security/`, `execution/tools/`):** `ToolCallingLayer` + `BaseTool.execute()` + `PermissionManager` + `ApprovalManager` (two-sided SQLite attempt binding, HMAC `CapabilitySigner`, hash-chained `SecurityAuditLedger`, recursive forged-flag rejection).
4. **Sophisticated Browser Runtime (`capabilities/browser/`):** Uses Playwright (`1.60.0`) over Chrome CDP (`BrowserLifecycleManager`), hybrid `aria_snapshot(mode="ai")` + custom `page.evaluate()` DOM scraping, `FieldLifecycleState` state machine, `BrowserActionValidator`, `BrowserDecisionEngine` (Deterministic -> Laya -> Qwen3-4B GPU -> Cloud), `VisualFallbackResolver`, and an independent Win32 click-through virtual cursor (`windows_cursor_overlay.py`).

However, source-level inspection reveals **critical architectural gaps** for continuous perception and general computer use:
- **Zero continuous screen perception:** `ScreenCaptureService` (`services/screen_capture_service.py`) performs synchronous on-demand `PIL.ImageGrab.grab()` only; there is no background frame grabber, change detector, or frame ring buffer.
- **Unreachable local vision bug in `VisionManager`:** `core/vision_manager.py:134-169` (`_analyze_with_local_model`) returns on error inside its `except` block at line 145, leaving lines 147–168 (`VisualScene` parsing and confidence gating) unreachable inside the `except` block and causing `None` return on `try` success.
- **General Desktop UI control gap:** While `capabilities/desktop/uia.py` (`UIAutomationCapability`) and `capabilities/desktop/vision.py` (`VisionAutomationCapability`) exist behind `DesktopAutomationRouter`, `bootstrap/capabilities.py:111-115` only exposes three desktop tools (`desktop.open_app`, `desktop.window_control`, `desktop.media_control`)—no general `desktop.click`, `desktop.type`, `desktop.hotkey`, or `desktop.observe` tool is registered in `ToolRegistry`.
- **Zero MCP client/server integration:** `git grep` confirms `0` Model Context Protocol (`mcp` / `fastmcp`) client or server implementations in SAM.
- **Browser observation/locator split:** `capabilities/browser/drivers/dom_analyzer.py:354` calls `page.aria_snapshot(mode="ai")`, strips Playwright's `[ref=...]` tags, builds a separate custom `obs_N_eK` list, and reconstructs fragile role/CSS locators in `generic_engine.py`, even though SAM's installed `playwright==1.60.0` natively ships `aria-ref=` (`coreBundle.js:15901`) and `boxes=True`.

---

## 2. Verified AS-IS Architecture Diagram

```mermaid
flowchart TB
    subgraph Ingress["User Ingress & Voice"]
        UI["React + Tauri Frontend / WS (server/ws.py)"]
        MIC["AudioInputRuntime (CLIENT_INGRESS / BACKEND_MIC)"]
        WW["WakeWordService / OpenWakeWord"]
        CS["ConversationSession + TurnManager (interaction/voice/)"]
        UIP["UnifiedInputPipeline (interaction/input_pipeline.py)"]
    end

    subgraph Agents["Canonical Agents & Orchestration"]
        MA["MainAgent (agents/main_agent.py)\nL1 Regex -> L2 PydanticAI -> L3 Guardrails"]
        ORCH["Orchestrator (orchestration/orchestrator.py)\nAdmission, Lifecycle, Recovery"]
        PA["PlannerAgent + GraphBuilder (orchestration/planning/)"]
        SCHED["DeterministicScheduler (orchestration/scheduling/scheduler.py)\nDAG + ResourceLocks"]
        EA["PydanticAIExecutionAgent -> AgentHarness"]
        VA["VerifierAgent (agents/verifier_agent.py)\nRead-only postcondition checks"]
    end

    subgraph SecurityExec["Security & Execution Boundary"]
        TCL["ToolCallingLayer (execution/tools/calling_layer.py)"]
        PM["PermissionManager + ApprovalManager (security/)"]
        BT["BaseTool.execute -> _do_execute (execution/tools/base.py)"]
        VIZ["ExecutionVisualizationController (execution/visualization/)\nWin32 Virtual Cursor Overlay"]
    end

    subgraph Capabilities["Capabilities & Drivers"]
        BR["BrowserTaskManager (capabilities/browser/task_manager.py)\nInternal Loop: Observe -> Context -> Decide -> Validate -> Act -> Verify"]
        DOM["DOMAnalyzer + BrowserController (Playwright 1.60.0 CDP)"]
        VF["VisualFallbackResolver (on-demand screenshot)"]
        DESK["DesktopTools (open_app, window_control, media_control)\n[UIA/Vision router unexposed as click/type tools]"]
        OTH["WhatsApp, Spotify, Terminal, Filesystem, VSCode, Utilities"]
    end

    subgraph ContextObs["Background Context & Persistence"]
        DCM["DesktopContextManager (1s Win32/UIA poll)\nInvalidates VisionManager cache"]
        VM["VisionManager (core/vision_manager.py)\nOn-demand ScreenCaptureService (PIL.ImageGrab)"]
        TSS["TaskStateStore + Migrations (persistence/)"]
        MEM["LayeredMemoryManager + EpisodicMemory (memory/)"]
        GW["LLM Gateway (providers/llm/gateway.py)\nOpenRouter / Gemini / OpenAI / Local Qwen3-4B OV"]
    end

    MIC --> WW --> CS --> UIP
    UI --> UIP
    UIP --> MA
    MA -->|CHAT| GW
    MA -->|ACTIONABLE_TASK| ORCH --> PA --> TSS --> SCHED --> EA --> TCL
    TCL --> PM
    TCL --> BT
    BT --> BR --> DOM
    BR --> VF
    BR --> VIZ
    BT --> DESK
    BT --> OTH
    SCHED --> VA
    DCM -->|1s poll / state_changed| VM
    DCM -->|context_changed| MEM
```

---

## 3. Subsystem-by-Subsystem Audit (17 Areas)

| # | Subsystem | Status | Authoritative Files & Symbols | Actual Implemented Behavior & Findings |
| :--- | :--- | :--- | :--- | :--- |
| **1** | **Wake-word detection** | **Implemented** | [services/wakeword/engine.py](file:///c:/Users/kvred/projects/ai-assistant/services/wakeword/engine.py), [providers/wakeword/openwakeword_provider.py](file:///c:/Users/kvred/projects/ai-assistant/providers/wakeword/openwakeword_provider.py), [services/wakeword/supervisor.py](file:///c:/Users/kvred/projects/ai-assistant/services/wakeword/supervisor.py) | 16 kHz mono 80 ms (1280-sample) frames; `OpenWakeWord` neural detection + `is_hey_sam_match` / `is_confirmed_wake_phrase` phonetic fallback; feeds `ConversationSession` in `CLIENT_INGRESS` mode (`services/assistant_manager.py:312-327`). |
| **2** | **Voice interaction & session lifecycle** | **Implemented** | [interaction/voice/session.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/session.py), [interaction/voice/turn_manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/turn_manager.py), [interaction/voice/speech_gate.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/speech_gate.py), [interaction/voice/tts.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/tts.py), [providers/stt/openvino_whisper.py](file:///c:/Users/kvred/projects/ai-assistant/providers/stt/openvino_whisper.py) | `ConversationSession` FSM (`IDLE -> ACTIVATING -> ACTIVE_LISTENING -> TRANSCRIBING -> INPUT_READY -> PROCESSING -> SPEAKING -> WAITING_FOR_USER -> INTERRUPTING -> MUTED`). Supports OpenVINO Whisper `large-v3-int8` on NPU/GPU/CPU (`config/settings.py:111-193`), Kokoro TTS, barge-in (`INTERRUPTING`), and continuous multi-turn mode (`inactivity_timeout_seconds=0.0` default). |
| **3** | **Intent understanding & classification** | **Implemented** | [interaction/input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/input_pipeline.py), [agents/main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py), [interaction/routing/](file:///c:/Users/kvred/projects/ai-assistant/interaction/routing/) | `UnifiedInputPipeline` strips `_UNTRUSTED_CONTROL_METADATA_KEYS` (`lines 20-52`) and routes to `MainAgent`. 3-layer triage: Layer 1 regex fast-path (cancel/status/pause/resume/mic/greetings), Layer 2 PydanticAI `IntentDecisionContract` (`CHAT`, `ACTIONABLE_TASK`, `TASK_CONTROL`, `TASK_MODIFICATION`, `CLARIFICATION_REQUIRED`, `IGNORE`), Layer 3 validation. |
| **4** | **Main orchestrator** | **Implemented** | [orchestration/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/orchestrator.py), [orchestration/lifecycle/](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/) | Slim coordinator delegating to `ApprovalResumptionCoordinator`, `TaskCancellationCoordinator`, `OutcomeEvaluationService`, `TaskContextController`, `PlanModificationCoordinator`, and `DurableQueueRecoveryService`. Enforces `runtime_generation` staleness checks (`lines 122-141`). |
| **5** | **Planner** | **Implemented** | [agents/planner_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/planner_agent.py), [orchestration/planning/planner.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/planner.py), [orchestration/planning/graph_builder.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/graph_builder.py) | `PydanticAIPlannerAgent` produces `PlanProposalContract` (cycle-checked DAG of `StepPlanContract` with `tool_name`, `tool_args`, `dependencies`, `expected_postconditions`). For web goals, emits a **single rolling-horizon** `browser.perform_web_task` step rather than guessing fine-grained DOM steps upfront. |
| **6** | **Executor** | **Implemented** | [agents/execution_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/execution_agent.py), [execution/harness.py](file:///c:/Users/kvred/projects/ai-assistant/execution/harness.py), [execution/tools/calling_layer.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py), [execution/tools/base.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/base.py) | `PydanticAIExecutionAgent` validates arguments and delegates via `ToolCallingLayer` -> `BaseTool.execute()` -> `_do_execute()`. `AgentHarness` implements a step-level closed loop (`OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> ACT -> WAIT -> RE-OBSERVE -> VERIFY -> CHECKPOINT`), though browser tasks implement their own parallel loop in `BrowserTaskManager.execute_task_loop`. |
| **7** | **Verifier** | **Implemented (Domain-dependent)** | [agents/verifier_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/verifier_agent.py), [execution/verification/registry.py](file:///c:/Users/kvred/projects/ai-assistant/execution/verification/registry.py), [capabilities/browser/verification.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/verification.py) | Deterministic `BaseVerifier` precedence via `VerificationRegistry`, with read-only LLM fallback (`LLMVerificationAssessment`). Default `ToolContract.verify()` fails closed (`VerificationStatus.UNAVAILABLE`). Browser verification enforces `FieldLifecycleState` + URL/DOM delta checks; `DesktopWindowControlTool` has `has_verification=False` (`capabilities/desktop/tools.py:147`). |
| **8** | **Task-state management** | **Implemented** | [persistence/task_state_store.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/task_state_store.py), [persistence/database.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py), [persistence/migrations/](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/) | Authoritative SQLite store with atomic conditional `UPDATE` transitions, single terminal outcomes (`COMPLETED`/`FAILED`/`CANCELLED`), `OUTCOME_UNKNOWN` crash preservation, ordered schema migrations (`v001`–`v003`), and hermetic test isolation (`TESTING=1` fail-closed). |
| **9** | **Browser automation** | **Implemented (Active hardening)** | [capabilities/browser/task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py), [capabilities/browser/drivers/dom_analyzer.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/dom_analyzer.py), [capabilities/browser/generic_engine.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/generic_engine.py), [capabilities/browser/context_builder.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/context_builder.py), [capabilities/browser/validator.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/validator.py) | 12 registered tools; `browser.perform_web_task` runs an internal 15-step closed loop over CDP Playwright (`1.60.0`), with `BrowserContextBuilder`, `BrowserDecisionEngine`, `BrowserActionValidator`, `BrowserVerifier`, `BrowserRecoveryManager`, `VisualFallbackResolver`, and `windows_cursor_overlay.py`. Legacy Phase-2 site adapters (`AbhiBusAdapter`, etc.) remain on disk in `capabilities/browser/search/`. |
| **10** | **Desktop automation** | **Partially Implemented** | [capabilities/desktop/tools.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/tools.py), [capabilities/desktop/router.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/router.py), [capabilities/desktop/uia.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/uia.py), [capabilities/desktop/vision.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/vision.py), [core/vision_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/vision_manager.py) | Only `open_app`, `window_control`, `media_control` are exposed in `ToolRegistry`. `UIAutomationCapability` and `VisionAutomationCapability` are implemented under `DesktopAutomationRouter` for `click`/`type`/`hover`, but **no desktop click/type/hotkey/observe tools are registered**, `VisionManager._analyze_with_local_model` has a critical unreachable-code bug (`lines 145-168`), and `ScreenCaptureService` is synchronous on-demand only. |
| **11** | **Tool & MCP integration** | **Tools: Implemented; MCP: Missing** | [bootstrap/capabilities.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/capabilities.py), [capabilities/registry.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/registry.py) | Canonical `ToolRegistry` + `CapabilityRegistry` across 9 domain packages. **Zero MCP client or server code exists** (`git grep` for `mcp`/`fastmcp` returned 0 code matches). |
| **12** | **Memory & personalization** | **Implemented** | [memory/layered_memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/layered_memory_manager.py), [memory/episodic_memory.py](file:///c:/Users/kvred/projects/ai-assistant/memory/episodic_memory.py), [memory/memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/memory_manager.py) | 5-layer memory (`ConversationSessionMemory`, `TaskWorkingMemory`, `EpisodicMemory`, `SemanticMemory`, `UserPreferenceMemory`) with strict budget caps (`max_total_chars=4000`), SQLite authority, optional vector retrieval (`chromadb`), and `DesktopContextManager` subscription for episode tracking. |
| **13** | **Model routing & inference** | **Implemented** | [providers/llm/gateway.py](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/gateway.py), [providers/llm/pydantic_ai_adapter.py](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/pydantic_ai_adapter.py), [config/settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py), [capabilities/browser/decision_engine.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/decision_engine.py) | `LLM Gateway` routes by `RoutingPolicy` (`CONVERSATIONAL` -> `local_conversation` Qwen3-4B OpenVINO GPU -> Gemini -> OpenRouter; `CLOUD_AGENT` -> OpenRouter -> Gemini -> xAI -> OpenAI) with 60s provider cooldowns. Browser decisions default to local `Qwen3-4B-Instruct-2507-int4-ov` (`MAX_PROMPT_CHARS<=8000`) with privacy-gated cloud escalation (`LLMDecisionProvider`). |
| **14** | **Error recovery & replanning** | **Partially Implemented** | [orchestration/lifecycle/outcome_evaluator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/outcome_evaluator.py), [orchestration/lifecycle/modification_coordinator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/modification_coordinator.py), [capabilities/browser/recovery.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/recovery.py) | Orchestrator supports mid-task user modification (`PlanModificationCoordinator`) and durable crash recovery (`DurableQueueRecoveryService`). Browser loop supports bounded milestone retries (`max_retries=3`), dialog/Escape recovery, and `DELIVER_NOW` partial delivery. Generic multi-step DAG replanning on arbitrary desktop step failure is limited. |
| **15** | **Safety & authorization** | **Implemented (Strong core; missing live input arbitration)** | [security/permission_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py), [security/approval_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py), [security/capability.py](file:///c:/Users/kvred/projects/ai-assistant/security/capability.py), [security/audit_ledger.py](file:///c:/Users/kvred/projects/ai-assistant/security/audit_ledger.py) | Pure `PermissionManager`, process-bound `ApprovalManager` + HMAC capabilities, `terminal_policy.py` & `filesystem_policy.py`, `assess_browser_privacy` egress gate, and `log_redaction.py`. **Missing:** global OS keyboard/mouse user-takeover hook (`WH_KEYBOARD_LL`/`WH_MOUSE_LL` arbitration) and double-Esc OS hardware kill switch during desktop input. |
| **16** | **Concurrency & task scheduling** | **Implemented** | [orchestration/scheduling/scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/scheduling/scheduler.py), [agents/_concurrency.py](file:///c:/Users/kvred/projects/ai-assistant/agents/_concurrency.py), [execution/resources/](file:///c:/Users/kvred/projects/ai-assistant/execution/resources/) | `DeterministicScheduler` (`ThreadPoolExecutor(max_workers=4)`) with DAG dependencies, `ResourceManager` locks (`APP_FOCUS`, etc.), cooperative `CancellationToken`, and `BoundedAgentCallRunner` reserving 2 interactive slots for `MainAgent` so background tasks do not starve chat. |
| **17** | **Logging, diagnostics & visualization** | **Implemented** | [logs/logger.py](file:///c:/Users/kvred/projects/ai-assistant/logs/logger.py), [events/bus.py](file:///c:/Users/kvred/projects/ai-assistant/events/bus.py), [events/telemetry.py](file:///c:/Users/kvred/projects/ai-assistant/events/telemetry.py), [execution/visualization/controller.py](file:///c:/Users/kvred/projects/ai-assistant/execution/visualization/controller.py) | `RotatingFileHandler` (`logs/sam.log`, `DEBUG`, `request_id` filter), bounded `EventBus` (`256` subscribers/topic), `TelemetryCollector` (`maxlen=200` with token redaction), `SYNC_REQUIRED` WebSocket resync, and non-blocking Win32 `ExecutionVisualizationController` (`Queue(maxsize=32)`). |
| **18** | **Continuous visual perception** | **Missing (Polling metadata only)** | [core/desktop_context_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/desktop_context_manager.py), [services/screen_capture_service.py](file:///c:/Users/kvred/projects/ai-assistant/services/screen_capture_service.py) | `DesktopContextManager` polls foreground HWND, title, UIA browser URL, VS Code/Explorer/Spotify, and system stats every `1000 ms` and invalidates `VisionManager` cache on change. **No continuous frame capture, no pixel/SSIM/luma change gate, no timestamped frame ring, no background UI/tab event stream.** |

---

## 4. Deep Root-Cause Analysis of Browser Automation Failures

Inspection of recent Phase `16R-E2` / `16R-E2R` / `16R-E2R2` / `16R-E2R3` traces (`docs/audits/phase16re2r2/01_SEMANTIC_DECISION_CLOSURE.md`, `docs/audits/phase16re2r3/01_LIVE_BROWSER_INTERACTION_CLOSURE.md`) and `capabilities/browser/` source code shows that previously reported failures across Wikipedia research, dynamic autocomplete, unfamiliar sites, and travel-search workflows did **not** stem primarily from missing raw screenshots or model stupidity.

### 4.1 Evidence-Backed Attribution Matrix

| Failure Scenario | Observed Symptom | Primary Root Causes (Source-Verified) | Would Continuous Screen Perception Alone Fix It? |
| :--- | :--- | :--- | :--- |
| **Wikipedia Research & Follow-up** (`Python programming` -> `Pythonidae`) | Landed on disambiguation/snake page; failed follow-up synthesis or left open tab. | 1. **Intent/Entity Grounding:** `url_normalizer.py` stripped `"programming"` qualifier; `context_builder.py` prompted for short canonical names.<br>2. **Insufficient Verification:** `BrowserVerifier.verify_milestone("INTERACT")` accepted any non-empty `collected_facts` even on disambiguation pages.<br>3. **Prompt Bloat / Budget:** Unbounded `section_text` and JSON indentation pushed `Qwen3-4B` prompts to `21,751`–`24,305` chars. | **No.** A screenshot of the `Pythonidae` Wikipedia page does not fix URL qualifier stripping or premature milestone completion. |
| **Dynamic Autocomplete & Readonly Triggers** (`redbus.in`, `MakeMyTrip`, `B2`) | Typed into `<input readonly>` triggering `TARGET_NOT_EDITABLE`; switched to `To` before selecting `From` suggestion; misbound FAQ accordions to slots; clicked occluded `<div class="srcDestWrapper___">`. | 1. **Semantic Grounding & Widget Typing:** `dom_analyzer.py:infer_widget_kind` misclassified `<input readonly>` as `"textbox"` and missed ARIA-less `.suggest-item` containers (`closest()` returned self).<br>2. **State Machine / Validation:** Early `compute_semantic_form_state()` marked autocomplete fields `SATISFIED` on typed text alone; `Rule 9e`/`9f` ordering bugs allowed field switching.<br>3. **Waiting Behavior:** Bare `0.15s` sleep missed 420–620 ms XHR suggestion portals.<br>4. **Dynamic UI / Occlusion:** Enclosing React wrappers intercepted pointer events; `Call log:` HTML dumps exploded prompt sizes. | **Partially (Diagnostic only), Not Sufficient.** Seeing a dropdown visually helps detect that options opened, but without `FieldLifecycleState`, portal ownership (`aria-controls`/`aria-owns`), bounded DOM waiting, and wrapper-aware Playwright clicking, a vision model would still click stale/occluded targets or switch fields prematurely. |
| **Unfamiliar Website Navigation & Modals** (`MakeMyTrip` auth modal, `#spch` voice overlay) | Loop on unexpected overlays, premature `REQUEST_USER`, or misclassifying Google voice overlay as a blocking dialog. | 1. **Poor Recovery Classification:** `recovery.py` treated non-modal `ELEMENT_OCCLUDED` (`#spch`) as `DISMISS_DIALOG` and matched `"Skip to main content"`.<br>2. **Page-Level Key Routing:** Emitting targetless `PRESS_KEY('Escape')` failed routing in `tools.py` (`browser.type` required `target`).<br>3. **Missing Visual Information:** Unlabeled icon/canvas widgets (`is_dom_grounding_insufficient`) lack DOM names, requiring screenshot fallback. | **Helpful for Overlays & Unlabeled Icons.** Continuous visual + structural state immediately reveals full-screen auth modals, cookie banners, or canvas controls that flat 60-element CSS scraping hides. |
| **Complex Travel-Search Workflows** (`redBus` & `MakeMyTrip` live public sites) | Safely stopped (`safe_behavior=True`, `goal_fulfilled=False`) after 15 steps due to overlapping React portals, `Escape` target routing gap, or login modal. | 1. **Architectural Split & Step Budget:** `BrowserTaskManager` runs a 15-step bespoke loop wrapping custom `page.evaluate()` DOM scraping rather than using Playwright's native `aria-ref=` + `waitForCompletion` + `raceAgainstModalStates`.<br>2. **Action Selection / Context Drift:** Dual active autocomplete portals on live SPAs still compete when only a flat candidate list is serialized under an 8,000-char cap. | **No.** Requires cleaner Playwright native `aria_snapshot(mode="ai")` + `aria-ref=` resolution, per-element actionability, modal-race guards, and structured form-state isolation. |

### 4.2 Local Model vs. Context Quality Finding
Frozen comparative evaluation in `docs/audits/phase16re2r2/03_MODEL_DECISION_COMPARISON.csv` (`M1–M8`) demonstrated:
- `Qwen3-4B-Instruct-2507` (OpenVINO GPU) scored **8/8 (100%)** with `0` invalid actions (`2,084.8 ms` avg latency), matching `openrouter/free` (`8/8`, `11,692.6 ms`) and outperforming `gemini-3.1-flash-lite` (`7/8`, `2,721.9 ms`) once candidate filtering, prompt compaction (`<= 8,000` chars), and validator rules were fixed.
- **Implication:** SAM's browser decision errors were caused primarily by **observation representation, widget semantics, validator bugs, and prompt bloat**, not by `Qwen3-4B` lacking basic reasoning capability.

---

## 5. Summary of SAM's Missing Capabilities

1. **Continuous Local Screen & UI Perception Service:** No background DXGI/WGC frame stream, no cheap perceptual change gate, no timestamped frame ring, and no unified `EnvironmentState` shared across Planner, Executor, Verifier, and Browser/Desktop adapters.
2. **Broken Local Vision Pipeline:** `VisionManager._analyze_with_local_model()` dead-code bug (`core/vision_manager.py:145-168`) and absence of a local VLM (e.g., Qwen2.5-VL/Qwen3-VL) configured by default (`VisualFallbackResolver` requires `OLLAMA_HOST`/`LOCAL_VISION_ENDPOINT` or falls back to cloud).
3. **Playwright Native `aria-ref` & Modal-Race Usage:** SAM strips `[ref=...]` in `dom_analyzer.py:354` instead of leveraging `playwright==1.60.0`'s native `aria-ref=` locator engine, `boxes=True`, and `raceAgainstModalStates`.
4. **General Desktop Execution & User-Input Arbitration:** Desktop lacks registered `desktop.click`/`type`/`hotkey`/`observe` tools and lacks a global `WH_KEYBOARD_LL`/`WH_MOUSE_LL` user-takeover + `Esc x 2` hardware kill switch.
5. **MCP Tool/Server Substrate:** Zero MCP integration for standardized external or sandboxed OS tool hosting.
