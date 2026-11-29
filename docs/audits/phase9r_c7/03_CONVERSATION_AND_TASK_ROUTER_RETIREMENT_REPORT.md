# Conversation & Task Router Retirement Report (`9R-C7`)

## 1. Production Status of `core/conversation_task_router.py`

- **Production Callers:** `0` across all production packages (`agents/`, `bootstrap/`, `capabilities/`, `contracts/`, `events/`, `execution/`, `interaction/`, `memory/`, `orchestration/`, `persistence/`, `pipelines/`, `providers/`, `security/`, `server/`, `services/`, `tools/`, `workflows/`, `main.py`). Verified both via AST scan and Cumulative Scenario `35`.
- **Canonical Replacements:**
  - Intent triage & input ingestion: `interaction/input_pipeline.py:UnifiedInputPipeline` -> `agents/main_agent.py:MainAgent`
  - Pending clarification tracking & expiration: `interaction/pending/pending_interaction.py:PendingInteractionManager` + `interaction/routing/pending_resolver.py:PendingInteractionResolver`
  - Approval vs clarification separation: `security/approval_manager.py:ApprovalManager` + `interaction/pending/confirmation_manager.py:ConfirmationManager`
  - Task continuation / ownership disambiguation: `interaction/routing/task_ownership.py:TaskOwnershipResolver` + `orchestration/lifecycle/context_controller.py:TaskContextController`

## 2. Physical Deletion Blocker & `9R-C9` Handoff

Physical deletion of `core/conversation_task_router.py` remains intentionally deferred to Phase `9R-C9` because **13 legacy test files and 1 diagnostic script** still import `ConversationTaskRouter` / `RoutingClassification` directly:

1. `tests/architecture/test_conversation_task_arbitration.py`
2. `tests/architecture/test_conversation_task_router.py`
3. `tests/architecture/test_g6_waiting_for_user_timeout.py`
4. `tests/architecture/test_long_running_tasks.py`
5. `tests/architecture/test_multi_level_decision_routing.py`
6. `tests/architecture/test_unified_execution_authority.py`
7. `tests/architecture/test_waiting_for_user_hardening.py`
8. `tests/core/test_phase2c_canonical_routing.py` (line 37)
9. `tests/core/test_phase3_2_laya_intent_engine.py`
10. `tests/core/test_phase3_2_reliability_hardening.py`
11. `tests/workflows/test_whatsapp_confirmation_integrity.py`
12. `scripts/smoke_test_waiting_for_user_phase13.py`

Under Phase `9R-C7`, `test_dependency_direction_phase9r_c7_boundaries` enforces that no new or existing production module imports `core.conversation_task_router`, preserving behavioral test continuity until `9R-C9` test migration/retirement.
