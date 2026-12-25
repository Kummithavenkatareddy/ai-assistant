# 02 — Dynamic UI State Tracker Architecture

**Phase:** `P1-B`  
**Feature Flag:** `SAM_DYNAMIC_UI_STATE_TRACKER` (`is_dynamic_ui_state_tracker_enabled()` in [settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py), default `True`; set `0` for immediate rollback to P1-A behavior)  
**Authoritative Modules:** [browser.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/browser.py), [dynamic_ui_tracker.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/dynamic_ui_tracker.py), [context_builder.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/context_builder.py)

---

## 1. Architectural Preservation Principles

Phase P1-B extends SAM's existing four-agent + `BrowserTaskManager` architecture **without** introducing another LLM agent, a competing scheduler, or a monolithic website state machine:
- **Canonical Agent & Tool Stack Preserved:** `MainAgent -> Orchestrator -> PlannerAgent -> DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> BaseTool -> VerifierAgent`.
- **Authoritative Snapshot Ownership Preserved:** `AuthoritativeAriaSnapshotRegistry` in [playwright_aria_adapter.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/playwright_aria_adapter.py) remains the sole owner of Playwright `aria_snapshot(mode="ai")` epochs. `DynamicUIStateTracker` and async transition observers **never** invoke `page.aria_snapshot()`.
- **Contract-Layer Purity Preserved:** All P1-B contracts added to [browser.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/browser.py) (`ActionSafetyClass`, `InterruptionCategory`, `BrowserFailureCode`, `DynamicWidgetState`, `ActionExecutionPolicy`, `DynamicUIStateSnapshot`, plus `FieldLifecycleState.UNAVAILABLE_OR_ERROR`) use only Python `stdlib` types and deeply immutable `frozen=True` dataclasses with tuple collections (`widget_states: Tuple[DynamicWidgetState, ...]`). Verified cleanly by `test_architecture_rules.py`.

---

## 2. Scoped State Ownership & Epochs

Every `DynamicUIStateSnapshot` binds widget state strictly to live execution provenance:
- `browser_session_id`
- `tab_id`
- `frame_id` (`document_id`)
- `observation_id` & `observation_epoch`
- `safety_generation` (checked on every dispatch & transition poll slice)

Stale snapshots, cross-tab mismatches, or actions submitted across an emergency-stop/reset safety boundary fail closed rather than reusing stale widget assumptions.

---

## 3. Composable Per-Step Dataflow

```text
BrowserObservation (DOM + ARIA + attributes + epoch + safety_generation)
        │
        ▼
compute_semantic_form_state()          <-- Baseline slot lifecycle + upstream invalidation
        │
        ▼
DynamicUIStateTracker.evaluate()       <-- Calendar month/disabled check, generic comboboxes,
        │                                  empty/no-results UNAVAILABLE_OR_ERROR, InterruptionCategory
        ▼
BrowserContextBuilder.build_eligible_action_candidates()
        │                                  <-- Surfaces safe dismiss / REQUEST_USER / Next month /
        ▼                                      BLOCKED / active slot options cleanly
BrowserDecisionEngine -> BrowserActionValidator (Checks Safety, Epoch, Month/Date, Autocomplete Lock)
        │
        ▼
ToolCallingLayer -> GenericBrowserEngine / Playwright -> Interruptible wait_for_semantic_transition() -> BrowserVerifier
```
