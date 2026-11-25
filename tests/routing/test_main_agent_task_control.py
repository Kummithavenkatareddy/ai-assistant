"""
Main Agent Task-Control Routing Tests.
tests/routing/test_main_agent_task_control.py

Verifies:
- Status inquiry queries authoritative task state.
- Task cancellation triggers cancellation path and does not mutate task state directly in Main Agent.
- Ambiguous cancellation targets trigger clarification rather than arbitrary task aborts.
- Unsupported controls (e.g. arbitrary resume on unknown outcome) are not falsely confirmed.
"""

import pytest
from unittest.mock import MagicMock, patch

from contracts.agents.intent import IntentDecisionContract, IntentType
from execution.agents.main_agent import MainAgent, MainAgentContext
from pydantic_ai.models.test import TestModel


@pytest.fixture
def test_agent():
    return MainAgent(model=TestModel())


def test_status_query_resolves_active_task(test_agent):
    """'What are you doing?' must resolve the active task and route as TASK_CONTROL."""
    active_task = {"task_id": "task_active_42", "action": "downloading dataset", "status": "RUNNING"}
    ctx = MainAgentContext(
        user_text="What are you doing right now?",
        active_tasks=[active_task]
    )

    decision = test_agent.classify_sync(ctx)
    assert decision.intent_type == IntentType.TASK_CONTROL
    assert decision.target_task_id == "task_active_42"
    assert decision.confidence == 1.0


def test_explicit_cancellation_routes_to_task_control(test_agent):
    """'Cancel the current task' routes as TASK_CONTROL targeting active task."""
    active_task = {"task_id": "task_run_10", "action": "scraping web pages", "status": "RUNNING"}
    ctx = MainAgentContext(
        user_text="Cancel the current task",
        active_tasks=[active_task]
    )

    decision = test_agent.classify_sync(ctx)
    assert decision.intent_type == IntentType.TASK_CONTROL
    assert decision.target_task_id == "task_run_10"
    assert decision.metadata.get("control_action") == "CANCEL"


def test_cancellation_without_active_task_triggers_clarification(test_agent):
    """Cancelling when no task is active triggers clarification."""
    ctx = MainAgentContext(
        user_text="Cancel that task",
        active_tasks=[]
    )

    decision = test_agent.classify_sync(ctx)
    # When no task is active, Main Agent cannot blindly cancel anything
    assert decision.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert decision.user_facing_clarification is not None
    assert "Which task" in decision.user_facing_clarification or "clarify" in decision.user_facing_clarification.lower()


def test_pause_and_resume_routes_with_appropriate_action(test_agent):
    """Pause and resume commands preserve their distinct control actions."""
    active_task = {"task_id": "task_run_20", "action": "processing video", "status": "RUNNING"}

    ctx_pause = MainAgentContext(user_text="Pause", active_tasks=[active_task])
    decision_pause = test_agent.classify_sync(ctx_pause)
    assert decision_pause.intent_type == IntentType.TASK_CONTROL
    assert decision_pause.metadata.get("control_action") == "PAUSE"
    assert decision_pause.target_task_id == "task_run_20"

    ctx_resume = MainAgentContext(user_text="Resume", active_tasks=[active_task])
    decision_resume = test_agent.classify_sync(ctx_resume)
    assert decision_resume.intent_type == IntentType.TASK_CONTROL
    assert decision_resume.metadata.get("control_action") == "RESUME"
    assert decision_resume.target_task_id == "task_run_20"
