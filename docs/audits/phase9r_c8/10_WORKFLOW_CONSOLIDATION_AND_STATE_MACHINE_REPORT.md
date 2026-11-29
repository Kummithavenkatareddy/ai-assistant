# Workflow Consolidation & State Machine Alignment Report (`9R-C8`)

**Phase:** `9R-C8`

---

## 1. Application Workflows Moved Into Modular Capabilities

Domain-specific workflow state machines were moved alongside their owning application tools, drivers, and verifiers inside `capabilities/`:

| Domain | Canonical Workflow Path | Compatibility Shim (Retained Until `9R-C9`) |
|---|---|---|
| Browser | [`capabilities/browser/workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/workflow.py) (`BrowserSearchWorkflowStateMachine`) | [`workflows/browser/workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/workflows/browser/workflow.py) |
| Spotify | [`capabilities/spotify/workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/spotify/workflow.py) | [`workflows/spotify/workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/workflows/spotify/workflow.py) |
| WhatsApp | [`capabilities/whatsapp/workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/workflow.py) | [`workflows/whatsapp/workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/workflows/whatsapp/workflow.py) |

Legacy `BrowserTaskPlanner` was likewise consolidated from `orchestration/planning/browser_planner.py` into [`capabilities/browser/task_planner.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_planner.py) while retaining `orchestration/planning/browser_planner.py` as a direct alias shim.

---

## 2. Base Workflow State Machine Ownership & Cycle Break

- [`core/workflow_state_machine.py`](file:///c:/Users/kvred/projects/ai-assistant/core/workflow_state_machine.py) was converted into a zero-logic compatibility shim redirecting to [`workflows/base/state_machine.py`](file:///c:/Users/kvred/projects/ai-assistant/workflows/base/state_machine.py).
- Removing duplicate/circular state machine imports across `core/`, `workflows/`, and domain drivers broke the `workflow_state_machine` cycle cleanly while keeping all existing `workflows.*` and `core.workflow_state_machine` imports working transparently during Phase `9R-C8`.

---

## 3. Verification Summary

- `BrowserSearchWorkflowStateMachine(query="test")` starts in `LAUNCHING_BROWSER` and preserves full state transition contracts (Probe Scenario `56`).
- `BrowserTaskPlanner().plan_task("show me buses from bangalore to hyderabad tomorrow in abhibus")` resolves cleanly to `workflow="bus_search"` through both canonical and shimmed imports (`test_compatibility_shims_preserve_canonical_identities` & Probe Scenario `56`).
