# 03 — Microsoft UFO Source-Level Analysis

**Investigation Date:** 2026-12-16  
**Repository:** `c:\Users\kvred\projects\UFO` (`https://github.com/microsoft/UFO`)  
**Git Metadata:** Downloaded without `.git` directory (branch and commit hash unavailable locally)  
**Version:** Monorepo containing **UFO² `v2.0.0`** (`ufo/`, Desktop AgentOS) and **UFO³** (`galaxy/` + `aip/`, Multi-Device Constellation Galaxy)  
**License:** `MIT License` (`Copyright (c) Microsoft Corporation`, [LICENSE](file:///c:/Users/kvred/projects/UFO/LICENSE))  

---

## 1. Version Distinction & Documentation vs. Reality Check

Inspecting the actual codebase prevents conflating UFO², UFO³, and unimplemented proposals:
1. **`ufo/` (UFO² `v2.0.0` Desktop AgentOS):** The Windows single-host multi-agent framework (`HostAgent`, `AppAgent`, `AppPuppeteer`, Windows UIA + WinCOM + OmniParser + local/HTTP FastMCP servers, `EvaluationAgent`).
2. **`galaxy/` + `aip/` (UFO³ Multi-Device Agent Galaxy):** A separate cross-device DAG orchestration layer (`TaskConstellation`, `ConstellationAgent`, `AIP` WebSocket protocol) coordinating heterogeneous devices (`LinuxAgent`, `MobileAgent`, Windows `HostAgent`).
3. **Unimplemented / Stubbed Documentation Claims Verified in Source:**
   - **Picture-in-Picture (PiP) Virtual Desktop:** Advertised in [ufo/README.md](file:///c:/Users/kvred/projects/UFO/ufo/README.md#L46-L80) as *"coming soon"*, with **`0` source hits** for `picture_in_picture` or `virtual_desktop` in `ufo/`.
   - **Browser Automation (`WebReceiver`):** Registered in `ufo/automator/app_apis/factory.py:97` for web apps, **but** `ufo/automator/app_apis/web/webclient.py:81-108` confirms `click_element()` and `type_text()` are **unimplemented stubs** returning `"Browser automation not available. Would require Selenium/Playwright."` UFO² can only fetch read-only HTML via `safe_get` (`web_crawler`) or click browser pixels/UIA trees externally.
   - **OmniParser Endpoint Default:** `config/ufo/system.yaml:90-95` configures `OMNIPARSER.ENDPOINT` to a public `gradio.live` URL (`CONTROL_BACKEND` defaults to `["uia"]` only, so OmniParser is off by default).

---

## 2. Agent Architecture (Phase C1)

### 2.1 Central Coordination & State Machine
- **Entry & Sessions (`ufo/ufo.py`, `ufo/module/session_pool.py`, `ufo/module/sessions/session.py`):** `Session` extends `WindowsBaseSession`, initializing `MCPServerManager`, `LocalCommandDispatcher`, `HostAgent`, and `BaseRound` loops (`MAX_STEP = 50` in `config/ufo/system.yaml:15`).
- **Two-Tier Agent Hierarchy:**
  - **`HostAgent` (`ufo/agents/agent/host_agent.py:143`):** Parses the user request, selects/launches the target desktop window (`select_application_window`), instantiates per-app `AppAgent` instances (`appagent_dict`), and delegates subtasks.
  - **`AppAgent` (`ufo/agents/agent/app_agent.py:44`):** Runs a ReAct-style `AppAgentProcessor` pipeline per step using a formal Finite State Machine (`ufo/agents/states/app_agent_state.py`: `CONTINUE`, `FINISH`, `CONFIRM`, `ERROR`, `FAIL`, `PENDING`, `SCREENSHOT`). When `AppAgent` reaches `FinishAppAgentState` (`lines 128-183`), `next_agent()` returns control to `HostAgent` (`ContinueHostAgentState`), enabling multi-application workflows.
- **Processor Pipeline (`ufo/agents/processors/strategies/app_agent_processing_strategy.py`):** Each `AppAgent` step runs 5 modular, dependency-annotated strategies (`@depends_on` / `@provides`):
  1. `AppScreenshotCaptureStrategy` (`lines 79-248`)
  2. `AppControlInfoStrategy` (`lines 434-680`)
  3. `AppLLMInteractionStrategy` (`lines 824-1306`)
  4. `AppActionExecutionStrategy` (`lines 1307-1619`)
  5. `AppMemoryUpdateStrategy` (`lines 1620-1872`)
- **Context Sharing (`ufo/agents/memory/blackboard.py:36`):** A shared `Blackboard` holds `questions`, `requests`, `trajectories`, and `screenshots` across `HostAgent` and all `AppAgent` instances.

### 2.2 Comparison with SAM
- **What SAM Already Does Better:** SAM's `DeterministicScheduler` + `ResourceManager` + `TaskStateStore` + `ToolCallingLayer` + `ApprovalManager` provides true async concurrency, durable crash recovery, HMAC capability binding, and non-blocking voice interaction—all absent from UFO²'s single-threaded step loop.
- **What UFO Strengthens in SAM:** (1) Per-step modular **DataCollection -> ControlMerging -> LLM -> Execution -> Memory** strategy pipeline (`@depends_on`/`@provides`), (2) **Host -> App** scoping with explicit `select_application_window` focus binding, and (3) **MCP-hosted UI & COM tool separation** (`ui_mcp_server.py` splitting `DataCollection` read-only tools from `Action` mutating tools).

---

## 3. Hybrid Computer Execution (Phase C2)

UFO routes actions across three interfaces through `AppPuppeteer` (`ufo/automator/puppeteer.py:22`) and `Computer` (`ufo/client/computer.py:22`):

1. **Application Native APIs (WinCOM / CLI / Web Crawler):**
   - `COMReceiverFactory` (`ufo/automator/app_apis/factory.py:33-94`) maps `WINWORD.EXE`, `EXCEL.EXE`, `POWERPNT.EXE` (`olk.exe` mapped in CLSID table without a client class) to `WordWinCOMReceiver`, `ExcelWinCOMReceiver`, `PowerPointWinCOMReceiver`, exposed as FastMCP servers (`word_wincom_mcp_server.py`, etc.).
   - `config/ufo/system.yaml:107-110` prefers MCP servers (`USE_MCP: True`, `MCP_FALLBACK_TO_UI: True`).
2. **Structured Windows UI Automation (`pywinauto` + `UIAutomationClient`):**
   - `UIABackendStrategy` (`ufo/automator/ui_control/inspector.py:174-250`) enumerates visible desktop windows via Win32 (`Desktop(backend="win32").windows()` to avoid UIA COM stalls), wraps handles in `UIAWrapper`, and queries descendants via `IUIAutomationCacheRequest` filtered by `CONTROL_LIST` (`Button`, `Edit`, `TabItem`, `Document`, `ListItem`, `MenuItem`, etc.).
   - `ActionExecutor.execute()` (`ufo/automator/action_execution.py:85-133`) looks up `control_id` in `control_dict`, validates `is_enabled() and is_visible()`, and invokes `AppPuppeteer.execute_command` (`click_input`, `type_keys`, `set_text`, etc.).
3. **Vision-Based Grounding (`OmniparserGrounding` + `click_on_coordinates`):**
   - When `"omniparser"` is in `CONTROL_BACKEND`, `AppControlInfoStrategy._collect_grounding_controls` (`lines 628-658`) sends the saved PNG screenshot to `OmniParser` (YOLO + PaddleOCR/captioner) and merges detected boxes with UIA boxes via IoU overlap (`IOU_THRESHOLD_FOR_MERGE: 0.1`, `merge_target_info_list`).
   - For unindexed targets, `ui_mcp_server.py:329-420` exposes `click_on_coordinates(x, y)` and `drag_on_coordinates(...)` using normalized `[0.0, 1.0]` window-relative coordinates.

### Generalization Assessment
- **High generalization for standard Win32/UWP/WPF apps** via UIA + SoM visual annotation, and **high precision for Office** via WinCOM MCP servers.
- **Poor generalization for dynamic web apps:** Because `WebReceiver` action methods are stubs and Chrome/Edge expose dense/custom DOMs through coarse UIA trees, UFO² lacks reliable web automation compared to SAM's Playwright stack.

---

## 4. Observation & Environment State (Phase C3)

- **Acquisition Cadence:** Strictly **step-synchronized, on-demand**, NOT continuous. Every `AppAgent` step runs `AppScreenshotCaptureStrategy` -> `AppControlInfoStrategy`, writes `action_step{N}.png` and `action_step{N}_annotated.png` to disk (`compress_level=1` PNG), and sleeps `SLEEP_TIME = 1s` between subtasks (`ufo/module/basic.py:178`).
- **RDP-Resilient Capture (`ufo/automator/ui_control/screenshot.py:82-250`):** `ControlPhotographer.capture()` tries: (1) `control.capture_as_image()`, (2) `_win32_print_window(hwnd)` using `PrintWindow(..., PW_RENDERFULLCONTENT=2)` (captures occluded/off-screen windows and disconnected RDP sessions!), (3) `DesktopPhotographer` BitBlt fallback.
- **Visual Annotation (Set-of-Marks):** Draws color-coded bounding boxes and integer IDs (`ANNOTATION_COLORS`, `ANNOTATION_FONT_SIZE: 22`) onto the screenshot for the VLM, optionally drawing a live red Win32 outline (`window.draw_outline`) on the target window (`ui_mcp_server.py:232`).
- **State Synchronization:** `UIServerState` (`ui_mcp_server.py:129`) caches `selected_app_window`, `control_dict`, and `puppeteer` per window selection; `Blackboard` shares step trajectories and screenshots across agents. There is **no background observer, no frame ring, and no observation versioning/epoch ID** across async OS events—if UI changes mid-batch during `ACTION_SEQUENCE`, `ActionExecutor._control_validation` only catches disabled/invisible cached wrappers (`action_execution.py:28-41`), not layout shifts or newly popped dialogs unless `ui_state` is re-collected.

---

## 5. Verification & Autonomous Recovery (Phase C4)

- **Pre-Action Validation (`ui_mcp_server.py:170-188`, `action_execution.py:28-41`):** `_verify_id(id, name, control_dict)` checks ID existence and logs a warning on name mismatch (still executes!); `ActionExecutor._control_validation` checks `is_enabled() and is_visible()`.
- **Post-Action Verification:** **Mostly LLM self-assessment + weak tool return strings.** Notice `ui_mcp_server.py:276-278` literally emits `"Executed action ..., please check the application for whether it took effect."` On the next step, `AppAgent` receives the new screenshot + UIA tree (`INCLUDE_LAST_SCREENSHOT: True`) and decides `CONTINUE` vs `FINISH` vs `FAIL`.
- **Post-Hoc Evaluation (`ufo/agents/agent/evaluation_agent.py`):** `EvaluationAgent` runs *after* a session/round finishes, feeding logged trajectories + screenshots to a VLM judge (`EVA_SESSION: True`). This is offline/post-hoc scoring, **not** SAM-style inline deterministic pre-completion verification.
- **Bounded Loops & Recovery:** Loops are bounded by `MAX_STEP: 50` (`ufo/module/basic.py:200`) and `JSON_PARSING_RETRY: 3`. On action error, `LocalCommandDispatcher.generate_error_results` returns an error string prompting the LLM to pick another command on the next turn (`dispatcher.py:55`). No structured `VerificationDebt` or constraint-invalidation state machine exists.

---

## 6. Security & Performance (Phase C5)

### Security Strengths
1. **Prompt Sanitization (`ufo/prompter/prompt_sanitizer.py:60-130`):** `sanitize_user_input()` is wired across all prompters (`agent_prompter.py`, `eva_prompter.py`, etc.), enforcing `_MAX_INPUT_LENGTH = 10_000`, neutralizing role impersonation (`[SYSTEM]:`, `## SYSTEM:`), confirmation-bypass phrases, and instruction overrides, and wrapping inputs in `<user_input name="...">...</user_input>`.
2. **Path Traversal Protection (`ufo/automator/path_validator.py`):** Blocks Windows/Linux system directories (`C:\Windows`, `Program Files`, etc.), reserved device names (`CON`, `PRN`, `COM1`), and paths outside `base_directory`.
3. **SSRF Guard (`ufo/utils/url_security.py`):** Blocks non-HTTP(S) schemes, private/loopback/metadata IPs (`169.254.0.0/16`, `127.0.0.0/8`, NAT64/6to4/Teredo), and re-validates redirects.
4. **Confirmation Snapshot Integrity (`app_agent_processing_strategy.py:1361-1418`):** When `SAFE_GUARD=True` and an action carries `status="CONFIRM"`, UFO deep-copies `pending_actions` and enforces single-consumption (`action_execution_started`) so user approval cannot be replayed onto a later LLM response.

### Security & Performance Weaknesses
- **External OmniParser Cloud Risk:** Default `OMNIPARSER.ENDPOINT` points to an untrusted third-party `gradio.live` URL—sending desktop screenshots offsite if enabled.
- **High Latency & Token Cost:** Captures lossless PNGs (`compress_level=1`), optionally sends both annotated + previous screenshots every single step, and relies on remote GPT-4V/cloud VLM calls per step (`REQUEST_TIMEOUT: 250s`, `MAX_TOKENS: 2000`, optional `all-MiniLM-L6-v2` + `clip-ViT-B-32` control filtering).
- **No Global OS Takeover / Kill Switch:** Lacks Freefall's `WH_KEYBOARD_LL`/`WH_MOUSE_LL` user-takeover detection and double-Esc emergency stop.

### Selectively Adoptable Mechanisms for SAM
1. **`PrintWindow(..., PW_RENDERFULLCONTENT=2)` fallback (`screenshot.py:136-205`):** Captures occluded/background/RDP windows cleanly on Windows.
2. **UIA + Visual SoM IoU Merging (`app_agent_processing_strategy.py:660-680`):** Deduplicate UIA accessibility elements with visual detections when automating unlabeled custom desktop controls (using a **local** model/detector, never a public Gradio endpoint).
3. **`PromptSanitizer` pattern (`prompt_sanitizer.py`):** Deterministic regex neutralization + XML data delimiters (`<untrusted_observation>`) on all DOM text, OCR text, and UIA control labels before LLM prompt assembly.
4. **Data vs. Action MCP Tool Split (`ui_mcp_server.py`):** Separating read-only observation tools from mutating action tools if/when SAM exposes an MCP layer.
