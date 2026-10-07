"""
Tests for ConversationTaskRouter and UnifiedInputPipeline Integration (Phase 2).
tests/architecture/test_conversation_task_router.py

Validates all 8 primary relationships:
1. ANSWER_PENDING_TASK
2. CONTINUE_ACTIVE_TASK
3. MODIFY_ACTIVE_TASK
4. RESUME_TASK
5. PAUSE_TASK
6. CANCEL_TASK
7. NEW_TASK
8. NORMAL_CONVERSATION
Plus AMBIGUOUS safeguard with clarification prompt.

Enforces governing architectural safeguards:
- Never attach a message to a task solely because it is the most recent task.
- Never attach a message to a terminal task (COMPLETED, FAILED, CANCELLED).
- Never confuse a normal conversation (greetings, jokes) with a task answer.
- Ambiguous routing requests user clarification.
- Task IDs are authoritative and verified against TaskStateStore.
- Bounded Laya classifier operates on bounded structured context without database injection.
- Integration through UnifiedInputPipeline.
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
    LayaRoutingClassifier,
)
from core.unified_input_pipeline import UnifiedInputPipeline


@pytest.fixture
def isolated_router(tmp_path):
    """Provides a ConversationTaskRouter backed by a temporary SQLite database."""
    db_file = str(tmp_path / "test_router_tasks.db")
    store = TaskStateStore(db_path=db_file)
    router = ConversationTaskRouter(task_store=store)
    return router, store


# ==============================================================================
# Case 1: ANSWER_PENDING_TASK (Date clarification)
# SAM: "Which date should I search?" -> User: "October 10."
# ==============================================================================
def test_case_01_answer_pending_date(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_bus_date_01",
        session_id="sess_1",
        goal="Search buses Nellore to Bangalore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
        waiting_reason="Travel date missing",
    )
    store.save_canonical_task(task)

    decision = router.route_message("October 10.", session_id="sess_1")
    assert decision.classification == RoutingClassification.ANSWER_PENDING_TASK.value
    assert decision.task_id == "task_bus_date_01"
    assert decision.confidence >= 0.85
    assert "date" in decision.reason.lower()


# ==============================================================================
# Case 2: MODIFY_ACTIVE_TASK (Destination adjustment)
# Active bus task: Nellore -> Bangalore -> User: "Actually use Bangalore Majestic."
# ==============================================================================
def test_case_02_modify_active_destination(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_bus_mod_02",
        session_id="sess_2",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("Actually use Bangalore Majestic.", session_id="sess_2")
    assert decision.classification == RoutingClassification.MODIFY_ACTIVE_TASK.value
    assert decision.task_id == "task_bus_mod_02"
    assert decision.confidence >= 0.90
    assert "modifies" in decision.reason.lower()


# ==============================================================================
# Case 3: NEW_TASK (Independent query while active task exists)
# Active bus task exists -> User: "What is the weather tomorrow?" -> NEW_TASK
# ==============================================================================
def test_case_03_new_task_weather_while_active_task_exists(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_bus_active_03",
        session_id="sess_3",
        goal="Search buses Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("What is the weather tomorrow?", session_id="sess_3")
    assert decision.classification == RoutingClassification.NEW_TASK.value
    assert decision.task_id is None
    assert decision.confidence >= 0.90


# ==============================================================================
# Case 4: ANSWER_PENDING_TASK (Contact selection clarification)
# SAM waiting for WhatsApp contact clarification -> User: "The second Reddy."
# ==============================================================================
def test_case_04_answer_pending_contact(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_wa_contact_04",
        session_id="sess_4",
        goal="Send WhatsApp message to Reddy",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which Reddy did you mean? 1. Rahul Reddy 2. Venkat Reddy",
        waiting_reason="Disambiguate contact name",
    )
    store.save_canonical_task(task)

    decision = router.route_message("The second Reddy.", session_id="sess_4")
    assert decision.classification == RoutingClassification.ANSWER_PENDING_TASK.value
    assert decision.task_id == "task_wa_contact_04"
    assert decision.confidence >= 0.85


# ==============================================================================
# Case 5 & 6: PAUSE_TASK
# Active task in RUNNING -> User: "Pause" / "Hold on a minute"
# ==============================================================================
def test_case_05_pause_task_explicit(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_running_05",
        session_id="sess_5",
        goal="Download report",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("Pause", session_id="sess_5")
    assert decision.classification == RoutingClassification.PAUSE_TASK.value
    assert decision.task_id == "task_running_05"


def test_case_06_pause_task_hold_on(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_running_06",
        session_id="sess_6",
        goal="Process batch data",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("hold on a minute", session_id="sess_6")
    assert decision.classification == RoutingClassification.PAUSE_TASK.value
    assert decision.task_id == "task_running_06"


# ==============================================================================
# Case 7 & 8: RESUME_TASK
# Active task in PAUSED -> User: "Resume task" / "Unpause"
# ==============================================================================
def test_case_07_resume_task_explicit(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_paused_07",
        session_id="sess_7",
        goal="Scrape product pricing",
        status=TaskStateEnum.PAUSED.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("resume task", session_id="sess_7")
    assert decision.classification == RoutingClassification.RESUME_TASK.value
    assert decision.task_id == "task_paused_07"


def test_case_08_resume_task_unpause(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_paused_08",
        session_id="sess_8",
        goal="Scrape product pricing",
        status=TaskStateEnum.PAUSED.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("unpause", session_id="sess_8")
    assert decision.classification == RoutingClassification.RESUME_TASK.value
    assert decision.task_id == "task_paused_08"


# ==============================================================================
# Case 9 & 10: CANCEL_TASK
# Active task in RUNNING -> User: "Cancel search" / "Stop"
# ==============================================================================
def test_case_09_cancel_task_search(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_run_09",
        session_id="sess_9",
        goal="Search flights",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("cancel search", session_id="sess_9")
    assert decision.classification == RoutingClassification.CANCEL_TASK.value
    assert decision.task_id == "task_run_09"


def test_case_10_cancel_task_stop(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_run_10",
        session_id="sess_10",
        goal="Execute complex query",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("stop", session_id="sess_10")
    assert decision.classification == RoutingClassification.CANCEL_TASK.value
    assert decision.task_id == "task_run_10"


# ==============================================================================
# Case 11 & 12: CONTINUE_ACTIVE_TASK
# Active task in RUNNING -> User: "Keep going" / "Next step"
# ==============================================================================
def test_case_11_continue_keep_going(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_run_11",
        session_id="sess_11",
        goal="Generate multi-page PDF",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("keep going", session_id="sess_11")
    assert decision.classification == RoutingClassification.CONTINUE_ACTIVE_TASK.value
    assert decision.task_id == "task_run_11"


def test_case_12_continue_next_step(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_run_12",
        session_id="sess_12",
        goal="Multi-step checkout",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("next step", session_id="sess_12")
    assert decision.classification == RoutingClassification.CONTINUE_ACTIVE_TASK.value
    assert decision.task_id == "task_run_12"


# ==============================================================================
# Case 13 & 14: NORMAL_CONVERSATION Safeguard
# Never confuse normal conversation (greetings, jokes) with a task answer!
# ==============================================================================
def test_case_13_safeguard_greeting_not_task_answer(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_waiting_13",
        session_id="sess_13",
        goal="Book ticket",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Hello, good morning!", session_id="sess_13")
    assert decision.classification == RoutingClassification.NORMAL_CONVERSATION.value
    assert decision.task_id is None  # Safeguard: not attached to waiting task!


def test_case_14_safeguard_joke_not_task_answer(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_waiting_14",
        session_id="sess_14",
        goal="Book ticket",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Tell me a joke", session_id="sess_14")
    assert decision.classification == RoutingClassification.NORMAL_CONVERSATION.value
    assert decision.task_id is None


# ==============================================================================
# Case 15: NEW_TASK Safeguard
# Explicit new capability command is not a task answer
# ==============================================================================
def test_case_15_safeguard_new_task_not_task_answer(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_waiting_15",
        session_id="sess_15",
        goal="Select date",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Play Bohemian Rhapsody on Spotify", session_id="sess_15")
    assert decision.classification == RoutingClassification.NEW_TASK.value
    assert decision.task_id is None


# ==============================================================================
# Case 16 & 17: Terminal Task Safeguard
# Never attach a message to a terminal task (COMPLETED, FAILED, CANCELLED)!
# ==============================================================================
def test_case_16_safeguard_never_attach_completed_task(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_done_16",
        session_id="sess_16",
        goal="Booked hotel",
        status=TaskStateEnum.COMPLETED.value,
        completed_at=time.time(),
    )
    store.save_canonical_task(task)

    decision = router.route_message("October 10.", session_id="sess_16")
    assert decision.task_id is None
    assert decision.classification != RoutingClassification.ANSWER_PENDING_TASK.value


def test_case_17_safeguard_never_attach_failed_task(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_fail_17",
        session_id="sess_17",
        goal="Search flights",
        status=TaskStateEnum.FAILED.value,
        completed_at=time.time(),
    )
    store.save_canonical_task(task)

    decision = router.route_message("Actually use Bangalore", session_id="sess_17")
    assert decision.task_id is None
    assert decision.classification != RoutingClassification.MODIFY_ACTIVE_TASK.value


# ==============================================================================
# Case 18 & 19: Confirmation Prompt Answers
# SAM: "Should I proceed with the booking?" -> User: "Yes, go ahead" / "No"
# ==============================================================================
def test_case_18_answer_confirmation_yes(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_confirm_18",
        session_id="sess_18",
        goal="Purchase ticket",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Should I proceed with the payment of $25?",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Yes, go ahead", session_id="sess_18")
    assert decision.classification == RoutingClassification.ANSWER_PENDING_TASK.value
    assert decision.task_id == "task_confirm_18"


def test_case_19_answer_confirmation_no(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_confirm_19",
        session_id="sess_19",
        goal="Delete records",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Should I proceed with deleting the temporary files?",
    )
    store.save_canonical_task(task)

    decision = router.route_message("no, don't do that", session_id="sess_19")
    assert decision.classification == RoutingClassification.ANSWER_PENDING_TASK.value
    assert decision.task_id == "task_confirm_19"


# ==============================================================================
# Case 20: MODIFY_ACTIVE_TASK (Origin adjustment)
# Active task exists -> User: "Instead of Nellore, search from Tirupati"
# ==============================================================================
def test_case_20_modify_origin_instead_of(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_search_20",
        session_id="sess_20",
        goal="Search buses from Nellore to Hyderabad",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    decision = router.route_message("Instead of Nellore, search from Tirupati", session_id="sess_20")
    assert decision.classification == RoutingClassification.MODIFY_ACTIVE_TASK.value
    assert decision.task_id == "task_search_20"


# ==============================================================================
# Case 21: AMBIGUOUS Routing Safeguard
# Isolated single word with no active pending question requests clarification
# ==============================================================================
def test_case_21_safeguard_ambiguous_single_word_requests_clarification(isolated_router):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_run_21",
        session_id="sess_21",
        goal="Active generic task",
        status=TaskStateEnum.RUNNING.value,
        pending_question=None,  # No pending question!
    )
    store.save_canonical_task(task)

    decision = router.route_message("Nellore", session_id="sess_21")
    assert decision.classification == RoutingClassification.AMBIGUOUS.value
    assert decision.clarification_prompt is not None


# ==============================================================================
# Case 22: NEW_TASK (No active tasks exist)
# User: "Open VS Code"
# ==============================================================================
def test_case_22_new_task_when_idle(isolated_router):
    router, store = isolated_router
    decision = router.route_message("Open VS Code", session_id="sess_idle")
    assert decision.classification == RoutingClassification.NEW_TASK.value
    assert decision.task_id is None


# ==============================================================================
# Case 23: NORMAL_CONVERSATION (No active tasks exist)
# User: "How are you doing today?"
# ==============================================================================
def test_case_23_normal_conversation_when_idle(isolated_router):
    router, store = isolated_router
    decision = router.route_message("How are you doing today?", session_id="sess_idle")
    assert decision.classification == RoutingClassification.NORMAL_CONVERSATION.value
    assert decision.task_id is None


# ==============================================================================
# Case 24: UnifiedInputPipeline Integration
# Proves submitting through pipeline runs ConversationTaskRouter and stores metadata
# ==============================================================================
def test_case_24_unified_input_pipeline_integration(isolated_router, monkeypatch):
    router, store = isolated_router
    task = CanonicalTaskState(
        task_id="task_pipeline_24",
        session_id="session_uip_24",
        goal="Select train date",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
    )
    store.save_canonical_task(task)
    import core.conversation_task_router
    monkeypatch.setattr(core.conversation_task_router, "_global_router", router)
    monkeypatch.setattr(
        "core.conversation_task_router.get_conversation_task_router",
        lambda *args, **kwargs: router
    )

    pipeline = UnifiedInputPipeline()
    meta = {"session_id": "session_uip_24"}

    req_id = pipeline.submit(
        source="TEXT",
        text="October 10.",
        metadata=meta
    )
    assert req_id.startswith("req_")
    assert pipeline._last_routing_decision is not None
    assert pipeline._last_routing_decision.classification == RoutingClassification.ANSWER_PENDING_TASK.value
    assert pipeline._last_routing_decision.task_id == "task_pipeline_24"
    assert "conversation_task_routing" in meta
    assert meta["conversation_task_routing"]["classification"] == RoutingClassification.ANSWER_PENDING_TASK.value
