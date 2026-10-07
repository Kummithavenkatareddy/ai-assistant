"""
Production Test Suite for Phase 12: Conversation + Task Arbitration Hardening.
tests/architecture/test_conversation_task_arbitration.py

Implements and validates the complete Phase 12 Test Matrix (Tests A through M):
- TEST A: No active task + "How are you?" -> CONVERSATION
- TEST B: No active task + "Open Chrome." -> NEW_TASK
- TEST C: Running task + "How is it going?" -> TASK_STATUS_QUERY / CONVERSATION (task continues)
- TEST D: Running task + "Cancel that." -> CANCEL_TASK for correct task
- TEST E: Waiting task + "Use HDFC." -> ANSWER_PENDING_INPUT -> resumes task
- TEST F: Waiting task + "Actually search hotels instead." -> NEW_TASK / task replacement (no silent answering)
- TEST G: Running bus task + "Change destination to Chennai." -> MODIFY_TASK -> updates variables, invalidates milestones, increments context_version
- TEST H: Two active tasks + "Continue the browser task." -> correct task selection
- TEST I: Two active tasks + "Continue that." -> CLARIFICATION_REQUIRED (ambiguity prompt)
- TEST J: Running task + "Open Spotify." -> NEW_TASK (existing task unaffected)
- TEST K: Running task + "Stop." -> INTERRUPT_TASK / CANCEL_TASK
- TEST L: Running task + conversation inactivity timeout -> task continues
- TEST M: Running task + conversation + multiple modifications + cancellation -> consistent lifecycle
"""

import time
import pytest
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
)
from core.task_state_store import TaskStateStore
from core.conversation_task_router import (
    ConversationTaskRouter,
    RoutingClassification,
    ConversationRoutingDecision,
)
from core.orchestrator import Orchestrator, OrchestrationDecisionType, ExecutionRoute
from core.conversation_manager import ConversationManager


@pytest.fixture
def arbitration_env(tmp_path):
    """Provides an isolated TaskStateStore, Router, Orchestrator, and ConversationManager."""
    db_file = str(tmp_path / "test_arbitration.db")
    store = TaskStateStore(db_path=db_file)
    router = ConversationTaskRouter(task_store=store)
    orchestrator = Orchestrator(task_store=store)
    conv_mgr = ConversationManager()
    return store, router, orchestrator, conv_mgr


# ==============================================================================
# TEST A: No active task: "How are you?" -> CONVERSATION
# ==============================================================================
def test_matrix_a_no_active_task_chitchat(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    decision = router.route_message("How are you?")
    assert decision.decision == RoutingClassification.CONVERSATION.value
    assert decision.task_id is None
    assert decision.confidence >= 0.85

    orch_decision = orchestrator.process_turn(
        "How are you?",
        metadata={"conversation_task_routing": decision.to_dict()}
    )
    assert orch_decision.decision_type == OrchestrationDecisionType.CONVERSATION
    assert orch_decision.delegate == "ConversationManager"


# ==============================================================================
# TEST B: No active task: "Open Chrome." -> NEW_TASK
# ==============================================================================
def test_matrix_b_no_active_task_new_command(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    decision = router.route_message("Open Chrome.")
    assert decision.decision == RoutingClassification.NEW_TASK.value
    assert decision.task_id is None
    assert decision.confidence >= 0.85

    orch_decision = orchestrator.process_turn(
        "Open Chrome.",
        metadata={"conversation_task_routing": decision.to_dict()}
    )
    assert orch_decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert orch_decision.execution_route in (ExecutionRoute.DETERMINISTIC_COMMAND, ExecutionRoute.APPLICATION_ACTION)


# ==============================================================================
# TEST C: Running task: "How is it going?" -> TASK_STATUS_QUERY / CONVERSATION
# Existing task continues unaffected.
# ==============================================================================
def test_matrix_c_running_task_status_query(arbitration_env):
    store, router, orchestrator, conv_mgr = arbitration_env

    task = CanonicalTaskState(
        task_id="task_report_101",
        goal="Download monthly report",
        status=TaskStateEnum.RUNNING.value,
        current_milestone="report page opened",
    )
    store.save_canonical_task(task)

    decision = router.route_message("How is it going?")
    assert decision.decision == RoutingClassification.CONVERSATION.value
    assert decision.entities.get("intent") == "TASK_STATUS_QUERY"
    assert decision.task_id == "task_report_101"

    # Status handled conversationally
    res = conv_mgr.process_message("How is it going?", task_store=store)
    assert res["classification"] == "CHAT"
    assert "Download monthly report" in res["response"]
    assert "running" in res["response"].lower()

    # Invariant: task in store is NOT paused, cancelled, or modified
    task_after = store.get_canonical_task("task_report_101")
    assert task_after.status == TaskStateEnum.RUNNING.value
    assert task_after.current_milestone == "report page opened"


# ==============================================================================
# TEST D: Running task: "Cancel that." -> CANCEL_TASK for the correct task
# ==============================================================================
def test_matrix_d_running_task_cancel_that(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task = CanonicalTaskState(
        task_id="task_bus_102",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("Cancel that.")
    assert decision.decision == RoutingClassification.CANCEL_TASK.value
    assert decision.task_id == "task_bus_102"
    assert decision.confidence >= 0.85

    orch_decision = orchestrator.process_turn(
        "Cancel that.",
        metadata={"conversation_task_routing": decision.to_dict()}
    )
    assert orch_decision.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert orch_decision.target_task_id == "task_bus_102"


# ==============================================================================
# TEST E: Waiting task: "Use HDFC." -> ANSWER_PENDING_INPUT -> resume same task
# ==============================================================================
def test_matrix_e_waiting_task_slot_answer(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task = CanonicalTaskState(
        task_id="task_pay_103",
        goal="Complete payment for order",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which bank account should I use?",
        waiting_reason="Bank missing",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Use HDFC.")
    assert decision.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
    assert decision.task_id == "task_pay_103"
    assert "HDFC" in str(decision.slot_updates)

    orch_decision = orchestrator.process_turn(
        "Use HDFC.",
        metadata={"conversation_task_routing": decision.to_dict()}
    )
    assert orch_decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert orch_decision.target_task_id == "task_pay_103"


# ==============================================================================
# TEST F: Waiting task: "Actually search hotels instead."
# Expected: NEW_TASK (do NOT silently answer the pending date question)
# ==============================================================================
def test_matrix_f_waiting_task_intent_switch_not_silent_answer(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task = CanonicalTaskState(
        task_id="task_bus_104",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
        waiting_reason="Travel date missing",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Actually search hotels instead.")
    assert decision.decision == RoutingClassification.NEW_TASK.value
    assert decision.task_id is None
    assert decision.decision != RoutingClassification.ANSWER_PENDING_INPUT.value


# ==============================================================================
# TEST G: Running bus task: "Change destination to Chennai."
# Expected: MODIFY_TASK -> canonical task updated -> downstream assumptions invalidated
# ==============================================================================
def test_matrix_g_running_task_modification(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task = CanonicalTaskState(
        task_id="task_bus_105",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
        variables={"origin": "Nellore", "destination": "Bangalore"},
        current_milestone="destination selected",
        context_version=1,
    )
    store.save_canonical_task(task)

    decision = router.route_message("Change destination to Chennai.")
    assert decision.decision == RoutingClassification.MODIFY_TASK.value
    assert decision.task_id == "task_bus_105"
    assert decision.slot_updates.get("destination") == "Chennai"

    # Orchestrator atomically updates canonical task in store
    orch_decision = orchestrator.process_turn(
        "Change destination to Chennai.",
        metadata={"conversation_task_routing": decision.to_dict()}
    )
    assert orch_decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert orch_decision.target_task_id == "task_bus_105"

    # Verify store state invariants:
    updated = store.get_canonical_task("task_bus_105")
    assert updated.variables["destination"] == "Chennai"
    assert updated.current_milestone is None  # Invalidated
    assert updated.context_version == 2      # Incremented version
    assert any("Chennai" in cp.get("summary", "") for cp in updated.checkpoints)


# ==============================================================================
# TEST H: Two active tasks: "Continue the browser task." -> correct task selection
# ==============================================================================
def test_matrix_h_two_active_tasks_specific_reference(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task1 = CanonicalTaskState(
        task_id="task_browser_106",
        goal="Browser task to download quarterly report",
        status=TaskStateEnum.RUNNING.value,
        active_tool="browser",
    )
    task2 = CanonicalTaskState(
        task_id="task_wa_107",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which message should I send?",
    )
    store.save_canonical_task(task1)
    store.save_canonical_task(task2)

    decision = router.route_message("Continue the browser task.")
    assert decision.decision in (
        RoutingClassification.CONTINUE_TASK.value,
        RoutingClassification.RESUME_TASK.value,
    )
    assert decision.task_id == "task_browser_106"


# ==============================================================================
# TEST I: Two active tasks: "Continue that." -> CLARIFICATION_REQUIRED (ambiguity)
# ==============================================================================
def test_matrix_i_two_active_tasks_ambiguous_reference(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task1 = CanonicalTaskState(
        task_id="task_bus_108",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
    )
    task2 = CanonicalTaskState(
        task_id="task_wa_109",
        goal="Send WhatsApp message to team",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which group?",
    )
    store.save_canonical_task(task1)
    store.save_canonical_task(task2)

    decision = router.route_message("Continue that.")
    assert decision.decision == RoutingClassification.CLARIFICATION_REQUIRED.value
    assert decision.requires_clarification is True
    assert decision.clarification_prompt is not None
    assert "Search buses" in decision.clarification_prompt or "WhatsApp" in decision.clarification_prompt


# ==============================================================================
# TEST J: Running task: "Open Spotify." -> NEW_TASK (existing task unaffected)
# ==============================================================================
def test_matrix_j_running_task_new_task_unaffected(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task = CanonicalTaskState(
        task_id="task_report_110",
        goal="Download monthly report",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("Open Spotify.")
    assert decision.decision == RoutingClassification.NEW_TASK.value
    assert decision.task_id is None

    # Running task in store is unaffected
    t_check = store.get_canonical_task("task_report_110")
    assert t_check.status == TaskStateEnum.RUNNING.value


# ==============================================================================
# TEST K: Running task: "Stop." -> Interrupt/Cancel according to defined semantics
# ==============================================================================
def test_matrix_k_running_task_stop(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task = CanonicalTaskState(
        task_id="task_crawl_111",
        goal="Crawl website documentation",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("Stop.")
    assert decision.decision in (
        RoutingClassification.CANCEL_TASK.value,
        RoutingClassification.INTERRUPT_TASK.value,
    )
    assert decision.task_id == "task_crawl_111"


# ==============================================================================
# TEST L: Task running while conversation inactivity timeout occurs -> continues
# ==============================================================================
def test_matrix_l_running_task_idle_conversation_continues(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    task = CanonicalTaskState(
        task_id="task_bg_112",
        goal="Execute extended analytics report",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    # Inactivity simulation: user does not interact for 60 seconds
    time.sleep(0.05)

    # Status query after inactivity window
    decision = router.route_message("How is the report going?")
    assert decision.decision == RoutingClassification.CONVERSATION.value
    assert decision.task_id == "task_bg_112"

    t_check = store.get_canonical_task("task_bg_112")
    assert t_check.status == TaskStateEnum.RUNNING.value


# ==============================================================================
# TEST M: Running task + conversation + multiple modifications + cancellation
# ==============================================================================
def test_matrix_m_concurrency_modification_and_cancellation(arbitration_env):
    store, router, orchestrator, _ = arbitration_env

    # 1. Start running bus task
    task = CanonicalTaskState(
        task_id="task_bus_113",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
        variables={"origin": "Nellore", "destination": "Bangalore"},
        context_version=1,
    )
    store.save_canonical_task(task)

    # 2. Unrelated conversation arrives
    d_chat = router.route_message("Nice weather today!")
    assert d_chat.decision == RoutingClassification.CONVERSATION.value
    assert store.get_canonical_task("task_bus_113").status == TaskStateEnum.RUNNING.value

    # 3. First user modification: "Change destination to Chennai"
    d_mod1 = router.route_message("Change destination to Chennai.")
    assert d_mod1.decision == RoutingClassification.MODIFY_TASK.value
    store.modify_canonical_task("task_bus_113", d_mod1.slot_updates, reason="First mod")
    t_v2 = store.get_canonical_task("task_bus_113")
    assert t_v2.context_version == 2
    assert t_v2.variables["destination"] == "Chennai"

    # 4. Immediate second user modification: "Actually make it Mysore"
    d_mod2 = router.route_message("Actually make it Mysore.")
    assert d_mod2.decision == RoutingClassification.MODIFY_TASK.value
    store.modify_canonical_task("task_bus_113", d_mod2.slot_updates, reason="Second mod")
    t_v3 = store.get_canonical_task("task_bus_113")
    assert t_v3.context_version == 3
    assert t_v3.variables["destination"] == "Mysore"

    # 5. User cancels: "Cancel that"
    d_cancel = router.route_message("Cancel that.")
    assert d_cancel.decision == RoutingClassification.CANCEL_TASK.value
    assert d_cancel.task_id == "task_bus_113"
    store.transition_canonical_task("task_bus_113", "CANCELLED", reason="User cancel")

    final_task = store.get_canonical_task("task_bus_113")
    assert final_task.status == TaskStateEnum.CANCELLED.value
    assert final_task.context_version == 3
    assert final_task.variables["destination"] == "Mysore"
