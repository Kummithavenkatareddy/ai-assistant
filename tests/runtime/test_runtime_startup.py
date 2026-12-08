"""
Runtime Startup and System Integration Tests.
"""

from core.lifecycle_manager import LifecycleManager
from orchestration.orchestrator import get_orchestrator
from orchestration.fast_path.rule_engine import RuleEngine
from capabilities.registry import CapabilityRegistry
from providers.llm.gateway import is_provider_available


def test_canonical_subsystems_initialize():
    """Verify that all canonical subsystems initialize cleanly without runtime errors."""
    lm = LifecycleManager()
    assert lm is not None

    orch = get_orchestrator()
    assert orch is not None

    sched = orch.get_scheduler()
    assert sched is not None

    rules = RuleEngine()
    assert rules is not None

    caps = CapabilityRegistry.get_instance()
    assert caps is not None

    assert is_provider_available("gemini") is True
