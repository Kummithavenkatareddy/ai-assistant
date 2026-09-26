"""
Phase 14 Regression Test Suite: Semantic Task Context & Slot Ownership.

Tests:
1. TEST 1: Active BUS_SEARCH missing travel_date + "September 28th" -> same task, 2026-09-28, NO new task.
2. TEST 2: Active BUS_SEARCH missing travel_date + "Tomorrow" -> same task, resolved relative to current date.
3. TEST 3: Active BUS_SEARCH missing travel_date + "Open Spotify" -> NEW_TASK, bus task remains resumable, NO slot absorption.
4. TEST 4: Active WhatsApp task missing contact + "Rahul" -> WhatsApp task continuation.
5. TEST 5: Two active tasks both potentially match + "Hello there" -> CLARIFICATION_REQUIRED.
6. TEST 6: Active task completed + "September 28th" -> do NOT attach to completed task.
7. TEST 7: Active task expired + "Tomorrow" -> do NOT revive expired task.
8. TEST 8: Structured date fact preservation -> 2026-09-28 preserved authoritatively without drift.
9. TEST 9: Goal completion criteria -> Execution success != goal success (verification required).
10. TEST 10: Natural continuation / feedback ("I didn't see any buses available.") -> continues active bus task.
11. TEST 11: Date revisions ("What about the 29th?", "Actually make it September 30th") -> updates task context.
12. TEST 12: Vector search graceful degradation (vector failure never breaks task continuation).
"""

import time
from datetime import datetime
import pytest
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from core.task_context import TaskContext
from core.orchestrator import get_orchestrator, Orchestrator
from core.slot_types import SlotType, SlotValidator, parse_date
from core.task_ownership_resolver import (
    get_task_ownership_resolver,
    TaskOwnershipResolver,
    OwnershipDecision,
    OwnershipResolutionResult,
)


@pytest.fixture(autouse=True)
def clean_test_state():
    """Ensures clean pending state and mocks heavy assistant TTS."""
    pim = get_pending_interaction_manager()
    pim.clear()
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        yield
    pim.clear()


# ---------------------------------------------------------------------------
# TEST 1: Active BUS_SEARCH missing travel_date -> "September 28th"
# ---------------------------------------------------------------------------
def test_test1_bus_search_missing_date_accepts_september_28():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    base_dt = datetime(2026, 9, 26, 12, 0, 0)

    pi = PendingInteraction(
        goal_id="goal_bus_001",
        task_id="task_bus_001",
        original_request="find buses from Bangalore to Nellore",
        objective="Find available buses from Bangalore to Nellore",
        question="Which date would you like to travel?",
        prompt_question="Which date would you like to travel?",
        missing_slots=["travel_date"],
        missing_inputs=["travel_date"],
        required_slots=["origin", "destination", "travel_date"],
        known_entities={"origin": "Bangalore", "destination": "Nellore"},
        resolved_inputs={"origin": "Bangalore", "destination": "Nellore"},
        expected_input_types={"travel_date": "DATE"},
        next_expected_input="travel_date",
        completion_criteria="Actual bus availability retrieved and presented",
        action="bus_search",
        workflow_type="BUS_SEARCH",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # Process user turn: "September 28th"
    dec = orchestrator.process_turn(
        "September 28th",
        source="VOICE",
        metadata={"base_date": base_dt}
    )

    assert dec.decision_type.value == "CONTINUE_TASK"
    assert dec.target_goal_id == "goal_bus_001"
    assert dec.target_task_id == "task_bus_001"
    assert dec.filled_slots.get("travel_date") == "2026-09-28"
    assert "2026-09-28" in dec.filled_slots.values()


# ---------------------------------------------------------------------------
# TEST 2: Active BUS_SEARCH missing travel_date -> "Tomorrow"
# ---------------------------------------------------------------------------
def test_test2_bus_search_missing_date_accepts_relative_tomorrow():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    # Reference date: 2026-09-26 -> Tomorrow is 2026-09-27
    base_dt = datetime(2026, 9, 26, 19, 0, 0)

    pi = PendingInteraction(
        goal_id="goal_bus_002",
        task_id="task_bus_002",
        original_request="find buses from Bangalore to Nellore",
        objective="Find available buses from Bangalore to Nellore",
        question="Which date would you like to travel?",
        missing_slots=["travel_date"],
        expected_input_types={"travel_date": "DATE"},
        next_expected_input="travel_date",
        action="bus_search",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn(
        "Tomorrow",
        source="VOICE",
        metadata={"base_date": base_dt}
    )

    assert dec.decision_type.value == "CONTINUE_TASK"
    assert dec.target_goal_id == "goal_bus_002"
    assert dec.filled_slots.get("travel_date") == "2026-09-27"


# ---------------------------------------------------------------------------
# TEST 3: Active BUS_SEARCH missing travel_date -> "Open Spotify" -> NEW_TASK
# ---------------------------------------------------------------------------
def test_test3_bus_search_not_hijacked_by_strong_command_open_spotify():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_bus_003",
        task_id="task_bus_003",
        original_request="find buses from Bangalore to Nellore",
        objective="Find available buses from Bangalore to Nellore",
        question="Which date would you like to travel?",
        missing_slots=["travel_date"],
        expected_input_types={"travel_date": "DATE"},
        next_expected_input="travel_date",
        action="bus_search",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Open Spotify", source="VOICE")

    # 1. New task created for Spotify
    assert dec.decision_type.value == "NEW_TASK"
    assert dec.intent_type == "open_app"
    assert dec.target_goal_id != "goal_bus_003"
    assert "travel_date" not in dec.filled_slots

    # 2. Bus search task remains active and resumable
    active = pim.get_active()
    assert active is not None
    assert active.goal_id == "goal_bus_003"


# ---------------------------------------------------------------------------
# TEST 4: Active WhatsApp task missing contact -> "Rahul"
# ---------------------------------------------------------------------------
def test_test4_active_whatsapp_missing_contact_accepts_rahul():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_004",
        task_id="task_wa_004",
        original_request="send a message",
        objective="Send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        expected_input_types={"contact": "CONTACT", "message": "TEXT"},
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Rahul", source="VOICE")

    assert dec.decision_type.value == "CONTINUE_TASK"
    assert dec.target_goal_id == "goal_wa_004"
    assert dec.filled_slots.get("contact") == "Rahul"


# ---------------------------------------------------------------------------
# TEST 5: Two active tasks both potentially match -> CLARIFICATION_REQUIRED
# ---------------------------------------------------------------------------
def test_test5_two_active_ambiguous_tasks_require_clarification():
    resolver = get_task_ownership_resolver()

    task_a = TaskContext(
        task_id="task_msg_a",
        goal_id="goal_msg_a",
        objective="Send WhatsApp message to Alice",
        original_request="Send WhatsApp message to Alice",
        prompt_question="What message would you like to send to Alice?",
        missing_slots=["message"],
        missing_inputs=["message"],
        expected_input_types={"message": "TEXT"},
        current_state="WAITING_FOR_USER"
    )

    task_b = TaskContext(
        task_id="task_msg_b",
        goal_id="goal_msg_b",
        objective="Send WhatsApp message to Bob",
        original_request="Send WhatsApp message to Bob",
        prompt_question="What message would you like to send to Bob?",
        missing_slots=["message"],
        missing_inputs=["message"],
        expected_input_types={"message": "TEXT"},
        current_state="WAITING_FOR_USER"
    )

    # User says "See you at the office" which matches TEXT slot for both tasks
    res = resolver.resolve_ownership(
        "See you at the office",
        active_candidates=[task_a, task_b]
    )

    assert res.decision == OwnershipDecision.CLARIFICATION_REQUIRED
    assert len(res.candidate_task_ids) == 2
    assert "task_msg_a" in res.candidate_task_ids
    assert "task_msg_b" in res.candidate_task_ids


# ---------------------------------------------------------------------------
# TEST 6: Active task completed -> do NOT attach
# ---------------------------------------------------------------------------
def test_test6_completed_task_does_not_absorb_input():
    resolver = get_task_ownership_resolver()

    completed_task = TaskContext(
        task_id="task_bus_completed",
        goal_id="goal_bus_completed",
        objective="Find available buses from Bangalore to Nellore",
        missing_slots=["travel_date"],
        expected_input_types={"travel_date": "DATE"},
        current_state="COMPLETED",
        resolved=True
    )

    res = resolver.resolve_ownership(
        "September 28th",
        active_candidates=[completed_task]
    )

    assert res.decision == OwnershipDecision.NO_MATCH


# ---------------------------------------------------------------------------
# TEST 7: Active task expired -> do NOT revive
# ---------------------------------------------------------------------------
def test_test7_expired_task_does_not_absorb_input():
    resolver = get_task_ownership_resolver()

    expired_task = TaskContext(
        task_id="task_bus_expired",
        goal_id="goal_bus_expired",
        objective="Find available buses from Bangalore to Nellore",
        missing_slots=["travel_date"],
        expected_input_types={"travel_date": "DATE"},
        current_state="WAITING_FOR_USER",
        created_at=time.time() - 400.0,
        expires_at=time.time() - 100.0
    )

    res = resolver.resolve_ownership(
        "Tomorrow",
        active_candidates=[expired_task]
    )

    assert res.decision == OwnershipDecision.NO_MATCH


# ---------------------------------------------------------------------------
# TEST 8: Structured date fact preservation
# ---------------------------------------------------------------------------
def test_test8_structured_date_fact_preservation():
    task_ctx = TaskContext(
        task_id="task_bus_fact",
        goal_id="goal_bus_fact",
        objective="Find available buses from Bangalore to Nellore",
        missing_slots=["travel_date"],
        expected_input_types={"travel_date": "DATE"},
        current_state="WAITING_FOR_USER"
    )

    # 1. Parse and validate "September 28th"
    is_valid, iso_date, slot_type = SlotValidator.validate_and_normalize(
        "September 28th",
        SlotType.DATE,
        base_date=datetime(2026, 9, 26)
    )
    assert is_valid is True
    assert iso_date == "2026-09-28"
    assert slot_type == "DATE"

    # 2. Authoritatively store in task context
    task_ctx.update_resolved_input("travel_date", iso_date)

    assert task_ctx.resolved_inputs["travel_date"] == "2026-09-28"
    assert task_ctx.known_entities["travel_date"] == "2026-09-28"
    assert "travel_date" not in task_ctx.missing_inputs
    assert "travel_date" not in task_ctx.missing_slots

    # 3. Serialization preserves authoritative value
    d = task_ctx.to_dict()
    assert d["resolved_inputs"]["travel_date"] == "2026-09-28"
    restored = TaskContext.from_dict(d)
    assert restored.resolved_inputs["travel_date"] == "2026-09-28"


# ---------------------------------------------------------------------------
# TEST 9: Goal completion criteria (Execution success != Goal success)
# ---------------------------------------------------------------------------
def test_test9_goal_completion_criteria_requires_verification():
    goal = Goal(
        goal_text="Find available buses from Bangalore to Nellore",
        status=GoalStatus.RUNNING
    )
    goal.execution_results.append({
        "step": "open_browser",
        "success": True,
        "verified": True,
        "output": "Browser opened"
    })
    # Search executed, but actual results unverified / unpresented
    goal.execution_results.append({
        "step": "browser_search",
        "success": True,
        "verified": False,
        "verification_status": "DELIVERY_UNVERIFIED",
        "output": "Search page submitted"
    })

    # Assert authoritative_result does not declare verified completion
    auth_res = goal.authoritative_result
    assert auth_res["result"]["verified"] is False
    assert auth_res["status"] != "SUCCEEDED"
    assert goal.status != GoalStatus.SUCCEEDED


# ---------------------------------------------------------------------------
# TEST 10: Natural continuation / feedback -> continues active bus task
# ---------------------------------------------------------------------------
def test_test10_user_feedback_continues_active_bus_task():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_bus_feedback",
        task_id="task_bus_feedback",
        original_request="find buses from Bangalore to Nellore tomorrow",
        objective="Find available buses from Bangalore to Nellore",
        question="Here are the bus search results.",
        missing_slots=[],
        known_entities={"origin": "Bangalore", "destination": "Nellore", "travel_date": "2026-09-27"},
        action="bus_search",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # User says "I didn't see any buses available."
    dec = orchestrator.process_turn("I didn't see any buses available.", source="VOICE")

    assert dec.decision_type.value == "CONTINUE_TASK"
    assert dec.target_goal_id == "goal_bus_feedback"
    assert "user_feedback" in dec.filled_slots or "feedback" in dec.filled_slots or dec.filled_slots


# ---------------------------------------------------------------------------
# TEST 11: Date revisions -> "What about the 29th?", "Actually make it September 30th"
# ---------------------------------------------------------------------------
def test_test11_date_revisions_update_task_context():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()
    base_dt = datetime(2026, 9, 26)

    pi = PendingInteraction(
        goal_id="goal_bus_rev",
        task_id="task_bus_rev",
        original_request="find buses from Bangalore to Nellore on September 28th",
        objective="Find available buses from Bangalore to Nellore",
        question="Looking for buses on September 28th.",
        missing_slots=["travel_date"],
        expected_input_types={"travel_date": "DATE"},
        known_entities={"origin": "Bangalore", "destination": "Nellore", "travel_date": "2026-09-28"},
        action="bus_search",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # 1. "What about the 29th?"
    dec1 = orchestrator.process_turn("What about the 29th?", source="VOICE", metadata={"base_date": base_dt})
    assert dec1.decision_type.value == "CONTINUE_TASK"
    assert dec1.target_goal_id == "goal_bus_rev"
    assert dec1.filled_slots.get("travel_date") == "2026-09-29"

    # 2. "Actually make it September 30th"
    dec2 = orchestrator.process_turn("Actually make it September 30th", source="VOICE", metadata={"base_date": base_dt})
    assert dec2.decision_type.value == "CONTINUE_TASK"
    assert dec2.target_goal_id == "goal_bus_rev"
    assert dec2.filled_slots.get("travel_date") == "2026-09-30"


# ---------------------------------------------------------------------------
# TEST 12: Vector search graceful degradation (Failure never breaks continuation)
# ---------------------------------------------------------------------------
def test_test12_vector_search_failure_never_breaks_task_continuation():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()
    base_dt = datetime(2026, 9, 26)

    pi = PendingInteraction(
        goal_id="goal_bus_no_vec",
        task_id="task_bus_no_vec",
        original_request="find buses from Bangalore to Nellore",
        objective="Find available buses from Bangalore to Nellore",
        question="Which date would you like to travel?",
        missing_slots=["travel_date"],
        expected_input_types={"travel_date": "DATE"},
        action="bus_search",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # Mock AI Gateway embeddings to raise an exception
    with patch("ai.gateway.generate_embeddings", side_effect=Exception("Vector database unreachable")):
        dec = orchestrator.process_turn("September 28th", source="VOICE", metadata={"base_date": base_dt})
        assert dec.decision_type.value == "CONTINUE_TASK"
        assert dec.target_goal_id == "goal_bus_no_vec"
        assert dec.filled_slots.get("travel_date") == "2026-09-28"
