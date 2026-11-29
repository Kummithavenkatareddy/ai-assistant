# SAM Phase 9R-C2 — Legacy Authority Retirement Matrix

**Phase:** `9R-C2` (Controlled Legacy Authority Retirement, Duplicate Implementation Removal & Canonical Runtime Preservation)  
**Repository:** `c:\Users\kvred\projects\ai-assistant` (Branch: `agents-hardening`)

## 1. Execution & Orchestration Authorities Retired (Deleted)

| Legacy File / Symbol | Authority Type | Wave | Canonical Replacement | Disposition |
|---|---|---|---|---|
| `core/workflow_context.py` | Legacy workflow state container | `9R-C2.1` | `core/session/context.py`, `contracts/task_state.py` | **Deleted** (93 LOC) |
| `core/workflow_engine.py` | Legacy workflow execution loop | `9R-C2.1` | `core/orchestrator.py` + `core/scheduler/scheduler.py` | **Deleted** (383 LOC) |
| `core/workflow_planner.py` | Legacy linear plan generator | `9R-C2.1` | `execution/agents/planner_agent.py` + `core/planner/planner.py` | **Deleted** (284 LOC) |
| `core/intent_router.py` | Obsolete intent classifier | `9R-C2.1` | `execution/agents/main_agent.py` + `core/interaction/router.py` | **Deleted** (45 LOC) |
| `workflows/whatsapp/langgraph_workflow.py` | Legacy LangGraph WhatsApp prototype | `9R-C2.1` | `workflows/whatsapp/workflow.py` + `execution/adapters/whatsapp.py` | **Deleted** (425 LOC) |
| `services/action_executor.py` | Legacy tool dispatch shim (`ActionExecutor`) | `9R-C2.1` | `execution/tools/calling_layer.py` (`ToolCallingLayer`) | **Deleted** (1,119 LOC) |
| `infrastructure/__init__.py` | Empty legacy infra shim directory | `9R-C2.1` | Canonical `core/`, `persistence/`, `providers/` | **Deleted** (5 LOC) |
| `core/harness/__init__.py`, `core/harness/harness.py` | Obsolete `SamHarness` execution harness | `9R-C2.2` | `core/agent_harness.py` (`AgentHarness`) | **Deleted** (315 LOC) |
| `core/llm_router.py` | Duplicate LLM routing layer | `9R-C2.2` | `providers/llm/gateway.py` + `execution/agents/main_agent.py` | **Deleted** (416 LOC) |
| `core/coordinator/` (`__init__.py`, `coordinator.py`, `interfaces.py`, `results.py`, `router.py`) | Competing coordinator & result layer | `9R-C2.2` | `core/orchestrator.py` + `core/unified_input_pipeline.py` | **Deleted** (679 LOC) |
| `core/integration/` (`__init__.py`, `runtime.py`, `production_adapter.py`, `controlled_adapters.py`) | Legacy integration adapter bridge | `9R-C2.2` | Direct `ToolCallingLayer` + `DeterministicScheduler` | **Deleted** (965 LOC) |
| `core/executive_agent.py` | Obsolete `ExecutiveAgent` runtime loop | `9R-C2.3` | `Orchestrator` + `PydanticAIExecutionAgent` + `AgentHarness` | **Deleted** (3,317 LOC) |
| `core/task_scheduler.py` | Obsolete `TaskScheduler` & `AuthoritativeResourceLock` | `9R-C2.3` | `core/scheduler/scheduler.py` (`DeterministicScheduler`) + `core/resources/resource_manager.py` | **Deleted** (1,931 LOC) |
| `core/fast_router.py` | Obsolete regex fast router | `9R-C2.3` | `orchestration/fast_path/` + `core/interaction/router.py` (`normalize_addressing` extracted) | **Deleted** (633 LOC) |
| `core/multi_level_decision_router.py` | Competing multi-level router & `DeterministicDecisionHead` | `9R-C2.3` | `core/task_ownership_resolver.py` + `contracts/decision_routing.py` + `security/log_redaction.py` (`sanitize_prompt` extracted) | **Deleted** (1,350 LOC) |
| `core/orchestrator.py:process_turn()` | Dormant legacy synchronous turn entrypoint | `9R-C2.3` | `UnifiedInputPipeline` -> `Orchestrator.submit_task()` | **Stripped** (519 LOC removed) |

## 2. Production Callers Decoupled (Preserved Active)

| Active Module | Legacy Reference Removed | Canonical Replacement Used |
|---|---|---|
| `core/orchestrator.py` | `create_workflow()`, `_get_harness()`, `from core.fast_router import ...`, `process_turn()` | `core/interaction/router.normalize_addressing`, `_classify_command_signal()`, `submit_task()` |
| `core/agent_pool.py` | Deferred `from core.task_scheduler import TaskStatus` imports in `AgentWorker` | Top-level `from core.task_graph.states import TaskStatus` |
| `core/confirmation_manager.py` | `core.executive_agent.get_executive_agent` calls in `resolve_confirmation()` | Canonical `ApprovalManager`, `ConfirmationManager`, and `PendingInteractionManager` state updates |
| `core/conversation_manager.py` | `core.fast_router.fast_classify_intent` fallback in `_match_fast_path_action()` | `APP_DISPLAY_NAMES` & `format_app_display_name` canonicalized in `core/conversation_manager.py` |
| `core/conversation_task_router.py` | `fast_classify_intent`, `get_multi_level_decision_router`, `sanitize_prompt` | `parse_whatsapp_intent`, `RuleEngine`, `Layer1IntentRouter`, `security.log_redaction.sanitize_prompt` |
| `providers/llm/gemini_client.py` | `from core.workflow_context import format_...` | `core/context/manager.py` (`format_conversation_context_for_prompt`, `format_working_memory_context_for_prompt`) |
| `services/assistant_manager.py` | `ActionExecutor` import/attr/`execute_last_intent()` & `llm_router` ref | Removed dead legacy bridge |

## 3. Items Explicitly Retained or Deferred (`REVIEW_REQUIRED` -> `9R-C4` / `9R-C7`)

| Module | Decision in `9R-C2` | Rationale / Blockers | Target Batch |
|---|---|---|---|
| `core/agent_pool.py` | **Retained Active** | Powers `Orchestrator.get_agents_panel_state()` (`server/router.py`), decoupled cleanly onto `core.task_graph.states.TaskStatus`. | `9R-C4` review |
| `core/conversation_task_router.py` | **Retained Decoupled (`REVIEW_REQUIRED`)** | Actively tested across arbitration/routing suites (`test_conversation_task_arbitration.py`, `test_conversation_task_router.py`) and decoupled from `core.fast_router` & `core.multi_level_decision_router`. | `9R-C4` |
| `core/planner/task_graph_planner.py` | **Retained Decoupled (`REVIEW_REQUIRED`)** | Zero legacy AST edges; referenced directly by active planning tests. | `9R-C4` |
| `core/goal.py` | **Retained Utility** | Used as data container (`Goal`, `GoalResult`, `GoalStatus`) by `tests/architecture/test_spotify_driver_boundary.py` and response helpers; not on `9R-C2` deletion register. | `9R-C4` |
| `core/agent_harness.py`, `core/scheduler/scheduler.py`, `core/events.py`, `core/workflow_state_machine.py` | **Explicitly Preserved Canonical** | Required canonical production runtime authorities. | Permanent / Target Layout |
