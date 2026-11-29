"""
Comprehensive Test Suite for R2 — Session, Conversation Context & Task Context Hardening.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from interaction.sessions.manager import SessionManager
from interaction.sessions.context import SessionContext, TurnContext, TaskContext as ToolTaskContext
from core.task_context import TaskContext
from core.task_context_index import TaskContextIndex, get_task_context_index
from interaction.pending.pending_interaction import PendingInteraction, PendingInteractionManager, get_pending_interaction_manager
from interaction.routing.task_ownership import TaskOwnershipResolver, OwnershipDecision
from orchestration.orchestrator import get_orchestrator
from contracts.execution_identity import (
    ExecutionIdentity,
    generate_session_id,
    generate_turn_id,
    generate_request_id,
    generate_task_id,
    generate_goal_id,
    generate_execution_id,
)
from interaction.voice.session import ConversationSession, ConversationSessionState


class TestSessionLifecycleAndIdentity:
    """Verify session lifecycle, session_id stability, and canonical identity contracts."""

    def test_session_manager_lifecycle_and_turn_tracking(self):
        """Verify session creation, turn addition, completion, and session retrieval."""
        sm = SessionManager()
        sess_a = sm.create_session()
        assert sess_a.session_id.startswith("sess_")

        # Start turn
        turn_1 = sm.start_turn("open spotify", session_id=sess_a.session_id)
        assert turn_1.session_id == sess_a.session_id
        assert turn_1.turn_id.startswith("turn_")
        assert turn_1.user_input == "open spotify"
        assert turn_1.completed is False

        # Complete turn
        completed_turn = sm.complete_turn(
            turn_id=turn_1.turn_id,
            response_text="Opening Spotify.",
            session_id=sess_a.session_id,
        )
        assert completed_turn is not None
        assert completed_turn.completed is True
        assert completed_turn.response_text == "Opening Spotify."

        # Verify multi-turn continuity under same session_id
        turn_2 = sm.start_turn("play some jazz", session_id=sess_a.session_id)
        assert turn_2.session_id == sess_a.session_id
        assert turn_2.turn_id != turn_1.turn_id

        assert len(sess_a.recent_turns) == 2

    def test_session_id_stability_across_voice_session(self):
        """Verify voice ConversationSession maintains stable session_id across turns."""
        vs = ConversationSession()
        initial_sess_id = vs.session_id
        assert initial_sess_id.startswith("sess_")

        # Simulate turn 1
        vs._set_state(ConversationSessionState.ACTIVE_LISTENING)
        vs._set_state(ConversationSessionState.PROCESSING)
        vs._on_tts_completed("TTS_COMPLETED", {})
        assert vs.session_id == initial_sess_id

        # Simulate turn 2
        vs._set_state(ConversationSessionState.ACTIVE_LISTENING)
        vs._set_state(ConversationSessionState.PROCESSING)
        vs._on_tts_completed("TTS_COMPLETED", {})
        assert vs.session_id == initial_sess_id

    def test_execution_identity_and_retry_attempt_continuity(self):
        """Verify retry preserves session, turn, request, task, and goal identity while advancing execution_id."""
        sess_id = generate_session_id()
        turn_id = generate_turn_id()
        req_id = generate_request_id()
        task_id = generate_task_id()
        goal_id = generate_goal_id()

        # Attempt 1
        exec_1 = ExecutionIdentity(
            session_id=sess_id,
            turn_id=turn_id,
            request_id=req_id,
            task_id=task_id,
            goal_id=goal_id,
            execution_id=generate_execution_id(),
            attempt_number=1,
        )
        assert exec_1.attempt_number == 1
        assert exec_1.execution_id.startswith("exec_")

        # Retry (Attempt 2)
        exec_2 = ExecutionIdentity(
            session_id=exec_1.session_id,
            turn_id=exec_1.turn_id,
            request_id=exec_1.request_id,
            task_id=exec_1.task_id,
            goal_id=exec_1.goal_id,
            execution_id=generate_execution_id(),
            attempt_number=exec_1.attempt_number + 1,
        )
        # Authoritative identities remain identical
        assert exec_2.session_id == exec_1.session_id
        assert exec_2.turn_id == exec_1.turn_id
        assert exec_2.request_id == exec_1.request_id
        assert exec_2.task_id == exec_1.task_id
        assert exec_2.goal_id == exec_1.goal_id
        # Execution attempt advances
        assert exec_2.attempt_number == 2
        assert exec_2.execution_id != exec_1.execution_id


class TestSessionIsolationAndPendingInteractions:
    """Verify session isolation in pending interactions and task indexing."""

    def test_multi_session_pending_interaction_isolation(self):
        """Verify Session A and Session B pending interactions do not cross-contaminate."""
        pim = get_pending_interaction_manager()
        pim.clear()

        # Session A registers clarification
        int_a = PendingInteraction(
            goal_id="goal_session_a",
            session_id="sess_alpha",
            question="Which date would you like to travel?",
            missing_slots=["travel_date"],
            waiting_for="travel_date",
            expected_input_types={"travel_date": "DATE"},
        )
        pim.register(int_a)

        # Session B queries active pending interaction
        active_b = pim.get_active(session_id="sess_beta")
        assert active_b is None

        # Session A queries active pending interaction
        active_a = pim.get_active(session_id="sess_alpha")
        assert active_a is not None
        assert active_a.goal_id == "goal_session_a"

        # Resolving Session A clears it without affecting Session B
        pim.resolve("goal_session_a", session_id="sess_alpha")
        assert pim.get_active(session_id="sess_alpha") is None

    def test_task_context_index_session_isolation(self):
        """Verify TaskContextIndex only returns candidate tasks belonging to the requested session."""
        index = get_task_context_index()
        task_a = TaskContext(
            task_id="task_alpha",
            goal_id="goal_alpha",
            session_id="sess_alpha",
            original_request="find buses to Bangalore",
            waiting_for="travel_date",
            missing_inputs=["travel_date"],
            current_state="WAITING_FOR_USER",
        )
        index.index_task(task_a, generate_embed=False)

        # Search from Session B
        results_b = index.search_candidates("tomorrow", session_id="sess_beta")
        assert len(results_b) == 0

        # Search from Session A
        results_a = index.search_candidates("Bangalore buses", session_id="sess_alpha")
        assert len(results_a) > 0
        assert results_a[0][0] == "task_alpha"

        # Cleanup
        index.remove_task("task_alpha")


class TestRequiredBehaviorScenarios:
    """Validate scenarios 1 to 8 mandated by R2 specifications on canonical components."""

    def test_scenario_1_follow_up_continuation(self):
        """Scenario 1: 'Open Spotify' -> 'Play songs' classified deterministically as new commands."""
        orch = get_orchestrator()
        is_cmd1, _, data1 = orch.is_new_command("open spotify")
        assert is_cmd1 is True
        assert data1.get("intent_type") in ("open_app", "open_spotify")

        is_cmd2, _, data2 = orch.is_new_command("play songs")
        assert is_cmd2 is True
        assert "spotify" in str(data2.get("plan", [])).lower() or "spotify" in str(data2.get("intent_type", "")).lower()

    def test_scenario_2_slot_filling_date(self):
        """Scenario 2: User says 'Search buses to Bangalore' -> asks date -> 'Tomorrow' fills slot."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        pending_bus = PendingInteraction(
            goal_id="goal_bus_101",
            task_id="task_bus_101",
            session_id="default_session",
            original_request="Search buses to Bangalore",
            question="Which date would you like to travel?",
            missing_slots=["travel_date"],
            missing_inputs=["travel_date"],
            waiting_for="travel_date",
            expected_input_types={"travel_date": "DATE"},
            workflow_type="BUS_SEARCH",
            status="WAITING_FOR_USER",
        )
        pim.register(pending_bus)

        belongs, filled_slots, _ = orch.evaluate_task_ownership("Tomorrow", task_context=pending_bus)
        assert belongs is True
        assert "travel_date" in filled_slots
        assert filled_slots["travel_date"] is not None

    def test_scenario_3_contact_selection(self):
        """Scenario 3: User says 'Send Rahul a message' -> asks which Rahul -> 'Rahul Kumar'."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        pending_contact = PendingInteraction(
            goal_id="goal_wa_202",
            task_id="task_wa_202",
            session_id="default_session",
            original_request="Send Rahul a message",
            question="Did you mean Rahul Kumar or Rahul Sharma?",
            missing_slots=["contact"],
            missing_inputs=["contact"],
            waiting_for="contact",
            expected_input_types={"contact": "CONTACT"},
            workflow_type="WHATSAPP",
            status="WAITING_FOR_USER",
        )
        pim.register(pending_contact)

        belongs, filled_slots, _ = orch.evaluate_task_ownership("Rahul Kumar", task_context=pending_contact)
        assert belongs is True
        assert filled_slots.get("contact") == "Rahul Kumar"

    def test_scenario_4_strong_new_command_override(self):
        """Scenario 4: Active task exists -> user says 'Open Notepad' -> recognized as new command override."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        pending_task = PendingInteraction(
            goal_id="goal_active_303",
            task_id="task_active_303",
            session_id="sess_s4",
            original_request="Search flights",
            question="Which city?",
            missing_slots=["destination"],
            waiting_for="destination",
            status="WAITING_FOR_USER",
        )
        pim.register(pending_task)

        res = TaskOwnershipResolver().resolve_ownership("Open Notepad", [pending_task])
        assert res.decision == OwnershipDecision.NEW_TASK
        assert res.target_goal_id != "goal_active_303"

    def test_scenario_5_session_isolation_in_orchestrator(self):
        """Scenario 5: Session A active task -> Session B does not inherit Session A active pending interaction."""
        pim = get_pending_interaction_manager()
        pim.clear()

        pending_a = PendingInteraction(
            goal_id="goal_sess_a",
            task_id="task_sess_a",
            session_id="sess_A",
            original_request="Search flights",
            question="Which date?",
            missing_slots=["travel_date"],
            waiting_for="travel_date",
            expected_input_types={"travel_date": "DATE"},
            status="WAITING_FOR_USER",
        )
        pim.register(pending_a)

        assert pim.get_active(session_id="sess_A") is not None
        assert pim.get_active(session_id="sess_B") is None

    def test_scenario_6_completed_task_does_not_capture_new_command(self):
        """Scenario 6: Completed/resolved task cannot capture subsequent user command."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        pending = PendingInteraction(
            goal_id="goal_done",
            task_id="task_done",
            session_id="sess_s6",
            status="COMPLETED",
            resolved=True,
        )
        pim.register(pending)
        pim.resolve("goal_done", session_id="sess_s6")

        belongs, _, _ = orch.evaluate_task_ownership("open calculator", task_context=pending)
        assert belongs is False
        assert pim.get_active(session_id="sess_s6") is None

    def test_scenario_7_task_retry_identity_preservation(self):
        """Scenario 7: Recording a retryable task preserves task_id, goal_id, and plan."""
        orch = get_orchestrator()
        orch.record_retryable_task(
            task_id="task_retry_777",
            goal_id="goal_retry_777",
            action={"action": "open_app", "target": "notepad"},
            command="open notepad",
            plan=[{"action": "open_app", "target": "notepad"}],
        )
        assert orch._retryable_task is not None
        assert orch._retryable_task["task_id"] == "task_retry_777"
        assert orch._retryable_task["goal_id"] == "goal_retry_777"

    def test_scenario_8_stale_task_completion_protection(self):
        """Scenario 8: Old task completion event cannot mutate a newer turn or session."""
        session = ConversationSession()
        session._set_state(ConversationSessionState.PROCESSING)
        session._active_request_id = "req_new_2026"

        with patch("services.tts_service.get_tts_service") as mock_tts:
            mock_inst = MagicMock()
            mock_inst.is_speaking_or_queued.return_value = False
            mock_tts.return_value = mock_inst

            # Stale completion from older request
            session._on_task_finished("TASK_COMPLETED", {"request_id": "req_old_1999"})
            # Should remain in PROCESSING because req_id was mismatched
            assert session.state == ConversationSessionState.PROCESSING

            # Matching completion event
            session._on_task_finished("TASK_COMPLETED", {"request_id": "req_new_2026"})
            assert session.state == ConversationSessionState.WAITING_FOR_USER
