"""
Comprehensive Test Suite for R2 — Session, Conversation Context & Task Context Hardening.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.session.manager import SessionManager
from core.session.context import SessionContext, TurnContext, TaskContext as ToolTaskContext
from core.task_context import TaskContext
from core.task_context_index import TaskContextIndex, get_task_context_index
from core.pending_interaction import PendingInteraction, PendingInteractionManager, get_pending_interaction_manager
from core.task_ownership_resolver import TaskOwnershipResolver, OwnershipDecision
from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.task_scheduler import get_task_scheduler
from contracts.execution_identity import (
    ExecutionIdentity,
    generate_session_id,
    generate_turn_id,
    generate_request_id,
    generate_task_id,
    generate_goal_id,
    generate_execution_id,
)
from services.voice.conversation_session import ConversationSession, ConversationSessionState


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
    """Validate scenarios 1 to 8 mandated by R2 specifications."""

    def test_scenario_1_follow_up_continuation(self):
        """Scenario 1: User says 'Open Spotify' -> completed -> 'Play something' follow-up."""
        orch = get_orchestrator()
        # Turn 1: Open Spotify
        dec1 = orch.process_turn("open spotify", source="TEXT", metadata={"session_id": "sess_s1"})
        assert dec1.decision_type == OrchestrationDecisionType.NEW_TASK

        # Turn 2: Follow-up command "play songs"
        dec2 = orch.process_turn("play songs", source="TEXT", metadata={"session_id": "sess_s1"})
        assert dec2.decision_type == OrchestrationDecisionType.NEW_TASK
        assert "spotify" in str(dec2.plan).lower() or dec2.intent_type == "spotify_compound_play"

    def test_scenario_2_slot_filling_date(self):
        """Scenario 2: User says 'Search buses to Bangalore' -> asks date -> 'Tomorrow' fills slot."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        # Register pending bus search task waiting for travel_date
        pending_bus = PendingInteraction(
            goal_id="goal_bus_101",
            task_id="task_bus_101",
            session_id="sess_s2",
            original_request="Search buses to Bangalore",
            question="Which date would you like to travel?",
            missing_slots=["travel_date"],
            missing_inputs=["travel_date"],
            waiting_for="travel_date",
            expected_input_types={"travel_date": "DATE"},
            workflow_type="BUS_SEARCH",
        )
        pim.register(pending_bus)

        # User responds "Tomorrow"
        decision = orch.process_turn(
            "Tomorrow",
            source="TEXT",
            metadata={"session_id": "sess_s2"},
        )
        assert decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
        assert decision.target_goal_id == "goal_bus_101"
        assert "travel_date" in decision.filled_slots
        assert decision.filled_slots["travel_date"] is not None

    def test_scenario_3_contact_selection(self):
        """Scenario 3: User says 'Send Rahul a message' -> asks which Rahul -> 'Rahul Kumar'."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        pending_contact = PendingInteraction(
            goal_id="goal_wa_202",
            task_id="task_wa_202",
            session_id="sess_s3",
            original_request="Send Rahul a message",
            question="Did you mean Rahul Kumar or Rahul Sharma?",
            missing_slots=["contact"],
            missing_inputs=["contact"],
            waiting_for="contact",
            expected_input_types={"contact": "CONTACT"},
            workflow_type="WHATSAPP",
        )
        pim.register(pending_contact)

        # User responds "Rahul Kumar"
        decision = orch.process_turn(
            "Rahul Kumar",
            source="TEXT",
            metadata={"session_id": "sess_s3"},
        )
        assert decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
        assert decision.target_goal_id == "goal_wa_202"
        assert decision.filled_slots.get("contact") == "Rahul Kumar"

    def test_scenario_4_strong_new_command_override(self):
        """Scenario 4: Active task exists -> user says 'Open Notepad' -> creates new task."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        # Active pending task
        pending_task = PendingInteraction(
            goal_id="goal_active_303",
            task_id="task_active_303",
            session_id="sess_s4",
            original_request="Search flights",
            question="Which city?",
            missing_slots=["destination"],
            waiting_for="destination",
        )
        pim.register(pending_task)

        # User interrupts with strong new command
        decision = orch.process_turn(
            "Open Notepad",
            source="TEXT",
            metadata={"session_id": "sess_s4"},
        )
        # Must NOT capture into flight search
        assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
        assert decision.target_goal_id != "goal_active_303"
        assert decision.command.lower() == "open notepad"

    def test_scenario_5_session_isolation_in_orchestrator(self):
        """Scenario 5: Session A active task -> Session B command does not inherit Session A task context."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        # Session A pending interaction
        pending_a = PendingInteraction(
            goal_id="goal_sess_a",
            task_id="task_sess_a",
            session_id="sess_A",
            original_request="Search flights",
            question="Which date?",
            missing_slots=["travel_date"],
            waiting_for="travel_date",
            expected_input_types={"travel_date": "DATE"},
        )
        pim.register(pending_a)

        # Session B sends "Tomorrow"
        dec_b = orch.process_turn(
            "Tomorrow",
            source="TEXT",
            metadata={"session_id": "sess_B"},
        )
        # Session B must NOT continue Session A's task
        assert dec_b.target_goal_id != "goal_sess_a"
        assert dec_b.decision_type != OrchestrationDecisionType.CONTINUE_TASK

    def test_scenario_6_completed_task_does_not_capture_new_command(self):
        """Scenario 6: Completed task cannot capture subsequent new user command."""
        orch = get_orchestrator()
        pim = get_pending_interaction_manager()
        pim.clear()

        # Task resolved / completed
        pending = PendingInteraction(
            goal_id="goal_done",
            task_id="task_done",
            session_id="sess_s6",
            status="COMPLETED",
            resolved=True,
        )
        pim.register(pending)
        pim.resolve("goal_done", session_id="sess_s6")

        # New user turn
        dec = orch.process_turn(
            "open calculator",
            source="TEXT",
            metadata={"session_id": "sess_s6"},
        )
        assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
        assert dec.target_goal_id != "goal_done"

    def test_scenario_7_task_retry_identity_preservation(self):
        """Scenario 7: Task execution retry preserves task_id, goal_id, request_id, session_id."""
        orch = get_orchestrator()
        # Record a failed retryable task in orchestrator
        orch.record_retryable_task(
            task_id="task_retry_777",
            goal_id="goal_retry_777",
            action={"action": "open_app", "target": "notepad"},
            command="open notepad",
            plan=[{"action": "open_app", "target": "notepad"}],
        )

        dec = orch.process_turn(
            "retry",
            source="TEXT",
            metadata={"session_id": "sess_s7"},
        )
        assert dec.decision_type == OrchestrationDecisionType.CONTINUE_TASK
        assert dec.target_task_id == "task_retry_777"
        assert dec.target_goal_id == "goal_retry_777"
        assert dec.metadata.get("is_retry") is True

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
