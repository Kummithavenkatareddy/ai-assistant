"""
Main Agent Voice & Text Parity Tests.
tests/routing/test_main_agent_voice_text_parity.py

Verifies:
- Equivalent text input from typed UI (source="TEXT") and transcribed speech (source="VOICE")
  produces identical intent classifications.
- Voice input does NOT automatically get converted into a task merely because it came from voice.
- Session continuity and task context are preserved equally across both modalities.
"""

import pytest
from contracts.agents.intent import IntentDecisionContract, IntentType
from execution.agents.main_agent import MainAgent, MainAgentContext
from pydantic_ai.models.test import TestModel


@pytest.fixture
def test_agent():
    return MainAgent(model=TestModel())


def test_voice_text_parity_for_chat_questions(test_agent):
    """'What is quantum computing?' must classify as CHAT whether from voice or text."""
    query = "What is quantum computing?"

    ctx_text = MainAgentContext(user_text=query, source="TEXT", session_id="sess_text")
    decision_text = test_agent.classify_sync(ctx_text)

    ctx_voice = MainAgentContext(user_text=query, source="VOICE", session_id="sess_voice")
    decision_voice = test_agent.classify_sync(ctx_voice)

    assert decision_text.intent_type == decision_voice.intent_type == IntentType.CHAT
    assert decision_text.confidence == decision_voice.confidence
    assert decision_text.is_authorization is False
    assert decision_voice.is_authorization is False


def test_voice_text_parity_for_actionable_commands(test_agent):
    """'Open Spotify' must classify as ACTIONABLE_TASK whether from voice or text."""
    cmd = "Open Spotify"

    ctx_text = MainAgentContext(user_text=cmd, source="TEXT")
    decision_text = test_agent.classify_sync(ctx_text)

    ctx_voice = MainAgentContext(user_text=cmd, source="VOICE")
    decision_voice = test_agent.classify_sync(ctx_voice)

    assert decision_text.intent_type == decision_voice.intent_type == IntentType.ACTIONABLE_TASK
    assert decision_text.confidence == decision_voice.confidence


def test_voice_text_parity_for_task_control(test_agent):
    """'Stop what you are doing' must classify as TASK_CONTROL whether from voice or text."""
    cmd = "Stop what you are doing"
    active_tasks = [{"task_id": "task_active_01", "action": "indexing code", "status": "RUNNING"}]

    ctx_text = MainAgentContext(user_text=cmd, source="TEXT", active_tasks=active_tasks)
    decision_text = test_agent.classify_sync(ctx_text)

    ctx_voice = MainAgentContext(user_text=cmd, source="VOICE", active_tasks=active_tasks)
    decision_voice = test_agent.classify_sync(ctx_voice)

    assert decision_text.intent_type == decision_voice.intent_type == IntentType.TASK_CONTROL
    assert decision_text.target_task_id == decision_voice.target_task_id == "task_active_01"


def test_voice_stt_transcription_artifacts_stripped(test_agent):
    """Addressing prefixes like 'Hey Sam,' must be stripped cleanly in voice inputs."""
    voice_utterance = "Hey Sam, explain how neural networks learn"
    ctx_voice = MainAgentContext(user_text=voice_utterance, source="VOICE")

    decision = test_agent.classify_sync(ctx_voice)
    assert decision.intent_type == IntentType.CHAT
    assert decision.normalized_user_request == "explain how neural networks learn"
