"""
Production Test Suite for Phase 12: Conversation + Task Arbitration Hardening.
tests/architecture/test_conversation_task_arbitration.py

Validates the canonical arbitration matrix using MainAgent, TaskOwnershipResolver,
Orchestrator, TaskStateStore, and ConversationManager:
- TEST A: No active task + "How are you?" -> CHAT
- TEST B: No active task + "Open Chrome." -> ACTIONABLE_TASK / is_new_command
- TEST C: Running task + status query -> task continues unaffected
- TEST D: Running task + "Cancel that." -> TASK_CONTROL(CANCEL) -> task CANCELLED
- TEST E: Waiting task + valid answer -> CONTINUE_TASK -> resumes same task
- TEST F: Waiting task + "Open Spotify." -> new task command preserves waiting state
- TEST G: Running bus task + modify_canonical_task -> updates variables, invalidates milestone, increments context_version
- TEST H: Two active tasks -> specific task targeting resolves uniquely
- TEST I: Two active tasks -> ambiguous evidence produces CLARIFICATION_REQUIRED
- TEST J: Running task + "Open Spotify." -> ACTIONABLE_TASK (existing task unaffected)
- TEST K: Running task + "Stop." -> TASK_CONTROL(CANCEL)
- TEST L: Running task + conversation inactivity window -> task continues
- TEST M: Running task + conversation + multiple modifications + cancellation -> consistent lifecycle
"""

import time
import pytest

from agents.main_agent import MainAgent, MainAgentContext
from contracts.agents.intent import IntentType
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from core.slot_types import SlotType
from interaction.conversation.manager import ConversationManager
from interaction.pending.pending_interaction import (
    PendingInteraction,
    QUESTION_TYPE_AMBIGUOUS_CONTACT,
)
from interaction.routing.task_ownership import OwnershipDecision, TaskOwnershipResolver
from orchestration.orchestrator import Orchestrator
from persistence.task_state_store import TaskStateStore


@pytest.fixture
def arbitration_env(tmp_path):
    """Provides isolated TaskStateStore, MainAgent, TaskOwnershipResolver, Orchestrator, and ConversationManager."""
    db_file = str(tmp_path / "test_arbitration.db")
    store = TaskStateStore(db_path=db_file)
    agent = MainAgent(task_store=store)
    resolver = TaskOwnershipResolver()
    orchestrator = Orchestrator(task_store=store)
    conv_mgr = ConversationManager()
    return store, agent, resolver, orchestrator, conv_mgr


def test_matrix_a_no_active_task_chitchat(arbitration_env):
    store, agent, _, orchestrator, conv_mgr = arbitration_env
    dec = agent.classify_sync(MainAgentContext(user_text="How are you?"))
    assert dec.intent_type == IntentType.CHAT
    assert dec.target_task_id is None
    res = conv_mgr.process_message("How are you?", task_store=store)
    assert res["classification"] == "CHAT"


def test_matrix_b_no_active_task_new_command(arbitration_env):
    store, agent, _, orchestrator, _ = arbitration_env
    dec = agent.classify_sync(MainAgentContext(user_text="Open Chrome."))
    assert dec.intent_type == IntentType.ACTIONABLE_TASK
    is_cmd, _, sig = orchestrator.is_new_command("Open Chrome.")
    assert is_cmd is True
    assert sig.get("intent_type") in ("open_app", "task", "unknown")


def test_matrix_c_running_task_status_query(arbitration_env):
    store, agent, _, _, conv_mgr = arbitration_env
    task = CanonicalTaskState(
        task_id="task_report_101",
        goal="Download monthly report",
        status=TaskStateEnum.RUNNING.value,
        current_milestone="report page opened",
    )
    store.save_canonical_task(task)

    dec = agent.classify_sync(
        MainAgentContext(
            user_text="What's the status?",
            active_tasks=[{"task_id": "task_report_101", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert dec.intent_type == IntentType.TASK_CONTROL
    assert (dec.metadata or {}).get("control_action") == "STATUS"
    assert dec.target_task_id == "task_report_101"

    res = conv_mgr.process_message("How is it going?", task_store=store)
    assert res["classification"] == "CHAT"
    assert "Download monthly report" in res["response"]
    assert "running" in res["response"].lower()

    task_after = store.get_canonical_task("task_report_101")
    assert task_after.status == TaskStateEnum.RUNNING.value
    assert task_after.current_milestone == "report page opened"


def test_matrix_d_running_task_cancel_that(arbitration_env):
    store, agent, _, orchestrator, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_bus_102",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    dec = agent.classify_sync(
        MainAgentContext(
            user_text="Cancel that.",
            active_tasks=[{"task_id": "task_bus_102", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert dec.intent_type == IntentType.TASK_CONTROL
    assert (dec.metadata or {}).get("control_action") == "CANCEL"
    assert dec.target_task_id == "task_bus_102"

    cancel_res = orchestrator.cancel_task_detailed("task_bus_102", reason="User requested cancel")
    assert cancel_res.get("success") is True or cancel_res.get("status") == "CANCELLED"
    assert store.get_canonical_task("task_bus_102").status == TaskStateEnum.CANCELLED.value


def test_matrix_e_waiting_task_slot_answer(arbitration_env):
    store, _, resolver, _, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_pay_103",
        goal="Complete payment for order",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I process?",
        waiting_reason="Date missing",
    )
    store.save_canonical_task(task)
    pi = PendingInteraction(
        goal_id=task.goal,
        task_id="task_pay_103",
        session_id="default_session",
        question="Which date should I process?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )

    own = resolver.resolve_ownership("October 10", [pi])
    assert own.decision == OwnershipDecision.CONTINUE_TASK
    assert own.target_task_id == "task_pay_103"

    resumed, _, _ = store.resume_canonical_task_from_user("task_pay_103", {"date": "October 10"})
    assert resumed is True
    assert store.get_canonical_task("task_pay_103").status == TaskStateEnum.RUNNING.value


def test_matrix_f_waiting_task_intent_switch_not_silent_answer(arbitration_env):
    store, agent, resolver, _, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_bus_104",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
        waiting_reason="Travel date missing",
    )
    store.save_canonical_task(task)
    pi = PendingInteraction(
        goal_id=task.goal,
        task_id="task_bus_104",
        session_id="default_session",
        question="Which date should I search?",
        missing_slots=["date"],
        waiting_for="date",
    )

    own = resolver.resolve_ownership("Open Spotify.", [pi])
    assert own.decision == OwnershipDecision.NEW_TASK
    dec = agent.classify_sync(MainAgentContext(user_text="Open Spotify."))
    assert dec.intent_type == IntentType.ACTIONABLE_TASK


def test_matrix_g_running_task_modification(arbitration_env):
    store, agent, _, _, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_bus_105",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
        variables={"origin": "Nellore", "destination": "Bangalore"},
        current_milestone="destination selected",
        context_version=1,
    )
    store.save_canonical_task(task)

    dec = agent.classify_sync(
        MainAgentContext(
            user_text="Actually switch to Chennai",
            active_tasks=[{"task_id": "task_bus_105", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert dec.intent_type == IntentType.TASK_MODIFICATION
    assert dec.target_task_id == "task_bus_105"

    mod_ok = store.modify_canonical_task(
        "task_bus_105",
        {"destination": "Chennai"},
        reason="User changed destination to Chennai",
    )
    assert mod_ok is not None

    updated = store.get_canonical_task("task_bus_105")
    assert updated.variables["destination"] == "Chennai"
    assert updated.current_milestone is None
    assert updated.context_version == 2
    assert any("Chennai" in cp.get("summary", "") for cp in updated.checkpoints)


def test_matrix_h_two_active_tasks_specific_reference(arbitration_env):
    store, _, resolver, _, _ = arbitration_env
    pi_bus = PendingInteraction(
        goal_id="Search buses",
        task_id="task_bus_106",
        session_id="default_session",
        question="What travel date?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )
    pi_wa = PendingInteraction(
        goal_id="Send WhatsApp",
        task_id="task_wa_107",
        session_id="default_session",
        question="Which John?",
        question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
        missing_slots=[],
        candidates=["John Smith", "John Doe"],
    )

    own = resolver.resolve_ownership("October 10", [pi_bus, pi_wa])
    assert own.decision == OwnershipDecision.CONTINUE_TASK
    assert own.target_task_id == "task_bus_106"


def test_matrix_i_two_active_tasks_ambiguous_reference(arbitration_env):
    store, _, resolver, _, _ = arbitration_env
    pi1 = PendingInteraction(
        goal_id="Send WhatsApp task 1",
        task_id="task_wa_108",
        session_id="default_session",
        question="What date?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )
    pi2 = PendingInteraction(
        goal_id="Book bus task 2",
        task_id="task_bus_109",
        session_id="default_session",
        question="What date?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )

    own = resolver.resolve_ownership("October 10", [pi1, pi2])
    assert own.decision == OwnershipDecision.CLARIFICATION_REQUIRED
    assert own.clarification_question is not None


def test_matrix_j_running_task_new_task_unaffected(arbitration_env):
    store, agent, _, _, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_report_110",
        goal="Download monthly report",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    dec = agent.classify_sync(
        MainAgentContext(
            user_text="Open Spotify.",
            active_tasks=[{"task_id": "task_report_110", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert dec.intent_type == IntentType.ACTIONABLE_TASK
    assert store.get_canonical_task("task_report_110").status == TaskStateEnum.RUNNING.value


def test_matrix_k_running_task_stop(arbitration_env):
    store, agent, _, _, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_crawl_111",
        goal="Crawl website documentation",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    dec = agent.classify_sync(
        MainAgentContext(
            user_text="Stop.",
            active_tasks=[{"task_id": "task_crawl_111", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert dec.intent_type == IntentType.TASK_CONTROL
    assert (dec.metadata or {}).get("control_action") == "CANCEL"
    assert dec.target_task_id == "task_crawl_111"


def test_matrix_l_running_task_idle_conversation_continues(arbitration_env):
    store, agent, _, _, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_bg_112",
        goal="Execute extended analytics report",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)
    time.sleep(0.05)

    dec = agent.classify_sync(
        MainAgentContext(
            user_text="How is the task going?",
            active_tasks=[{"task_id": "task_bg_112", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert dec.intent_type == IntentType.TASK_CONTROL
    assert dec.target_task_id == "task_bg_112"
    assert store.get_canonical_task("task_bg_112").status == TaskStateEnum.RUNNING.value


def test_matrix_m_concurrency_modification_and_cancellation(arbitration_env):
    store, agent, _, _, _ = arbitration_env
    task = CanonicalTaskState(
        task_id="task_bus_113",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
        variables={"origin": "Nellore", "destination": "Bangalore"},
        context_version=1,
    )
    store.save_canonical_task(task)

    d_chat = agent.classify_sync(
        MainAgentContext(
            user_text="Good morning",
            active_tasks=[{"task_id": "task_bus_113", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert d_chat.intent_type == IntentType.CHAT
    assert store.get_canonical_task("task_bus_113").status == TaskStateEnum.RUNNING.value

    d_mod1 = agent.classify_sync(
        MainAgentContext(
            user_text="Actually switch to Chennai",
            active_tasks=[{"task_id": "task_bus_113", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert d_mod1.intent_type == IntentType.TASK_MODIFICATION
    store.modify_canonical_task("task_bus_113", {"destination": "Chennai"}, reason="First mod")
    t_v2 = store.get_canonical_task("task_bus_113")
    assert t_v2.context_version == 2
    assert t_v2.variables["destination"] == "Chennai"

    d_mod2 = agent.classify_sync(
        MainAgentContext(
            user_text="Actually make it Mysore",
            active_tasks=[{"task_id": "task_bus_113", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert d_mod2.intent_type == IntentType.TASK_MODIFICATION
    store.modify_canonical_task("task_bus_113", {"destination": "Mysore"}, reason="Second mod")
    t_v3 = store.get_canonical_task("task_bus_113")
    assert t_v3.context_version == 3
    assert t_v3.variables["destination"] == "Mysore"

    d_cancel = agent.classify_sync(
        MainAgentContext(
            user_text="Cancel that.",
            active_tasks=[{"task_id": "task_bus_113", "action": task.goal, "status": "RUNNING"}],
        )
    )
    assert d_cancel.intent_type == IntentType.TASK_CONTROL
    assert d_cancel.target_task_id == "task_bus_113"
    store.transition_canonical_task("task_bus_113", "CANCELLED", reason="User cancel")

    final_task = store.get_canonical_task("task_bus_113")
    assert final_task.status == TaskStateEnum.CANCELLED.value
    assert final_task.context_version == 3
    assert final_task.variables["destination"] == "Mysore"
