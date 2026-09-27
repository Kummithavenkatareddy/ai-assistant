# PHASE E — PHYSICAL ARCHITECTURE MIGRATION MAP

## Executive Summary & Guarantees

Phase E transitions Sam from a flat/mixed package structure (`core/`, `automation/`, `services/`, `tools/`, `browser/`, `whatsapp/`) into the target layered architecture:

```
ai-assistant/
│
├── orchestration/       # Global decision-making, route selection, task lifecycle, interruptions
├── task_context/        # Semantic task state, slot ownership, completion criteria, task indexing
├── workflows/           # Application-specific state machines, steps, outcomes, cross-app DAGs
├── capabilities/        # Declarative application capability catalogs, action specs, permissions
├── execution/           # Concrete tools, adapters, application drivers, real-world verification
├── pipelines/           # Unified input pipeline, voice runtime, STT/TTS routing
├── providers/           # External and local model providers (OpenRouter, Gemini, Ollama, etc.)
├── contracts/           # Canonical shared cross-layer contracts (ActionResult, Identity, Outcomes)
├── infrastructure/      # Database persistence, system event bus, logging
└── ui/                  # Windows desktop presentation, control center, visualizer
```

### Established Authorities & Invariants (MUST NOT BE MODIFIED)
1. **Orchestrator (`core/orchestrator.py`)**: Sole global decision authority for `DIRECT` vs `PLANNED` routing, task ownership, lifecycle, cancellation, resumption, and final workflow outcome evaluation.
2. **TaskScheduler (`core/task_scheduler.py`)**: Sole scheduling authority, execution queue, and authoritative resource lock manager (`AuthoritativeResourceLock`).
3. **ExecutiveAgent (`core/executive_agent.py`)**: Subordinate goal/step planning and execution agent; MUST NOT act as a second scheduler or global router.
4. **SamHarness (`core/harness/harness.py`)**: Deterministic execution capability; MUST NOT act as an independent router.
5. **Workflow Engines (`WorkflowStateMachine` / `LangGraph`)**: Subordinate state machines owning workflow-local state, transition rules, and verification checks.
6. **ActionResult (`core/results/action_result.py`)**: Canonical execution result contract.
7. **ExecutionIdentity (`core/session/identifiers.py`)**: Canonical identity contract for sessions, turns, tasks, goals, attempts, and correlation.
8. **Strangler Migration Invariant**: No big-bang file deletes or directory renames. Every migrated file maintains a backward-compatible shim at its original path re-exporting symbols until all consumers migrate cleanly.

---

## Architectural Taxonomy & Layer Definitions

To avoid conflation between layers, every component is classified into one of seven distinct roles:

| Role | Definition | Allowed Responsibilities | Forbidden Responsibilities |
|---|---|---|---|
| **WORKFLOW** | High-level multi-step sequence & state machine | Defines states, allowed transitions, missing slots, step verification requirements, produces `WorkflowOutcome`. | Cannot own global scheduling, cannot acquire resource locks directly, cannot call drivers directly, cannot bypass Orchestrator. |
| **CAPABILITY** | Declarative specification of application features | Declares action names, required/optional inputs, permission levels, confirmation requirements, canonical `tool_name`. | Cannot execute UI traversal, cannot import `pyautogui`/`win32`, cannot execute commands directly. |
| **TOOL** | Concrete executable unit adhering to `BaseTool` | Implements `execute(params, context) -> ActionResult`, validates parameters against `ToolSchema`. | Cannot act as a workflow state machine, cannot route tasks globally. |
| **ADAPTER** | Translation layer between Tools and concrete Drivers | Bridges generic tool schemas into driver-specific API calls, formats `ActionResult`. | Cannot own scheduling, cannot make orchestrator-level decisions. |
| **DRIVER** | Low-level OS/App controller where side effects happen | Interacts directly with Windows APIs, Win32, UIA, Playwright/CDP, Spotify protocol/process. | Cannot call Orchestrator, cannot call LLMs, cannot schedule tasks, cannot make security decisions. |
| **EXECUTOR** | Dispatcher dispatching validated actions to tools/drivers | Invokes tools through `ToolCallingLayer`, handles timeouts and thread boundaries. | Cannot become a second scheduler, cannot bypass permissions. |
| **VERIFIER** | Real-world outcome confirmation | Checks process state, window title, audio playback, delivery checkmarks, DOM elements. | Cannot report process launch alone as successful task completion. |

---

## Complete Module-by-Module Migration Inventory

| Current Location | Role | Target Layer | Target Location | Public API / Symbols | Importers | Side Effects | Migration Risk | Compatibility Strategy |
|---|---|---|---|---|---|---|---|---|
| `core/workflow_state_machine.py` | WORKFLOW | `workflows/base/` & `workflows/*/` | `workflows/base/state_machine.py`, `workflows/spotify/workflow.py`, `workflows/whatsapp/workflow.py`, `workflows/browser/workflow.py` | `BaseWorkflowStateMachine`, `WorkflowOutcome`, `WorkflowType`, `WhatsAppWorkflowStateMachine`, `SpotifyWorkflowStateMachine`, `BrowserSearchWorkflowStateMachine` | `core/orchestrator.py`, `tests/` | None (pure state transitions) | Low | Keep shim at `core/workflow_state_machine.py` re-exporting all symbols |
| `core/workflow_compiler.py` | WORKFLOW | `workflows/base/` & `workflows/cross_app/` | `workflows/base/compiler.py` | `WorkflowCompiler`, `CompiledStep`, `DataBinding`, `WorkflowCompilationStatus` | `core/orchestrator.py`, `tests/` | None (static DAG validation) | Low | Keep shim at `core/workflow_compiler.py` |
| `core/langgraph_workflow.py` | WORKFLOW | `workflows/whatsapp/` | `workflows/whatsapp/langgraph_workflow.py` | `LangGraphWhatsAppWorkflow`, `WhatsAppGraphState` | `tests/` | None | Low | Keep shim at `core/langgraph_workflow.py` |
| `core/capability_registry.py` | CAPABILITY | `capabilities/` | `capabilities/registry.py` | `CapabilityRegistry`, `ApplicationCapability`, `CapabilityActionSpec`, `ApplicationRegistrationType` | `core/orchestrator.py`, `core/workflow_compiler.py`, `tests/` | In-memory catalog | Low | Keep shim at `core/capability_registry.py` |
| `automation/desktop_automation_router.py` | DRIVER / STRATEGY | `execution/drivers/desktop/` | `execution/drivers/desktop/router.py` | `DesktopAutomationRouter`, `AutomationRegistry`, `AutomationCapability`, `AutomationAction`, `AutomationContext` | `services/action_executor.py`, `automation/automation_engine.py`, `tests/` | Inspects foreground window via Win32 | Medium | Keep shim at `automation/desktop_automation_router.py` |
| `automation/native_capabilities.py` | DRIVER | `execution/drivers/desktop/` | `execution/drivers/desktop/native.py` | `NativeCapabilities`, `SpotifyAutomation`, `VSCodeAutomation`, `ChromeAutomation` | `automation/desktop_automation_router.py`, `tests/` | Spawns processes, manages windows | Medium | Keep shim at `automation/native_capabilities.py` |
| `automation/uia_capability.py` | DRIVER | `execution/drivers/desktop/` | `execution/drivers/desktop/uia.py` | `UIACapability` | `automation/desktop_automation_router.py` | Interacts with Windows UIA trees | Medium | Keep shim at `automation/uia_capability.py` |
| `automation/whatsapp_capability.py` | ADAPTER | `capabilities/whatsapp/` | `capabilities/whatsapp/adapter.py` | `WhatsAppCapability` | `automation/desktop_automation_router.py`, `tests/` | Delegates to `WhatsAppAutomation` | Low | Keep shim at `automation/whatsapp_capability.py` |
| `services/automation/whatsapp_automation.py` | DRIVER | `execution/drivers/whatsapp/` | `execution/drivers/whatsapp/driver.py` | `WhatsAppAutomation`, `WhatsAppState`, `WhatsAppExecutionResult`, `WhatsAppSearchResultExtractor` | `tools/adapters/whatsapp.py`, `automation/whatsapp_capability.py`, `tests/` | Drives WhatsApp Desktop via UIA | High (90KB monolithic file) | Retain exact implementation in driver layer; re-export |
| `services/automation/whatsapp_contact_resolver.py` | DRIVER | `execution/drivers/whatsapp/` | `execution/drivers/whatsapp/contact_resolver.py` | `WhatsAppContactResolver`, `WhatsAppSearchResult`, `WhatsAppResultType` | `services/automation/whatsapp_automation.py`, `tests/` | Fuzzy matches and resolves contacts | Medium | Keep shim at original location |
| `whatsapp/contacts.py` | PERSISTENCE / DRIVER | `execution/drivers/whatsapp/` | `execution/drivers/whatsapp/contacts_db.py` | `ContactDB`, `Contact`, `mask_phone` | `whatsapp/whatsapp_intent_parser.py`, `tools/adapters/whatsapp.py`, `tests/` | SQLite read/write to `database/contacts.db` | Low | Keep shim at `whatsapp/contacts.py` |
| `whatsapp/sender.py` | DRIVER | `execution/drivers/whatsapp/` | `execution/drivers/whatsapp/sender.py` | `WhatsAppSender` | `services/action_executor.py`, `tests/` | Protocol / URL invocation | Low | Keep shim at `whatsapp/sender.py` |
| `browser/browser_controller.py` | DRIVER | `execution/drivers/browser/` | `execution/drivers/browser/controller.py` | `BrowserController`, `BrowserVerificationResult` | `services/browser/`, `automation/native_capabilities.py`, `tests/` | Drives Chrome via Playwright CDP (:9222) | High | Keep shim at `browser/browser_controller.py` |
| `services/browser/browser_automation_controller.py` | ADAPTER | `execution/drivers/browser/` | `execution/drivers/browser/automation_controller.py` | `BrowserAutomationController` | `tools/adapters/browser.py`, `tests/` | Coordinates ChromeController & Search | Medium | Keep shim at original location |
| `services/browser/chrome/chrome_controller.py` | DRIVER | `execution/drivers/browser/` | `execution/drivers/browser/chrome_window.py` | `ChromeController` | `services/browser/browser_automation_controller.py` | Win32 Chrome window focus & tab control | Medium | Keep shim at original location |
| `services/browser/browser_verifier.py` | VERIFIER | `execution/verification/` | `execution/verification/browser.py` | `BrowserVerifier` | `services/browser/`, `tests/` | Checks URL, navigation ready, page title | Low | Keep shim at original location |
| `browser/browser_verification_manager.py` | VERIFIER | `execution/verification/` | `execution/verification/browser_manager.py` | `BrowserVerificationManager` | `browser/browser_controller.py`, `tests/` | Verifies navigation status | Low | Keep shim at original location |
| `tools/adapters/spotify.py` | TOOL / ADAPTER | `execution/adapters/` | `execution/adapters/spotify.py` | `SpotifySearchTool`, `SpotifyPlayTool` | `tools/contracts/registry.py`, `tests/` | Launches `spotify:` URI; verifies title | Low | Keep shim at `tools/adapters/spotify.py` |
| `tools/adapters/whatsapp.py` | TOOL / ADAPTER | `execution/adapters/` | `execution/adapters/whatsapp.py` | `WhatsAppSearchContactTool`, `WhatsAppSendMessageTool` | `tools/contracts/registry.py`, `tests/` | Calls `WhatsAppAutomation` | Low | Keep shim at `tools/adapters/whatsapp.py` |
| `tools/adapters/browser.py` | TOOL / ADAPTER | `execution/adapters/` | `execution/adapters/browser.py` | `BrowserOpenTool`, `BrowserSearchTool` | `tools/contracts/registry.py`, `tests/` | Calls `BrowserAutomationController` | Low | Keep shim at `tools/adapters/browser.py` |
| `tools/adapters/files.py` | TOOL / ADAPTER | `execution/adapters/` | `execution/adapters/files.py` | `FileReadTool`, `FileWriteTool`, `FileListTool` | `tools/contracts/registry.py`, `tests/` | Filesystem operations | Low | Keep shim at `tools/adapters/files.py` |
| `tools/adapters/terminal.py` | TOOL / ADAPTER | `execution/adapters/` | `execution/adapters/terminal.py` | `TerminalExecuteTool` | `tools/contracts/registry.py`, `tests/` | Subprocess command execution | Low | Keep shim at `tools/adapters/terminal.py` |
| `tools/adapters/vscode.py` | TOOL / ADAPTER | `execution/adapters/` | `execution/adapters/vscode.py` | `VSCodeOpenWorkspaceTool`, `VSCodeGetStatusTool` | `tools/contracts/registry.py`, `tests/` | Launches VS Code CLI / process | Low | Keep shim at `tools/adapters/vscode.py` |
| `tools/contracts/registry.py` | TOOL | `execution/tools/` | `execution/tools/registry.py` | `ToolRegistry`, `get_tool_registry()` | Core orchestration, adapters, tests | In-memory singleton | Low | Keep shim at `tools/contracts/registry.py` |
| `tools/contracts/tool.py` | CONTRACT | `contracts/` | `contracts/tool.py` | `BaseTool`, `ToolExecutionContext` | Tool adapters, registry, tests | None | Low | Keep shim at `tools/contracts/tool.py` |
| `tools/contracts/schemas.py` | CONTRACT | `contracts/` | `contracts/schemas.py` | `ToolSchema`, `ToolParameter`, `PermissionLevel`, `IdempotencyMode`, `RetryPolicy` | Tool definitions, capability specs | None | Low | Keep shim at `tools/contracts/schemas.py` |
| `tools/calling_layer/calling_layer.py` | EXECUTOR | `execution/tools/` | `execution/tools/calling_layer.py` | `ToolCallingLayer` | `services/action_executor.py`, `tests/` | Dispatches tools with timeouts | Low | Keep shim at `tools/calling_layer/` |
| `services/action_executor.py` | EXECUTOR | `execution/` | `execution/action_executor.py` | `ActionExecutor`, `ActionExecutionResult` | `services/assistant_manager.py`, `core/orchestrator.py`, `tests/` | Dispatches actions, handles permissions | High | Keep shim at `services/action_executor.py` |

---

## Domain Architecture Deep-Dives

### 1. Spotify Domain
- **Workflow (`workflows/spotify/workflow.py`)**:
  - `SpotifyWorkflowStateMachine`: Tracks states (`INIT`, `LAUNCHING_APP`, `VERIFYING_UI_READY`, `SEARCHING_TRACK`, `TRIGGERING_PLAYBACK`, `VERIFYING_PLAYBACK`, `COMPLETED`, `FAILED`).
- **Capability (`capabilities/spotify/capability.py`)**:
  - Registered in `CapabilityRegistry` under application `"spotify"`. Actions: `open`, `verify_ready`, `search` (`spotify.search`), `play` (`spotify.play`), `pause`, `resume`, `verify_playback`.
- **Tool & Adapter (`execution/adapters/spotify.py`)**:
  - `SpotifySearchTool` (idempotent, safe-write)
  - `SpotifyPlayTool` (idempotent, safe-write)
- **Driver (`execution/drivers/spotify/`)**:
  - `SpotifyAutomation` (Win32 process launch, focus, media key control) and `spotify:search:` protocol URL handler.
- **Verification (`execution/verification/spotify.py`)**:
  - `verify_spotify_playback()`: Uses `core.desktop_context_manager.get_spotify_song()` window enumeration on class `Chrome_WidgetWin_1` to confirm active song title matches expected search query.

### 2. WhatsApp Domain
- **Workflow (`workflows/whatsapp/workflow.py`)**:
  - `WhatsAppWorkflowStateMachine`: Tracks states (`INIT`, `RESOLVING_CONTACT`, `WAITING_FOR_CONTACT`, `COMPOSING_MESSAGE`, `WAITING_FOR_MESSAGE`, `WAITING_CONFIRMATION`, `EXECUTING_SEND`, `VERIFYING_DELIVERY`, `COMPLETED`, `FAILED`, `CANCELLED`).
  - Subordinate `LangGraphWhatsAppWorkflow`: StateGraph checkpointed node execution for complex resume flows.
- **Capability (`capabilities/whatsapp/capability.py`)**:
  - Registered in `CapabilityRegistry` under application `"whatsapp"`. Actions: `open`, `resolve_contact` (`whatsapp.search_contact`), `compose_message`, `request_confirmation` (requires confirmation), `send_message` (`whatsapp.send_message`), `verify_delivery`.
- **Tool & Adapter (`execution/adapters/whatsapp.py`)**:
  - `WhatsAppSearchContactTool`
  - `WhatsAppSendMessageTool` (enforces group confirmation guard, calls `WhatsAppAutomation`)
- **Driver (`execution/drivers/whatsapp/`)**:
  - `WhatsAppAutomation` (90KB UIA driver controlling WhatsApp Desktop UI, search bar, contact items, chat history, send button).
  - `WhatsAppContactResolver` (Fuzzy recipient resolution with E.164 verification checks).
  - `ContactDB` (SQLite verification storage in `database/contacts.db`).
- **Verification (`execution/verification/whatsapp.py`)**:
  - Delivery verification: inspects chat message delivery checkmarks (`VERIFIED` vs `PENDING` vs `FAILED`).

### 3. Browser Domain
- **Workflow (`workflows/browser/workflow.py`)**:
  - `BrowserSearchWorkflowStateMachine`: Tracks states (`INIT`, `ENSURING_BROWSER_READY`, `NAVIGATING_QUERY`, `VERIFYING_NAVIGATION`, `COMPLETED`, `FAILED`).
- **Capability (`capabilities/browser/capability.py`)**:
  - Registered in `CapabilityRegistry` under application `"chrome"` / `"browser"`. Actions: `open` (`browser.open`), `search` (`browser.search`), `navigate`, `extract_result`, `close`.
  - Website capabilities: `AbhiBus`, `BookMyShow`, `PrimeVideo`, `YouTube`, `RedBus`, `Hotstar`, `GenericSearch`.
- **Tool & Adapter (`execution/adapters/browser.py`)**:
  - `BrowserOpenTool`
  - `BrowserSearchTool`
- **Driver (`execution/drivers/browser/`)**:
  - Primary runtime coordinator: `BrowserAutomationController`.
  - Concrete drivers: `ChromeController` (Win32 window focus & tab control) and `BrowserController` (Playwright CDP session on port 9222).
- **Verification (`execution/verification/browser.py`)**:
  - `BrowserVerifier`: Validates URL patterns, navigation complete events, and expected DOM/document state.

### 4. Desktop & Filesystem Domain
- **Strategy Router (`execution/drivers/desktop/router.py`)**:
  - `DesktopAutomationRouter`: Priority-based strategy selector (Native Specialized Capability → UIA Automation → Win32 API → Vision Fallback).
- **Drivers**:
  - `NativeCapabilities`: Handles app-specific Win32 shell execution (`actions/app_actions.py`).
  - `UIACapability`: Windows UIAutomation client tree traversal.
  - `WindowController`, `KeyboardController`, `MouseController`: Win32/ctypes window and input dispatch.
  - `FileTools`: Python `pathlib` filesystem operations with safe boundary enforcement.

### 5. Cross-App Workflows (`workflows/cross_app/`)
- **Compilation Engine (`workflows/base/compiler.py`)**:
  - `WorkflowCompiler`: Validates multi-step DAGs (e.g. Browser search → WhatsApp message send).
  - Data Binding: `DataBinding(source_step_id, output_field, target_input_name)`.
  - Guarantees: Zero side-effects during compilation; preserves confirmation invariants on sensitive steps; verifies all inputs satisfy capability schemas before execution.

---

## Overlapping / Duplicate Implementations & Resolution Plan

1. **Browser Driver Overlap**:
   - `services/browser/browser_automation_controller.py` vs `browser/browser_controller.py`.
   - *Resolution*: Establish `execution/drivers/browser/` where `BrowserAutomationController` acts as high-level application driver and delegates to `BrowserController` (Playwright CDP) or `ChromeController` (Win32) without duplicate public APIs.
2. **WhatsApp State Machine Overlap**:
   - `WhatsAppWorkflowStateMachine` in `core/workflow_state_machine.py` vs `LangGraphWhatsAppWorkflow` in `core/langgraph_workflow.py`.
   - *Resolution*: Consolidate both under `workflows/whatsapp/`. `WhatsAppWorkflowStateMachine` remains the lightweight deterministic state machine; `LangGraphWhatsAppWorkflow` is imported when checkpointed resumption is specifically requested.
3. **Spotify Playback Verification Overlap**:
   - `tools/adapters/spotify.py` verifies playback via `get_spotify_song()`; `SpotifyWorkflowStateMachine` verifies playback via `verify_playback()`.
   - *Resolution*: Factor out `verify_spotify_playback()` into `execution/verification/spotify.py` used by both tool adapter and workflow verifier.
4. **DesktopAutomationRouter vs Orchestrator**:
   - `DesktopAutomationRouter` must never act as a global decision authority.
   - *Resolution*: Formally place `DesktopAutomationRouter` inside `execution/drivers/desktop/` as an execution strategy selector subordinate to `ActionExecutor`.

---

## Dependency Direction & Boundaries

```
[ Pipelines (Voice/Text/UI) ]
             ↓
[ Orchestration (Orchestrator) ]
             ↓
[ Task Context (TaskContext, Slot Ownership) ]
             ↓
[ Workflows (Spotify, WhatsApp, Browser, Cross-App) ]
             ↓
[ Capabilities (Declarative Schemas, Permissions) ]
             ↓
[ Execution (ToolCallingLayer, Tools, Adapters) ]
             ↓
[ Drivers (Win32, UIA, Playwright CDP, Filesystem) ]
             ↓
[ Verification (Real-World Effect Check) ]
             ↓
[ Contracts (ActionResult, WorkflowOutcome, Identity) ]
```

### Strict Anti-Patterns Prohibited During Migration:
- Workflows MUST NOT import Drivers directly.
- Capabilities MUST NOT import UI automation libraries (`pywinauto`, `ctypes`, `pyautogui`, `playwright`).
- Drivers MUST NOT import Orchestrator or TaskScheduler.
- Drivers MUST NOT invoke LLMs.
- Tools MUST NOT become workflows.
- Verification MUST NOT confuse process launch with task completion.

---

## Phased Subphase Execution Plan (E1 to E13)

- **E1**: Create target directory scaffolding with `__init__.py` files and compatibility re-exports.
- **E2**: Migrate workflow contracts (`workflows/base/state_machine.py`, `workflows/base/compiler.py`, `workflows/base/outcome.py`).
- **E3**: Migrate Spotify workflow, capability, adapter, driver, and playback verification.
- **E4**: Migrate WhatsApp workflow, capability, adapter, UIA driver, and delivery verification.
- **E5**: Migrate Browser workflow, capability, adapter, CDP/Chrome driver, and navigation verification.
- **E6**: Migrate Desktop automation strategy router, native capabilities, UIA capability, and window drivers.
- **E7**: Canonical capability → tool → adapter → driver dependency enforcement.
- **E8**: Cross-app workflow compilation & data binding preservation.
- **E9**: Verification layer consolidation (`execution/verification/`).
- **E10**: Comprehensive backward-compatibility shim validation for existing imports.
- **E11**: Full repository import audit & circular dependency check.
- **E12**: Live runtime scenario validations.
- **E13**: Full test regression across Phase A, B, C, D, and E test suites.
