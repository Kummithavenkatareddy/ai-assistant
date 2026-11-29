"""
Main Agent Conversational Fast-Path Tests.
tests/routing/test_main_agent_chat_fast_path.py

Verifies:
- General conversation and knowledge questions route to CHAT.
- CHAT requests do NOT create a task in TaskStateStore.
- CHAT requests do NOT invoke PlannerAgent or PlanValidator.
- CHAT requests do NOT invoke ExecutionAgent or VerifierAgent.
- CHAT requests bypass task queue insertion.
- Responses are generated via LLM gateway (generate_chat) directly.
"""

import pytest
from unittest.mock import MagicMock, patch

from contracts.agents.intent import IntentDecisionContract, IntentType
from interaction.input_pipeline import UnifiedInputPipeline
from persistence.task_state_store import TaskStateStore
from interaction.sessions.manager import SessionManager, get_session_manager


@pytest.fixture
def clean_pipeline():
    pipeline = UnifiedInputPipeline()
    return pipeline


def test_chat_fast_path_bypasses_task_creation_and_planning(clean_pipeline):
    """Knowledge question must not insert tasks, invoke planner, or invoke verifier."""
    user_query = "What is the difference between RAM and ROM?"

    with patch("persistence.task_state_store.TaskStateStore.record_task_created") as mock_create_task, \
         patch("orchestration.orchestrator.Orchestrator.submit_task") as mock_orchestrator, \
         patch("orchestration.planning.planner.Planner.plan") as mock_planner, \
         patch("agents.execution_agent.ExecutionAgent.prepare_execution_request") as mock_executor, \
         patch("agents.verifier_agent.VerifierAgent.verify") as mock_verifier, \
         patch("providers.llm.gateway.generate_chat", return_value={"text": "RAM is volatile, ROM is non-volatile."}) as mock_llm:

        req_id = clean_pipeline.submit(
            source="TEXT",
            text=user_query,
            metadata={"session_id": "test_chat_session"}
        )

        assert req_id is not None

        # Verify fast path behavior:
        # 1. LLM gateway was called for direct response
        mock_llm.assert_called_once()
        # 2. Task creation and Orchestrator were NEVER invoked
        mock_create_task.assert_not_called()
        mock_orchestrator.assert_not_called()
        # 3. Planner was NEVER invoked
        mock_planner.assert_not_called()
        # 4. Executor was NEVER invoked
        mock_executor.assert_not_called()
        # 5. Verifier was NEVER invoked
        mock_verifier.assert_not_called()


def test_explanation_request_fast_path(clean_pipeline):
    """'Explain how TCP works' must route to CHAT and bypass task scheduling."""
    user_query = "Explain how TCP works"

    with patch("persistence.task_state_store.TaskStateStore.record_task_created") as mock_create_task, \
         patch("orchestration.orchestrator.Orchestrator.submit_task") as mock_orchestrator, \
         patch("orchestration.planning.planner.Planner.plan") as mock_planner, \
         patch("providers.llm.gateway.generate_chat", return_value={"text": "TCP is a connection-oriented protocol."}) as mock_llm:

        req_id = clean_pipeline.submit(
            source="TEXT",
            text=user_query,
            metadata={"session_id": "test_tcp_session"}
        )

        mock_llm.assert_called_once()
        mock_create_task.assert_not_called()
        mock_orchestrator.assert_not_called()
        mock_planner.assert_not_called()


def test_chit_chat_fast_path(clean_pipeline):
    """Greetings and jokes must route directly to conversational fast-path."""
    user_query = "Tell me a joke"

    with patch("persistence.task_state_store.TaskStateStore.record_task_created") as mock_create_task, \
         patch("orchestration.orchestrator.Orchestrator.submit_task") as mock_orchestrator, \
         patch("orchestration.planning.planner.Planner.plan") as mock_planner, \
         patch("providers.llm.gateway.generate_chat", return_value={"text": "Why do programmers prefer dark mode? Because light attracts bugs!"}) as mock_llm:

        clean_pipeline.submit(
            source="TEXT",
            text=user_query,
            metadata={"session_id": "test_joke_session"}
        )

        mock_llm.assert_called_once()
        mock_create_task.assert_not_called()
        mock_orchestrator.assert_not_called()
        mock_planner.assert_not_called()
