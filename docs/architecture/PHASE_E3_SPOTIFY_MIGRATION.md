# Phase E3 — Spotify Physical Migration

## 1. Executive Summary

Phase E3 physically migrates the Spotify subsystem into the layered architecture established in Phase E1 and utilizes the canonical contracts consolidated in Phase E2.

The migration uses the **Strangler Fig Pattern**:
- Concrete low-level automation lives authoritatively in [`execution/drivers/spotify/driver.py`](file:///C:/Users/kvred/projects/ai-assistant/execution/drivers/spotify/driver.py).
- Readiness and playback verification live authoritatively in [`execution/verification/spotify.py`](file:///C:/Users/kvred/projects/ai-assistant/execution/verification/spotify.py).
- Tool execution adapters live authoritatively in [`execution/adapters/spotify.py`](file:///C:/Users/kvred/projects/ai-assistant/execution/adapters/spotify.py).
- Declarative application capability specification lives in [`capabilities/spotify/capability.py`](file:///C:/Users/kvred/projects/ai-assistant/capabilities/spotify/capability.py).
- State-machine workflow lives authoritatively in [`workflows/spotify/workflow.py`](file:///C:/Users/kvred/projects/ai-assistant/workflows/spotify/workflow.py).
- All former locations ([`core/workflow_state_machine.py`](file:///C:/Users/kvred/projects/ai-assistant/core/workflow_state_machine.py), [`tools/adapters/spotify.py`](file:///C:/Users/kvred/projects/ai-assistant/tools/adapters/spotify.py), [`actions/app_actions.py`](file:///C:/Users/kvred/projects/ai-assistant/actions/app_actions.py), [`core/desktop_context_manager.py`](file:///C:/Users/kvred/projects/ai-assistant/core/desktop_context_manager.py), [`services/action_executor.py`](file:///C:/Users/kvred/projects/ai-assistant/services/action_executor.py)) have been transformed into thin compatibility shims or delegates.

---

## 2. Source Modules Inspected & Migration Mapping

| Architectural Layer | Target Canonical Module | Migrated Symbol(s) | Legacy Source & Shim Status |
|---|---|---|---|
| **Driver** | [`execution/drivers/spotify/driver.py`](file:///C:/Users/kvred/projects/ai-assistant/execution/drivers/spotify/driver.py) | `SpotifyDriver` (window enum, protocol URI, UIA play button, keyboard search) | Consolidated from `actions/app_actions.py`, `services/action_executor.py`, and `tools/adapters/spotify.py` |
| **Verification** | [`execution/verification/spotify.py`](file:///C:/Users/kvred/projects/ai-assistant/execution/verification/spotify.py) | `verify_spotify_readiness`, `verify_spotify_playback`, `get_spotify_song` | `actions/app_actions.py` and `core/desktop_context_manager.py` delegate to this |
| **Adapter** | [`execution/adapters/spotify.py`](file:///C:/Users/kvred/projects/ai-assistant/execution/adapters/spotify.py) | `SpotifySearchTool`, `SpotifyPlayTool` | `tools/adapters/spotify.py` is now a thin re-export shim |
| **Capability** | [`capabilities/spotify/capability.py`](file:///C:/Users/kvred/projects/ai-assistant/capabilities/spotify/capability.py) | `get_spotify_capability()` | `core/capability_registry.py` delegates to this |
| **Workflow** | [`workflows/spotify/workflow.py`](file:///C:/Users/kvred/projects/ai-assistant/workflows/spotify/workflow.py) | `SpotifyWorkflowStateMachine` | `core/workflow_state_machine.py` re-exports via module `__getattr__` |

---

## 3. Preservation of Invariants & Authorities

1. **Zero Duplicate Schedulers or Routers**:
   - [`core/orchestrator.py`](file:///C:/Users/kvred/projects/ai-assistant/core/orchestrator.py) remains the sole global routing and task ownership authority.
   - [`core/task_scheduler.py`](file:///C:/Users/kvred/projects/ai-assistant/core/task_scheduler.py) remains the sole scheduling authority.
2. **Canonical Contracts Used**:
   - Tools return [`contracts/action_result.py`](file:///C:/Users/kvred/projects/ai-assistant/contracts/action_result.py) (`ActionResult`).
   - Tools inherit from [`contracts/tool.py`](file:///C:/Users/kvred/projects/ai-assistant/contracts/tool.py) (`BaseTool`).
   - Tools use [`contracts/schemas.py`](file:///C:/Users/kvred/projects/ai-assistant/contracts/schemas.py) (`ToolSchema`, `PermissionLevel`, etc.).
3. **Verification Invariant**:
   - `Spotify process launched != Spotify application ready != requested playback verified`.
   - Readiness requires responsive non-hung window dimensions (`verify_spotify_readiness`).
   - Playback requires song title detection with salience word matching (`verify_spotify_playback`).
4. **Execution Path Convergence**:
   - `ActionExecutor._get_spotify_hwnd` and `ActionExecutor._focus_spotify_window` delegate to `SpotifyDriver`.
   - `app_actions.verify_spotify_readiness` delegates to `execution.verification.spotify.verify_spotify_readiness`.
   - `desktop_context_manager.get_spotify_song` delegates to `execution.verification.spotify.get_spotify_song`.

---

## 4. Import Identity Checks

Verified in a fresh Python interpreter that both legacy and target paths resolve to the exact same class instances:

```python
# Workflow
from workflows.spotify.workflow import SpotifyWorkflowStateMachine as CanonWf
from core.workflow_state_machine import SpotifyWorkflowStateMachine as LegacyWf
assert CanonWf is LegacyWf  # True

# Adapters
from execution.adapters.spotify import SpotifySearchTool as CanonST, SpotifyPlayTool as CanonPT
from tools.adapters.spotify import SpotifySearchTool as LegacyST, SpotifyPlayTool as LegacyPT
assert CanonST is LegacyST  # True
assert CanonPT is LegacyPT  # True
```

---

## 5. Dependency Rules

```
workflows/spotify/ -> contracts/, core.workflow_state_machine (temporary until workflows/base/)
capabilities/spotify/ -> core.capability_registry (temporary until capabilities base)
execution/adapters/spotify -> contracts/, execution/drivers/spotify/, execution/verification/
execution/drivers/spotify/ -> standard library, win32gui, ctypes, psutil, pyautogui
execution/verification/spotify -> execution/drivers/spotify/
```
No circular dependencies exist between any of the layers.
