"""
Main Agent Intent Classification and Task Routing Tests.
tests/routing/test_main_agent_intent.py

Verifies:
- Accurate classification of CHAT, ACTIONABLE_TASK, TASK_CONTROL, TASK_MODIFICATION, CLARIFICATION_REQUIRED, IGNORE.
- Security boundary: Main Agent never executes tools and is_authorization is strictly False.
- Context-aware follow-up resolution: task modification vs independent chat during active tasks.
- Ambiguous requests trigger clarification rather than arbitrary task creation.
"""

import pytest
from typing import Dict, Any, List

from contracts.agents.intent import IntentDecisionContract, IntentType
from execution.agents.main_agent import MainAgent, MainAgentContext
from pydantic_ai.models.test import TestModel


@pytest.fixture
def test_agent():
    return MainAgent(model=TestModel())


def test_main_agent_empty_and_noise_classified_as_ignore(test_agent):
    """Empty strings and STT noise tokens must classify as IGNORE with confidence 1.0."""
    noise_samples = ["", "   ", "[noise]", "[silence]", "..."]
    for sample in noise_samples:
        ctx = MainAgentContext(user_text=sample)
        decision = test_agent.classify_sync(ctx)
        assert decision.intent_type == IntentType.IGNORE
        assert decision.confidence == 1.0
        assert decision.is_authorization is False


def test_main_agent_greetings_and_chit_chat_classified_as_chat(test_agent):
    """Greetings, compliments, and jokes must classify as CHAT."""
    greetings = [
        "Hello",
        "Hey Sam, good morning!",
        "How are you doing today?",
        "Tell me a joke",
        "Thanks, you're awesome!",
    ]
    for text in greetings:
        ctx = MainAgentContext(user_text=text)
        decision = test_agent.classify_sync(ctx)
        assert decision.intent_type == IntentType.CHAT
        assert decision.confidence >= 0.95
        assert decision.is_authorization is False


def test_main_agent_knowledge_questions_classified_as_chat(test_agent):
    """Conceptual explanations and knowledge queries must classify as CHAT."""
    questions = [
        "What is machine learning?",
        "Explain how TCP works under the hood",
        "What's the difference between RAM and ROM?",
        "Tell me about the history of quantum computing",
        "Why is the sky blue?",
        "Who invented the Python programming language?",
        "Compare synchronous and asynchronous programming",
    ]
    for q in questions:
        ctx = MainAgentContext(user_text=q)
        decision = test_agent.classify_sync(ctx)
        assert decision.intent_type == IntentType.CHAT
        assert decision.confidence >= 0.95
        assert decision.is_authorization is False


def test_main_agent_unambiguous_action_classified_as_actionable_task(test_agent):
    """Direct application launches and desktop actions must classify as ACTIONABLE_TASK."""
    actions = [
        "Open Spotify",
        "Launch VS Code",
        "Start Chrome",
        "Open notepad and calculator",
        "Create a folder on my desktop",
        "Play workout playlist on Spotify",
        "Volume up",
        "Send a message to Rahul on WhatsApp",
    ]
    for act in actions:
        ctx = MainAgentContext(user_text=act)
        decision = test_agent.classify_sync(ctx)
        assert decision.intent_type == IntentType.ACTIONABLE_TASK
        assert decision.confidence >= 0.95
        assert decision.is_authorization is False


def test_main_agent_task_control_commands(test_agent):
    """Cancellation, pause, resume, and status checks must classify as TASK_CONTROL."""
    controls = [
        ("Stop what you are doing", "CANCEL"),
        ("Cancel the task", "CANCEL"),
        ("Abort", "CANCEL"),
        ("What are you doing?", "STATUS"),
        ("What's the status?", "STATUS"),
        ("Pause", "PAUSE"),
        ("Resume the search", "RESUME"),
    ]
    for text, expected_action in controls:
        ctx = MainAgentContext(
            user_text=text,
            active_tasks=[{"task_id": "task_active_01", "action": "downloading file", "status": "RUNNING"}]
        )
        decision = test_agent.classify_sync(ctx)
        assert decision.intent_type == IntentType.TASK_CONTROL
        assert decision.confidence == 1.0
        assert decision.is_authorization is False
        assert decision.target_task_id == "task_active_01"


def test_main_agent_task_modification_with_active_task(test_agent):
    """Refinements with active tasks must classify as TASK_MODIFICATION."""
    modifications = [
        "Actually, name it University Reports",
        "Instead, switch to Google Chrome",
        "Change it to tomorrow at 5pm",
        "Focus specifically on agentic systems",
    ]
    for mod in modifications:
        ctx = MainAgentContext(
            user_text=mod,
            active_tasks=[{"task_id": "task_active_99", "action": "creating folder", "status": "RUNNING"}]
        )
        decision = test_agent.classify_sync(ctx)
        assert decision.intent_type == IntentType.TASK_MODIFICATION
        assert decision.target_task_id == "task_active_99"
        assert decision.is_authorization is False


def test_main_agent_independent_chat_during_active_task(test_agent):
    """An informational question during an active task remains CHAT, not modification."""
    ctx = MainAgentContext(
        user_text="What is the capital of Japan?",
        active_tasks=[{"task_id": "task_active_99", "action": "downloading file", "status": "RUNNING"}]
    )
    decision = test_agent.classify_sync(ctx)
    assert decision.intent_type == IntentType.CHAT
    assert decision.confidence >= 0.95
    # Should not attach to active task as a modification
    assert decision.intent_type != IntentType.TASK_MODIFICATION


def test_main_agent_ambiguous_task_control_without_active_task_triggers_clarification(test_agent):
    """Task control without any active tasks safely converts to CLARIFICATION_REQUIRED."""
    ctx = MainAgentContext(
        user_text="Actually change it",
        active_tasks=[]  # No active tasks
    )
    decision = test_agent.classify_sync(ctx)
    assert decision.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert decision.user_facing_clarification is not None
    assert len(decision.user_facing_clarification) > 0


def test_main_agent_security_boundary_no_tool_execution(test_agent):
    """Verify MainAgent has zero tool execution methods."""
    assert not hasattr(test_agent, "execute")
    assert not hasattr(test_agent, "execute_tool")
    assert not hasattr(test_agent, "run_tool")
    assert not hasattr(test_agent, "call_tool")
    assert not hasattr(test_agent, "schedule")
    assert not hasattr(test_agent, "dispatch")
