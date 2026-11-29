# Routing, Session Telemetry & Goal Contract Consolidation Report

**Phase:** 9R-C4 (Wave `9R-C4.5`)

---

## 1. Authoritative Routing Path & `conversation_task_router.py` Decoupling

- **Production Ingress Path:** [core/unified_input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/core/unified_input_pipeline.py) -> [agents/main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py) (`MainAgent`) -> [orchestration/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/orchestrator.py).
- **Decoupling Audit:** Whole-repository search across production directories confirms **0 production imports** of `core/conversation_task_router.py`. Only legacy test suites (`12` test files and `1` smoke script) import `core/conversation_task_router.py`. Per Section 55 retention rules, it remains quarantined from production runtime pending `9R-C9` test retirement.
- **Session Telemetry & Cleanup:** `UnifiedInputPipeline` tracks thread-safe, bounded (`<= 1000` entries) session-scoped `PipelineRoutingRecord` entries and exposes `clear_session_routing(session_id)` for session teardown without cross-session leakage.

---

## 2. `core/goal.py` Consolidation & Retirement

- Audited whole repository: only `core/proactive_engine.py` (unused `GoalStatus` import) and [tests/architecture/test_spotify_driver_boundary.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_spotify_driver_boundary.py) imported `core.goal`.
- Created runtime-neutral [contracts/goal.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/goal.py) (`GoalStatus`, `GoalResult` — stdlib `dataclasses`, `enum`, `typing` only).
- Created [orchestration/goal.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/goal.py) (`Goal`, `ExecutionContext`).
- Removed unused import from [core/proactive_engine.py](file:///c:/Users/kvred/projects/ai-assistant/core/proactive_engine.py), updated `test_spotify_driver_boundary.py`, and deleted `core/goal.py`.

---

## 3. Verification

- [tests/security/test_phase9r_c4_trusted_lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_phase9r_c4_trusted_lifecycle.py) verifies multi-session `PipelineRoutingRecord` isolation (`sess_A` vs `sess_B`), `clear_session_routing()`, and `contracts.goal` / `orchestration.goal`.
- Guarded Probe Scenarios 7–10 confirm live `MainAgent` triage, multi-session isolation, cleanup, and zero import of `core.conversation_task_router` during production turns.
