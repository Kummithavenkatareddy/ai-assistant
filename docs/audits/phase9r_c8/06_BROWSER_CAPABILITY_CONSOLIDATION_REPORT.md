# Browser Capability Consolidation Report (`9R-C8`)

**Phase:** `9R-C8`
**Canonical Package:** `capabilities/browser/` (**66** `.py` files)

---

## 1. Structural Consolidation

All browser-specific tools, drivers, Chrome lifecycle controllers, DOM analyzers/overlays, generic search engines, website adapters, planning, verification, and workflow state machines were consolidated under `capabilities/browser/`:

- **Tool Adapters ([`capabilities/browser/tools.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/tools.py)):**
  - `browser.perform_web_task` (`GenericBrowserAutomationTool`)
  - `browser.open` (`BrowserOpenTool`)
  - `browser.search` (`BrowserSearchTool`)
  - `browser.search_buses` (`BrowserBusSearchTool`)
  - `browser.extract_results` (`BrowserExtractResultsTool`)
  - `browser.click` (`BrowserClickTool`)
  - `browser.type` (`BrowserTypeTool`)
  - `browser.select` (`BrowserSelectTool`)
- **Capability Contract ([`capabilities/browser/capability.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/capability.py)):** `get_browser_capability()` defining `chrome` (`open`, `search`, `navigate`, `extract_result`, `close`).
- **Drivers & Chrome Lifecycle (`capabilities/browser/drivers/` & `capabilities/browser/drivers/chrome/`):**
  Consolidated `automation_controller.py`, `automation_manager.py`, `chrome_cdp_manager.py`, `chrome_profile.py`, `chrome_session.py`, `chrome_window.py`, `controller.py`, `deduplication.py`, `dom_analyzer.py`, `dom_overlay.py`, `interaction_manager.py`, `navigation_manager.py`, `result_extractor.py`, and `chrome/{chrome_controller,chrome_navigation_controller,chrome_process_manager,chrome_profile_manager,chrome_state,chrome_window_manager}.py`.
- **Search, Planning, Verification & Workflow:**
  - Search adapters & controllers: `capabilities/browser/search/`, `capabilities/browser/adapters/`, `capabilities/browser/generic/`
  - Planning: [`capabilities/browser/task_planner.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_planner.py) (`BrowserTaskPlanner`, shimmed at `orchestration/planning/browser_planner.py`)
  - Workflow: [`capabilities/browser/workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/workflow.py) (`BrowserSearchWorkflowStateMachine`, shimmed at `workflows/browser/workflow.py`)
  - Verification & Results: [`capabilities/browser/verification.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/verification.py) (`BrowserVerifier`), `verification_manager.py`, `result.py` (`BrowserVerificationResult`), `date_normalizer.py`

---

## 2. Boundary & Dependency Fixes Applied

- **Removed Direct Speech Service Import:** Decoupled `capabilities/browser/drivers/controller.py` from `services.speech_service` via `register_browser_speech_provider`, wired in [`bootstrap/capabilities.py`](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/capabilities.py).
- **Removed Legacy Desktop Verifier Import:** Updated `capabilities/browser/verification.py` line 138 from `execution.verification.desktop` to canonical `capabilities.desktop.verification.verify_active_app`.
- **Shim Identity Preservation:** All moved browser modules keep direct alias or lazy package shims under `execution/drivers/browser/**`, `execution/adapters/browser.py`, `execution/verification/browser*.py`, `orchestration/planning/browser_planner.py`, and `workflows/browser/workflow.py` so existing `unittest.mock.patch` targets continue resolving identically.

---

## 3. Readiness for Flagship Browser Development

- Zero new autonomous browser features were added (strictly architectural consolidation per `9R-C8` scope).
- Browser observation (`observation_provider.py`), decision loop (`decision_engine.py`), task planner (`task_planner.py`), session ownership (`automation_session.py`, `session.py`), and Chrome CDP lifecycle now live under one cohesive module boundary ready for future flagship work without cross-layer scatter.
- Browser consolidation, planner (`bus_search`), workflow initial state (`LAUNCHING_BROWSER`), and verifier checks passed offline verification cleanly (Probe Scenario 56 & `test_phase9r_c8_capabilities.py`).
