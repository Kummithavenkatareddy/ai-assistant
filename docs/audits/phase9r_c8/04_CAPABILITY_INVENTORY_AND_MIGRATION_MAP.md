# Phase 9R-C8 Capability Inventory & Module Migration Map

**Phase:** `9R-C8`
**Canonical Capabilities Package:** `capabilities/` (**127** `.py` files total across **9** application domains + registry + package root)
**Compatibility Shims Retained Until `9R-C9`:** **73** shim modules (direct `sys.modules[__name__] = _TARGET` aliases + lazy `__getattr__` package shims)

---

## 1. Domain Package File Inventory (`capabilities/`)

| Subpackage / Module | `.py` Files | Canonical Responsibilities |
|---|---|---|
| `capabilities/__init__.py` | 1 | Package root |
| `capabilities/registry.py` | 1 | Canonical `CapabilityRegistry` (decoupled from capability contract dataclasses in `contracts/capability.py`) |
| `capabilities/browser/` | 66 | Browser tools (`tools.py`), capability spec (`capability.py`), drivers & Chrome CDP/process/profile/session/window (`drivers/**`), search & website adapters (`search/**`, `adapters/**`), generic engine (`generic/**`), task manager/planner (`task_manager.py`, `task_planner.py`), DOM/observation/decision/verification (`verification.py`, `verification_manager.py`, `observation_provider.py`, `decision_engine.py`, `workflow.py`, `result.py`, `date_normalizer.py`) |
| `capabilities/desktop/` | 18 | Desktop tools (`tools.py`), capability spec (`capability.py`), `DesktopAutomationRouter` & `AutomationRegistry` (`router.py`), `app_actions.py`, `engine.py`, `native.py`, `uia.py`, `vision.py`, `keyboard.py`, `mouse.py`, `window.py`, `queue.py`, `rollback.py`, `safety.py`, `validator.py`, `verification.py`, desktop whatsapp helper |
| `capabilities/whatsapp/` | 12 | WhatsApp tools (`tools.py`), capability spec (`capability.py`), driver & UI automation (`driver.py`), contact resolution & SQLite store (`contact_resolver.py`, `contacts_db.py`, `contact_index.py`), message formatting & sending (`message_formatter.py`, `sender.py`), isolated chat/delivery verification (`chat_verification.py`, `verification.py`), workflow (`workflow.py`) |
| `capabilities/spotify/` | 9 | Spotify tools (`tools.py`), capability spec (`capability.py`), driver & controller (`driver.py`, `controller.py`), matching & shortcuts (`matcher.py`, `shortcuts.py`), playback verification (`verification.py`), workflow (`workflow.py`) |
| `capabilities/filesystem/` | 6 | Filesystem tools (`tools.py`), capability spec (`capability.py`), path sanitizer (`path_sanitizer.py`), atomic safe writer (`safe_writer.py`), filesystem state verification (`verification.py`) |
| `capabilities/terminal/` | 5 | Terminal isolated capability (`capability.py`), command driver (`driver.py`), `TerminalExecuteTool` (`tools.py`), fail-closed `TerminalVerifier` (`verification.py`) |
| `capabilities/vscode/` | 3 | VS Code capability (`capability.py`) and tools (`VSCodeOpenWorkspaceTool`, `VSCodeGetStatusTool` in `tools.py`) |
| `capabilities/antigravity/` | 3 | Antigravity capability (`capability.py`) and tool (`AntigravityStatusTool` in `tools.py`) |
| `capabilities/utilities/` | 3 | Utilities capability (`capability.py`) and `WeatherQueryTool` (`weather.py`) |
| **Total** | **127** | |

---

## 2. Module & Symbol Migration Map (Legacy Shim -> Canonical Destination)

| Legacy Path (Shim Retained) | Canonical Path | Key Symbols |
|---|---|---|
| `core/capability_registry.py` | `capabilities/registry.py` & `contracts/capability.py` | `CapabilityRegistry`, `ApplicationCapability`, `CapabilityActionSpec`, `ApplicationRegistrationType`, `CONFIRMATION_TOKENS` |
| `execution/tools/builtins.py` | `bootstrap/capabilities.py` | `create_default_tool_registry`, `build_default_registry` (+ lazy legacy tool class exports) |
| `execution/adapters/browser.py` | `capabilities/browser/tools.py` | `GenericBrowserAutomationTool`, `BrowserOpenTool`, `BrowserSearchTool`, `BrowserBusSearchTool`, `BrowserExtractResultsTool`, `BrowserClickTool`, `BrowserTypeTool`, `BrowserSelectTool` |
| `execution/adapters/whatsapp.py` | `capabilities/whatsapp/tools.py` | `WhatsAppSearchContactTool`, `WhatsAppSendMessageTool`, `WhatsAppReadMessagesTool` |
| `execution/adapters/terminal.py` | `capabilities/terminal/tools.py` | `TerminalExecuteTool` |
| `execution/adapters/spotify.py` | `capabilities/spotify/tools.py` | `SpotifySearchTool`, `SpotifySelectResultTool`, `SpotifyPlayTool`, `SpotifyShortcutTool` |
| `execution/adapters/desktop.py` | `capabilities/desktop/tools.py` | `DesktopOpenAppTool`, `DesktopWindowControlTool`, `DesktopMediaControlTool` |
| `execution/adapters/files.py` | `capabilities/filesystem/tools.py` | `FileListTool`, `FileReadTool`, `FileWriteTool`, `FileCreateTool`, `FileMoveTool`, `FileDeleteTool` |
| `execution/adapters/safe_writer.py` | `capabilities/filesystem/safe_writer.py` | Atomic safe file writing utilities |
| `execution/adapters/vscode.py` | `capabilities/vscode/tools.py` | `VSCodeOpenWorkspaceTool`, `VSCodeGetStatusTool` |
| `execution/adapters/antigravity.py` | `capabilities/antigravity/tools.py` | `AntigravityStatusTool` |
| `execution/adapters/weather.py` | `capabilities/utilities/weather.py` | `WeatherQueryTool` |
| `execution/security/path_sanitizer.py` | `capabilities/filesystem/path_sanitizer.py` | `PathSanitizer`, `PathTraversalError`, `ForbiddenPathError` |
| `execution/drivers/desktop/terminal_actions.py` | `capabilities/terminal/driver.py` | `evaluate_risk`, `execute_command`, `kill_process_tree` |
| `execution/drivers/browser/*.py` & `chrome/*.py` | `capabilities/browser/drivers/**` | `ChromeController`, CDP/session/window/DOM/interaction/navigation managers |
| `execution/drivers/desktop/*.py` | `capabilities/desktop/*.py` | `DesktopAutomationRouter`, `AutomationRegistry`, UIA/Win32/Vision drivers |
| `execution/drivers/spotify/*.py` | `capabilities/spotify/*.py` | `SpotifyController`, `SpotifyDriver`, `SpotifyShortcutsManager`, matcher |
| `execution/drivers/whatsapp/*.py` | `capabilities/whatsapp/*.py` | `WhatsAppDriver`, `WhatsAppContactResolver`, `ContactDB`, sender |
| `execution/verification/{browser,browser_manager,desktop,filesystem,spotify,whatsapp}.py` | `capabilities/{browser,desktop,filesystem,spotify,whatsapp}/verification*.py` | Domain `BaseVerifier` implementations |
| `orchestration/planning/browser_planner.py` | `capabilities/browser/task_planner.py` | `BrowserTaskPlanner` |
| `workflows/browser/workflow.py` | `capabilities/browser/workflow.py` | `BrowserSearchWorkflowStateMachine` |
| `workflows/spotify/workflow.py` | `capabilities/spotify/workflow.py` | Spotify workflow state machine |
| `workflows/whatsapp/workflow.py` | `capabilities/whatsapp/workflow.py` | WhatsApp workflow state machine |
| `core/workflow_state_machine.py` | `workflows/base/state_machine.py` | Base workflow state machine (`WorkflowStateMachine` shim) |

---

## 3. Registered Canonical Tool Inventory (`29` Tools)

Verified from live [`bootstrap.capabilities.create_default_tool_registry(wire_global_defaults=False)`](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/capabilities.py):

- **WhatsApp (`3`):** `whatsapp.search_contact`, `whatsapp.send_message`, `whatsapp.read_messages`
- **Browser (`8`):** `browser.perform_web_task`, `browser.open`, `browser.search`, `browser.search_buses`, `browser.extract_results`, `browser.click`, `browser.type`, `browser.select`
- **Utilities (`1`):** `weather.query`
- **Terminal (`1`):** `terminal.execute`
- **Filesystem (`6`):** `files.list`, `files.read`, `files.write`, `files.create`, `files.move`, `files.delete`
- **Spotify (`4`):** `spotify.search`, `spotify.select_result`, `spotify.play`, `spotify.shortcut`
- **VS Code (`2`):** `vscode.open_workspace`, `vscode.get_status`
- **Antigravity (`1`):** `antigravity.status`
- **Desktop (`3`):** `desktop.open_app`, `desktop.window_control`, `desktop.media_control`
