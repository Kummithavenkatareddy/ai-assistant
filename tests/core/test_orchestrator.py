"""
Unit tests for core/orchestrator.py.
"""

from orchestration.orchestrator import get_orchestrator


def test_orchestrator_initialization():
    """Verify Orchestrator singleton and canonical lifecycle methods."""
    orch = get_orchestrator()
    assert orch is not None
    assert hasattr(orch, "submit_task")
    assert hasattr(orch, "resolve_approval")
    assert hasattr(orch, "cancel_task_detailed")
    assert hasattr(orch, "recover_durable_queue")


def test_orchestrator_fast_path_direct_intent():
    """Verify Orchestrator recognizes deterministic commands via canonical is_new_command."""
    orch = get_orchestrator()
    is_cmd, reason, _ = orch.is_new_command("open chrome")
    assert is_cmd is True
    assert reason
