# SAM Phase 9R-C2R — Routing, Scheduler & Timeout Lifecycle Remediation Report

**Scope:** Work Package `WP4`

---

## 1. Defects Identified in `9R-C2`

1. **MainAgent Informational Mid-Task Queries:** Inputs like `"While that's running, explain what a deadlock is."` fell through Layer-1 deterministic patterns in [main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/execution/agents/main_agent.py) and triggered duplicate/extra LLM calls.
2. **UnifiedInputPipeline Telemetry Without Import Cycles:** Tests inspecting `UnifiedInputPipeline._last_routing_decision` and session routing records failed because `UnifiedInputPipeline` lacked thread-safe session-scoped routing telemetry after legacy router decoupling, and `ACTIONABLE_TASK` dropped `active_task_id` from `OrchestrationRequest.metadata`. Importing `core/conversation_task_router.py` directly would have grown the 105-module giant SCC.
3. **PendingInteractionResolver Session Binding:** `PendingInteractionResolver.resolve(...)` ignored `session_context.session_id` when invoked with default `session_id="default_session"`.
4. **Scheduler `OUTCOME_UNKNOWN` Finality & Telemetry Bridge:** `DeterministicScheduler._check_graph_completion` (`_emit_event` & graph status assignment) marked graphs `"COMPLETED"` when tasks ended in `TaskStatus.OUTCOME_UNKNOWN` without failures, and omitted `AGENT_STATE` bridge events on worker status changes.
5. **Orchestrator Finalization & Tool Aliasing:** `Orchestrator._finalize_parent` did not attach `verified_artifacts` to `FinalTaskResult` or aggregate verified step summaries into `response_text`; `ToolRegistry.ALIAS_MAP` missed `"perform_web_task"`.
6. **Timeout Test Contract Drift:** `tests/architecture/test_g6_waiting_for_user_timeout.py::test_14` asserted `"USER_RESPONSE_EXPIRED"` instead of canonical `"EXPIRED"` returned by `DeadlineManager.check_waiting_lifecycle` and expected scalar instead of `(bool, str)` from `handle_user_response_timeout`.

---

## 2. Remediations Implemented

| Module | Remediation |
|---|---|
| [main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/execution/agents/main_agent.py) | Added informational chat pattern (`while that's running, ...`) to `_INFORMATIONAL_CHAT_PATTERNS` so chat queries remain single-turn `CHAT` during active background tasks. |
| [unified_input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/core/unified_input_pipeline.py) | Added thread-safe `PipelineRoutingRecord`, session-scoped `self._session_routing_decisions`, `get_last_routing_decision(session_id=None)`, and `_record_routing_decision(...)` updating `_last_routing_decision` and `metadata["conversation_task_routing"]` without importing `conversation_task_router.py`; preserved `active_task_id` on `OrchestrationRequest.metadata`. |
| [pending_interaction_resolver.py](file:///c:/Users/kvred/projects/ai-assistant/core/interaction/pending_interaction_resolver.py) | Inherited `session_context.session_id` when `session_id == "default_session"`. |
| [scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/core/scheduler/scheduler.py) | Set `g_res.status = "OUTCOME_UNKNOWN"` whenever any graph task ends in `TaskStatus.OUTCOME_UNKNOWN`; bridged `AGENT_STATE` events in `_emit_event`. |
| [orchestration.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/orchestration.py) & [orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/core/orchestrator.py) | Added `verified_artifacts` to `FinalTaskResult`, collected verified step artifacts (including `"structured_bus_results"`) & verified step summaries in `_finalize_parent`, included `"tasks_completed"` in `execute_task_graph`, and updated remaining stale docstring/default references from retired modules to canonical ones. |
| [registry.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/registry.py) | Added `"perform_web_task": "browser.perform_web_task"` to `ALIAS_MAP`. |
| [test_g6_waiting_for_user_timeout.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_g6_waiting_for_user_timeout.py) | Aligned `test_14` with canonical `"EXPIRED"` return and `(ok, status)` tuple unpacking. |
