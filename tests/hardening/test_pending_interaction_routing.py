"""
Pending Interaction Routing Hardening Tests
============================================

TEST 1  - Numeric ordinal routes to correct pending interaction
TEST 2  - Contact name routes to correct pending interaction
TEST 3  - Ordinal out of bounds does NOT resolve
TEST 4  - Explicit cancel clears pending interaction
TEST 5  - Expired PendingInteraction not returned by get_active()
TEST 6  - Only one active PendingInteraction per session
TEST 7  - Affirmative yes in CONFIRMATION context resolves confirmation
TEST 8  - New strong command supersedes pending interaction
TEST 9  - TailCallback updates goal status to COMPLETED after ACTION_IN_PROGRESS
TEST 10 - TailCallback updates goal status to FAILED on worker exception
TEST 11 - AMBIGUOUS_CONTACT fast-path does not fire for non-ambiguous interactions
TEST 12 - resume_goal_with_clarification selects contact and triggers execution
"""

import time
import threading
import uuid
import pytest
from typing import Optional, List, Dict, Any
from unittest.mock import MagicMock, patch


def _make_pending(
    goal_id="goal_test",
    candidates=None,
    question_type="AMBIGUOUS_CONTACT",
    missing_slots=None,
    question="Which contact did you mean?",
    workflow_type="whatsapp",
    waiting_for="contact_selection",
    current_state="WAITING_FOR_CONTACT_SELECTION",
    known_entities=None,
    session_id="default_session",
):
    from core.pending_interaction import PendingInteraction
    return PendingInteraction(
        goal_id=goal_id,
        task_id=f"task_{goal_id[:8]}",
        question=question,
        prompt_question=question,
        missing_slots=missing_slots or ["contact"],
        known_entities=known_entities or {"message": "hello", "contact": "Suha"},
        workflow_type=workflow_type,
        action="whatsapp_send",
        current_state=current_state,
        waiting_for=waiting_for,
        status="WAITING_FOR_USER",
        session_id=session_id,
        question_type=question_type,
        candidates=candidates or ["Suhas Naik", "Suha Sharma"],
    )


class TestNumericOrdinalRouting:
    def test_ordinal_2_resolves_second_candidate(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_ord", candidates=["Suhas Naik", "Suha Sharma"])
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("2", [pi])
        assert result.decision == OwnershipDecision.CONTINUE_TASK
        resolved = result.filled_slots.get("contact") or result.filled_slots.get("selected_contact")
        assert resolved == "Suha Sharma"
        assert "AMBIGUOUS_CONTACT_RESOLVED" in result.reason
        PendingInteractionManager._instance = None

    def test_ordinal_1_resolves_first_candidate(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_ord1", candidates=["Alice", "Bob"])
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("1", [pi])
        assert result.decision == OwnershipDecision.CONTINUE_TASK
        resolved = result.filled_slots.get("contact") or result.filled_slots.get("selected_contact")
        assert resolved == "Alice"
        PendingInteractionManager._instance = None

    def test_ordinal_word_second_resolves_second_candidate(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_word_ord", candidates=["Alice", "Bob"])
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("second", [pi])
        assert result.decision == OwnershipDecision.CONTINUE_TASK
        resolved = result.filled_slots.get("contact") or result.filled_slots.get("selected_contact")
        assert resolved == "Bob"
        PendingInteractionManager._instance = None


class TestContactNameRouting:
    def test_exact_name_match(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_name", candidates=["Suhas Naik", "Suha Sharma"])
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("Suhas Naik", [pi])
        assert result.decision == OwnershipDecision.CONTINUE_TASK
        resolved = result.filled_slots.get("contact") or result.filled_slots.get("selected_contact")
        assert resolved == "Suhas Naik"
        PendingInteractionManager._instance = None

    def test_partial_name_match(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_partial", candidates=["Suhas Naik", "Suha Sharma"])
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("Suhas", [pi])
        assert result.decision == OwnershipDecision.CONTINUE_TASK
        resolved = result.filled_slots.get("contact") or result.filled_slots.get("selected_contact")
        assert "Suhas" in resolved
        PendingInteractionManager._instance = None


class TestOrdinalOutOfBounds:
    def test_out_of_bounds_ordinal_no_match(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_oob", candidates=["Alice", "Bob"])
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("5", [pi])
        if result.decision == OwnershipDecision.CONTINUE_TASK:
            assert "AMBIGUOUS_CONTACT_RESOLVED" not in result.reason
        PendingInteractionManager._instance = None


class TestExplicitCancel:
    def test_cancel_clears_pending_interaction(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_cancel")
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("cancel", [pi])
        assert result.decision == OwnershipDecision.CANCEL_TASK
        PendingInteractionManager._instance = None

    def test_never_mind_clears_pending_interaction(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_nevermind")
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("never mind", [pi])
        assert result.decision == OwnershipDecision.CANCEL_TASK
        PendingInteractionManager._instance = None


class TestPendingInteractionExpiry:
    def test_expired_interaction_not_returned(self):
        from core.pending_interaction import get_pending_interaction_manager, PendingInteractionManager
        PendingInteractionManager._instance = None
        pim = get_pending_interaction_manager()
        pi = _make_pending(goal_id="goal_expired")
        pi.expires_at = time.time() - 1.0
        pim.register(pi)
        active = pim.get_active()
        assert active is None or active.goal_id != "goal_expired"
        PendingInteractionManager._instance = None

    def test_non_expired_interaction_is_returned(self):
        from core.pending_interaction import get_pending_interaction_manager, PendingInteractionManager
        PendingInteractionManager._instance = None
        pim = get_pending_interaction_manager()
        pi = _make_pending(goal_id="goal_valid")
        pi.expires_at = time.time() + 300.0
        pim.register(pi)
        active = pim.get_active()
        assert active is not None
        assert active.goal_id == "goal_valid"
        PendingInteractionManager._instance = None


class TestSingleActivePendingInteraction:
    def test_second_registration_replaces_first(self):
        from core.pending_interaction import get_pending_interaction_manager, PendingInteractionManager
        PendingInteractionManager._instance = None
        pim = get_pending_interaction_manager()
        pi1 = _make_pending(goal_id="goal_first")
        pi2 = _make_pending(goal_id="goal_second")
        pim.register(pi1)
        assert pim.get_active().goal_id == "goal_first"
        pim.register(pi2)
        active = pim.get_active()
        assert active is not None
        assert active.goal_id == "goal_second"
        PendingInteractionManager._instance = None


class TestAffirmativeConfirmation:
    def test_yes_resolves_confirmation(self):
        from core.pending_interaction import PendingInteraction, PendingInteractionManager, QUESTION_TYPE_CONFIRMATION
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = PendingInteraction(
            goal_id="goal_confirm",
            task_id="task_confirm",
            question="confirm to send message",
            prompt_question="confirm to send message",
            missing_slots=["confirmation"],
            known_entities={"contact": "Alice", "message": "hello", "suggested_contact": "Alice"},
            workflow_type="whatsapp",
            action="whatsapp_send",
            current_state="WAITING_CONFIRMATION",
            waiting_for="confirmation",
            status="WAITING_FOR_USER",
            session_id="default_session",
            question_type=QUESTION_TYPE_CONFIRMATION,
            candidates=[],
        )
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("yes", [pi])
        assert result.decision == OwnershipDecision.CONTINUE_TASK
        assert result.filled_slots.get("confirmed") is True or result.filled_slots.get("contact") == "Alice"
        PendingInteractionManager._instance = None

    def test_no_cancels_confirmation(self):
        from core.pending_interaction import PendingInteraction, PendingInteractionManager, QUESTION_TYPE_CONFIRMATION
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = PendingInteraction(
            goal_id="goal_confirm_no",
            task_id="task_confirm_no",
            question="confirm to send message to group",
            prompt_question="confirm to send message to group",
            missing_slots=["confirmation"],
            known_entities={"contact": "College Group", "message": "hello", "suggested_contact": "College Group"},
            workflow_type="whatsapp",
            action="whatsapp_send",
            current_state="WAITING_CONFIRMATION",
            waiting_for="confirmation",
            status="WAITING_FOR_USER",
            session_id="default_session",
            question_type=QUESTION_TYPE_CONFIRMATION,
            candidates=[],
        )
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("no", [pi])
        assert result.decision == OwnershipDecision.CANCEL_TASK
        PendingInteractionManager._instance = None


class TestNewCommandSupersedesPending:
    def test_open_spotify_routes_as_new_task(self):
        from core.pending_interaction import PendingInteractionManager
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = _make_pending(goal_id="goal_wa", candidates=["Alice", "Bob"])
        resolver = get_task_ownership_resolver()
        with patch("core.orchestrator.get_orchestrator") as mock_get_orch:
            mock_orch = MagicMock()
            mock_orch.is_new_command.return_value = (True, "FAST_ROUTER_OPEN_APP", {"intent_type": "open_app"})
            mock_get_orch.return_value = mock_orch
            result = resolver.resolve_ownership("open Spotify", [pi])
        assert result.decision == OwnershipDecision.NEW_TASK
        PendingInteractionManager._instance = None


class TestTailCallbackSuccess:
    def test_tail_callback_completes_goal_on_success(self):
        from core.goal import Goal, GoalStatus
        from core.executive_agent import ExecutiveAgent
        agent = ExecutiveAgent.__new__(ExecutiveAgent)
        agent._lock = threading.RLock()
        agent.goals = {}
        agent._active_goal_threads = {}
        goal = Goal(
            goal_text="send WhatsApp message to Alice",
            plan=[{"action": "whatsapp_send", "contact": "Alice", "message": "hi"}],
            goal_id=f"goal_{uuid.uuid4().hex[:8]}",
            status="RUNNING",
        )
        result_container = {}
        done_evt = threading.Event()
        def _worker():
            time.sleep(0.02)
            result_container["res"] = {
                "success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED", "summary": {"success": True},
            }
            done_evt.set()
        wt = threading.Thread(target=_worker, daemon=True)
        wt.start()
        done_evt.wait(timeout=2.0)

        mock_speech = MagicMock()
        def _speak_and_set(msg, event=None, **kw):
            if event is not None:
                event.set()
        mock_speech.speak = _speak_and_set

        mock_conv_mgr = MagicMock()
        mock_conv_mgr.generate_execution_response.return_value = "Message sent to Alice."
        mock_event_bus = MagicMock()

        with patch("services.assistant_manager.assistant") as mock_ast, \
             patch("core.conversation_manager.get_conversation_manager", return_value=mock_conv_mgr), \
             patch("core.event_bus.get_event_bus", return_value=mock_event_bus):
            mock_ast.speech = mock_speech
            agent._run_tail_callback(
                goal=goal, worker_thread=wt, result_container=result_container,
                acquired_locks=[], tracking_task_str="whatsapp_send",
                action_name="whatsapp_send", params={"contact": "Alice", "message": "hi"},
            )
        assert goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED")


class TestTailCallbackFailure:
    def test_tail_callback_fails_goal_on_exception(self):
        from core.goal import Goal, GoalStatus
        from core.executive_agent import ExecutiveAgent
        agent = ExecutiveAgent.__new__(ExecutiveAgent)
        agent._lock = threading.RLock()
        agent.goals = {}
        agent._active_goal_threads = {}
        goal = Goal(
            goal_text="send WhatsApp message to Bob",
            plan=[{"action": "whatsapp_send", "contact": "Bob", "message": "test"}],
            goal_id=f"goal_{uuid.uuid4().hex[:8]}",
            status="RUNNING",
        )
        result_container = {"exc": RuntimeError("UIA connection lost")}
        wt = threading.Thread(target=lambda: None, daemon=True)
        wt.start()
        wt.join(timeout=1.0)

        mock_speech = MagicMock()
        def _speak_and_set(msg, event=None, **kw):
            if event is not None:
                event.set()
        mock_speech.speak = _speak_and_set

        mock_conv_mgr = MagicMock()
        mock_conv_mgr.generate_execution_response.return_value = "Failed to send WhatsApp message."
        mock_event_bus = MagicMock()

        with patch("services.assistant_manager.assistant") as mock_ast, \
             patch("core.conversation_manager.get_conversation_manager", return_value=mock_conv_mgr), \
             patch("core.event_bus.get_event_bus", return_value=mock_event_bus):
            mock_ast.speech = mock_speech
            agent._run_tail_callback(
                goal=goal, worker_thread=wt, result_container=result_container,
                acquired_locks=[], tracking_task_str="whatsapp_send",
                action_name="whatsapp_send", params={"contact": "Bob", "message": "test"},
            )
        assert goal.status in (GoalStatus.FAILED, "FAILED")


class TestNoFastPathForNonAmbiguous:
    def test_numeric_does_not_resolve_as_contact_for_missing_param(self):
        from core.pending_interaction import PendingInteraction, PendingInteractionManager, QUESTION_TYPE_MISSING_PARAMETER
        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        PendingInteractionManager._instance = None
        pi = PendingInteraction(
            goal_id="goal_missing_param", task_id="task_missing",
            question="How many messages?", prompt_question="How many messages?",
            missing_slots=["limit"], known_entities={},
            workflow_type="whatsapp_read", action="whatsapp_read",
            current_state="WAITING_FOR_USER", waiting_for="limit",
            status="WAITING_FOR_USER", session_id="default_session",
            question_type=QUESTION_TYPE_MISSING_PARAMETER, candidates=[],
        )
        resolver = get_task_ownership_resolver()
        result = resolver.resolve_ownership("2", [pi])
        if result.decision == OwnershipDecision.CONTINUE_TASK:
            assert result.slot_type != "CONTACT_SELECTION"
        PendingInteractionManager._instance = None


class TestResumeGoalWithContactSelection:
    def test_resume_with_selected_contact_restarts_goal(self):
        from core.goal import Goal
        from core.executive_agent import ExecutiveAgent
        from core.pending_interaction import PendingInteractionManager, get_pending_interaction_manager

        PendingInteractionManager._instance = None
        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        goal = Goal(
            goal_text="send message to Suha on whatsapp saying hello",
            plan=[{"action": "whatsapp_send", "contact": "Suha", "message": "hello"}],
            goal_id=goal_id, status="WAITING_FOR_CONTACT_SELECTION",
        )
        goal.waiting_for = "CONTACT_SELECTION"
        goal.waiting_candidates = ["Suhas Naik", "Suha Sharma"]
        goal.task_queue = [{"action": "whatsapp_send", "contact": "Suha", "message": "hello"}]

        pim = get_pending_interaction_manager()
        pi = _make_pending(
            goal_id=goal_id,
            candidates=["Suhas Naik", "Suha Sharma"],
            known_entities={"contact": "Suha", "message": "hello"},
        )
        pim.register(pi)

        agent = ExecutiveAgent.__new__(ExecutiveAgent)
        agent._lock = threading.RLock()
        agent.goals = {goal_id: goal}
        agent._active_goal_threads = {}
        agent._planner_cache = {}
        agent._task_resource_locks = {}
        agent._current_running_goal_id = None

        started_goals = []
        def _mock_start(g):
            started_goals.append(g)

        with patch.object(agent, "_start_goal_execution", side_effect=_mock_start):
            result = agent.resume_goal_with_clarification(
                goal_id=goal_id,
                filled_slots={"selected_contact": "Suhas Naik", "contact": "Suhas Naik"},
                follow_up_text="Suhas Naik",
            )

        assert result is True
        assert len(started_goals) == 1
        restarted = started_goals[0]
        assert restarted.task_queue
        first_task = restarted.task_queue[0]
        assert isinstance(first_task, dict)
        assert first_task.get("contact") == "Suhas Naik"
        assert first_task.get("message") == "hello"
        PendingInteractionManager._instance = None


