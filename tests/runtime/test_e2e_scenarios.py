"""
End-to-end scenario validation tests for the canonical assistant architecture.
"""

from unittest.mock import patch, MagicMock
from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.unified_input_pipeline import get_unified_pipeline
from contracts.action_result import ActionResult


def test_e2e_deterministic_command_flow():
    """Verify end-to-end deterministic command acceptance and decision creation."""
    pipeline = get_unified_pipeline()
    req_id = pipeline.submit("TEXT", "open chrome")
    assert req_id.startswith("req_")

    orch = get_orchestrator()
    decision = orch.process_turn("open chrome", request_id=req_id)
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.command == "open chrome"


def test_e2e_conversational_chat_flow():
    """Verify end-to-end conversational message routing."""
    orch = get_orchestrator()
    decision = orch.process_turn("hello sam")
    assert decision.decision_type in (OrchestrationDecisionType.CONVERSATION, OrchestrationDecisionType.NEW_TASK)
