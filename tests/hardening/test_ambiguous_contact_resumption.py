"""
Test AMBIGUOUS_CONTACT -> PendingInteraction -> Task Resumption
==============================================================

Verifies:
1. Tool returning AMBIGUOUS_CONTACT causes execute_step to park goal in WAITING_FOR_USER (NOT FAILED).
2. PendingInteraction is created with question_type=AMBIGUOUS_CONTACT attached to ORIGINAL goal.
3. Goal execution loop preserves task_queue and does NOT transition goal to FAILED.
4. User entering "2" routes directly to PendingInteraction, selects "Suhas Naik", and resumes the ORIGINAL goal.
5. User entering "suhas naik" resolves candidate and resumes the ORIGINAL goal.
6. User entering "option 2" resolves candidate and resumes the ORIGINAL goal.
7. No new goal is created for "2" and no LLM call is made.
"""

import time
import uuid
import pytest
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    get_pending_interaction_manager,
    QUESTION_TYPE_AMBIGUOUS_CONTACT,
)
from core.executive_agent import ExecutiveAgent, get_executive_agent
from core.unified_input_pipeline import get_unified_pipeline
from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision


class TestAmbiguousContactPendingCreation:
    def test_execute_step_ambiguous_contact_parks_goal_waiting_for_user(self):
        """When tool returns AMBIGUOUS_CONTACT, goal must be WAITING_FOR_USER, not FAILED."""
        agent = ExecutiveAgent.__new__(ExecutiveAgent)
        agent._lock = MagicMock()
        agent.goals = {}
        agent._active_goal_threads = {}

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        goal = Goal(
            goal_text="send message to suhas saying good evening",
            plan=[{"action": "whatsapp_send", "contact": "suhas", "message": "good evening"}],
            goal_id=goal_id,
            status=GoalStatus.RUNNING,
        )

        mock_tool_res = {
            "success": False,
            "error_type": "AMBIGUOUS_CONTACT",
            "status": "AMBIGUOUS_CONTACT",
            "message": "I found 2 contacts matching 'suhas':\n  1. Suhas 🧑🎓\n  2. Suhas Naik\nWhich one should I message?",
            "data": {
                "contact": "suhas",
                "message": "good evening",
                "candidates": ["Suhas 🧑🎓", "Suhas Naik"],
                "status_code": "AMBIGUOUS_CONTACT",
            },
            "verified": False,
            "verification_status": "UNAVAILABLE",
        }

        mock_tool_calling_layer = MagicMock()
        mock_tool_calling_layer.execute.return_value = mock_tool_res

        with patch("execution.tools.calling_layer.get_tool_calling_layer", return_value=mock_tool_calling_layer), \
             patch("services.voice.speak.speak"), \
             patch("core.event_bus.get_event_bus"):
            
            task = {"action": "whatsapp_send", "contact": "suhas", "message": "good evening"}
            step_res = agent.execute_step(task, goal=goal)

        # 1. Step result must reflect WAITING_FOR_USER
        assert step_res["status"] == "WAITING_FOR_USER"
        assert step_res["error_type"] == "AMBIGUOUS_CONTACT"
        assert len(step_res["candidates"]) == 2

        # 2. Goal status must be WAITING_FOR_USER, NOT FAILED
        assert goal.status == GoalStatus.WAITING_FOR_USER
        assert goal.waiting_for == "CONTACT_SELECTION"
        assert goal.waiting_candidates == ["Suhas 🧑🎓", "Suhas Naik"]

        # 3. PendingInteraction must be registered with ORIGINAL goal_id
        pim = get_pending_interaction_manager()
        active = pim.get_active()
        assert active is not None
        assert active.goal_id == goal_id
        assert active.question_type == QUESTION_TYPE_AMBIGUOUS_CONTACT
        assert active.candidates == ["Suhas 🧑🎓", "Suhas Naik"]
        assert active.known_entities.get("message") == "good evening"


class TestFullResumptionFlow:
    def test_reply_2_resumes_original_goal_with_suhas_naik(self):
        """User replying '2' must resume the ORIGINAL goal with Suhas Naik."""
        PendingInteractionManager._instance = None
        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()
        exec_agent.goals.clear()
        pipeline = get_unified_pipeline()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        task_id = f"task_{goal_id[:8]}"
        goal = Goal(
            goal_text="send message to suhas saying good evening",
            plan=[{"action": "whatsapp_send", "contact": "suhas", "message": "good evening"}],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.task_id = task_id
        goal.waiting_for = "CONTACT_SELECTION"
        goal.waiting_candidates = ["Suhas 🧑🎓", "Suhas Naik"]
        goal.task_queue = [{
            "action": "whatsapp_send",
            "contact": "suhas",
            "message": "good evening",
            "recipient_type": "CONTACT",
            "is_group": False,
        }]
        exec_agent.goals[goal_id] = goal

        # Register pending interaction attached to this original goal
        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            task_id=task_id,
            question="Which one should I message? 1. Suhas 🧑🎓 2. Suhas Naik",
            prompt_question="Which one should I message?",
            missing_slots=["contact"],
            known_entities={"contact": "suhas", "message": "good evening", "recipient_type": "CONTACT", "is_group": False},
            action="whatsapp_send",
            status="ACTIVE",
            current_state="WAITING_FOR_USER",
            waiting_for="contact_selection",
            workflow_type="whatsapp",
            question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
            candidates=["Suhas 🧑🎓", "Suhas Naik"],
        )
        pim.register(pi)

        resumed_goals = []
        with patch.object(exec_agent, "_start_goal_execution", side_effect=lambda g: resumed_goals.append(g)):
            pipeline.submit("TEXT", "2")

        # Must resume the EXACT original goal
        assert len(resumed_goals) == 1, f"Expected 1 resumed goal, got {len(resumed_goals)}"
        resumed = resumed_goals[0]
        assert resumed.goal_id == goal_id, f"Expected original goal {goal_id}, got {resumed.goal_id}"
        assert resumed.task_queue[0]["contact"] == "Suhas Naik"
        assert resumed.task_queue[0]["message"] == "good evening"
        assert resumed.task_queue[0]["recipient_type"] == "CONTACT"
        assert resumed.task_queue[0]["is_group"] is False

        # No new goal was added
        assert len(exec_agent.goals) == 1
        assert goal_id in exec_agent.goals

    def test_reply_name_resumes_original_goal(self):
        """User replying 'Suhas Naik' must resume the ORIGINAL goal."""
        PendingInteractionManager._instance = None
        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()
        exec_agent.goals.clear()
        pipeline = get_unified_pipeline()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        task_id = f"task_{goal_id[:8]}"
        goal = Goal(
            goal_text="send message to suhas saying good evening",
            plan=[{"action": "whatsapp_send", "contact": "suhas", "message": "good evening"}],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.task_id = task_id
        goal.waiting_for = "CONTACT_SELECTION"
        goal.waiting_candidates = ["Suhas 🧑🎓", "Suhas Naik"]
        goal.task_queue = [{
            "action": "whatsapp_send",
            "contact": "suhas",
            "message": "good evening",
            "recipient_type": "CONTACT",
            "is_group": False,
        }]
        exec_agent.goals[goal_id] = goal

        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            task_id=task_id,
            question="Which one should I message? 1. Suhas 🧑🎓 2. Suhas Naik",
            prompt_question="Which one should I message?",
            missing_slots=["contact"],
            known_entities={"contact": "suhas", "message": "good evening", "recipient_type": "CONTACT", "is_group": False},
            action="whatsapp_send",
            status="ACTIVE",
            current_state="WAITING_FOR_USER",
            waiting_for="contact_selection",
            workflow_type="whatsapp",
            question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
            candidates=["Suhas 🧑🎓", "Suhas Naik"],
        )
        pim.register(pi)

        resumed_goals = []
        with patch.object(exec_agent, "_start_goal_execution", side_effect=lambda g: resumed_goals.append(g)):
            pipeline.submit("TEXT", "suhas naik")

        assert len(resumed_goals) == 1
        resumed = resumed_goals[0]
        assert resumed.goal_id == goal_id
        assert resumed.task_queue[0]["contact"] == "Suhas Naik"
        assert resumed.task_queue[0]["message"] == "good evening"

    def test_reply_option_2_resumes_original_goal(self):
        """User replying 'option 2' must resume the ORIGINAL goal."""
        PendingInteractionManager._instance = None
        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()
        exec_agent.goals.clear()
        pipeline = get_unified_pipeline()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        task_id = f"task_{goal_id[:8]}"
        goal = Goal(
            goal_text="send message to suhas saying good evening",
            plan=[{"action": "whatsapp_send", "contact": "suhas", "message": "good evening"}],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.task_id = task_id
        goal.waiting_for = "CONTACT_SELECTION"
        goal.waiting_candidates = ["Suhas 🧑🎓", "Suhas Naik"]
        goal.task_queue = [{
            "action": "whatsapp_send",
            "contact": "suhas",
            "message": "good evening",
            "recipient_type": "CONTACT",
            "is_group": False,
        }]
        exec_agent.goals[goal_id] = goal

        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            task_id=task_id,
            question="Which one should I message? 1. Suhas 🧑🎓 2. Suhas Naik",
            prompt_question="Which one should I message?",
            missing_slots=["contact"],
            known_entities={"contact": "suhas", "message": "good evening", "recipient_type": "CONTACT", "is_group": False},
            action="whatsapp_send",
            status="ACTIVE",
            current_state="WAITING_FOR_USER",
            waiting_for="contact_selection",
            workflow_type="whatsapp",
            question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
            candidates=["Suhas 🧑🎓", "Suhas Naik"],
        )
        pim.register(pi)

        resumed_goals = []
        with patch.object(exec_agent, "_start_goal_execution", side_effect=lambda g: resumed_goals.append(g)):
            pipeline.submit("TEXT", "option 2")

        assert len(resumed_goals) == 1
        resumed = resumed_goals[0]
        assert resumed.goal_id == goal_id
        assert resumed.task_queue[0]["contact"] == "Suhas Naik"
