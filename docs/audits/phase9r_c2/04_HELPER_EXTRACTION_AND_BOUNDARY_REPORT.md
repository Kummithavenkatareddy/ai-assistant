# SAM Phase 9R-C2 — Shared Helper Extraction & Boundary Preservation Report

## 1. Purpose

Before deleting `core/workflow_context.py`, `core/harness/harness.py`, `core/llm_router.py`, `core/fast_router.py`, and `core/multi_level_decision_router.py`, all still-active utility symbols were audited in source and relocated into canonical domain modules so zero live callers broke and no architectural boundary (`security/`, `contracts/`, `core/`, `providers/`) was violated.

## 2. Extracted Helpers

| Symbol(s) | Original Location (Retired) | Canonical Destination | Consumer(s) Verified |
|---|---|---|---|
| `format_conversation_context_for_prompt`, `format_working_memory_context_for_prompt` | `core/workflow_context.py` (`9R-C2.1` / `9R-C2.2`) | `core/context/manager.py` | `providers/llm/gemini_client.py` |
| `APP_DISPLAY_NAMES`, `format_app_display_name` | `core/harness/harness.py` (`9R-C2.2`) | `core/conversation_manager.py` | `core/conversation_manager.py`, `core/orchestrator.py` |
| `FAST_ACTION_PATTERNS` | `core/llm_router.py` (`9R-C2.2`) | `core/planner/planner.py` | `core/planner/planner.py`, deterministic planner tests |
| `normalize_addressing` | `core/fast_router.py` (`9R-C2.3`) | `core/interaction/router.py` | `core/orchestrator.py` (`is_new_command`, `decompose_compound_command`) |
| `sanitize_prompt` | `core/multi_level_decision_router.py` (`9R-C2.3`) | `security/log_redaction.py` (`__all__`) | `core/conversation_task_router.py`, `tests/architecture/test_multi_level_decision_routing.py` |

## 3. Architectural Boundary Verification

- `security/log_redaction.py` remains pure stdlib/regex redaction (`test_security_boundary_purity_ast` passes).
- `contracts/` remains free of top-level runtime imports (`test_dependency_direction_contracts_are_runtime_neutral` passes).
- `providers/` remains decoupled from `orchestration/` and `workflows/` (`test_dependency_direction_providers_do_not_import_orchestration` passes).
- `core/orchestrator.py` replaced its module-level `fast_classify_intent` usage inside `is_new_command()` and `decompose_compound_command()` with an internal `_classify_command_signal()` helper built solely on canonical components (`orchestration.fast_path.whatsapp_parser.parse_whatsapp_intent`, `orchestration.fast_path.rule_engine.RuleEngine`, `core.interaction.router.get_layer1_intent_router`).
- `core/agent_pool.py` uses `core.task_graph.states.TaskStatus` (`getattr(TaskStatus, "ASSIGNED", TaskStatus.EXECUTING)`), removing 4 deferred legacy imports from `AgentWorker`.
- `core/confirmation_manager.py` preserves `ApprovalManager`, `ConfirmationManager`, and `PendingInteractionManager` state synchronization inside `resolve_confirmation()` without importing `core.executive_agent`.
