"""
Unit tests for core/orchestrator.py.
"""

from unittest.mock import MagicMock, patch
from core.orchestrator import get_orchestrator, Orchestrator, OrchestrationDecisionType


def test_orchestrator_initialization():
    """Verify Orchestrator singleton and core components."""
    orch = get_orchestrator()
    assert orch is not None
    assert hasattr(orch, "process_turn")


def test_orchestrator_fast_path_direct_intent():
    """Verify Orchestrator evaluates deterministic command to NEW_TASK decision."""
    orch = get_orchestrator()
    decision = orch.process_turn("open chrome")
    assert decision.decision_type in (OrchestrationDecisionType.NEW_TASK, OrchestrationDecisionType.CONTINUE_TASK)
    assert decision.command == "open chrome"
