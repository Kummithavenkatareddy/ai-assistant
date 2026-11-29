"""
Canonical Orchestration Package for Sam V2.
Uses PEP 562 lazy resolution so subpackage imports remain lightweight and side-effect-free.
"""

from __future__ import annotations

from typing import Any

_EXPORTS = {
    "Orchestrator": ("orchestration.orchestrator", "Orchestrator"),
    "get_orchestrator": ("orchestration.orchestrator", "get_orchestrator"),
    "set_orchestrator": ("orchestration.orchestrator", "set_orchestrator"),
    "reset_orchestrator": ("orchestration.orchestrator", "reset_orchestrator"),
    "OrchestrationDecision": ("orchestration.decision_models", "OrchestrationDecision"),
    "OrchestrationDecisionType": ("orchestration.decision_models", "OrchestrationDecisionType"),
    "ExecutionRoute": ("orchestration.decision_models", "ExecutionRoute"),
    "ExecutionMode": ("orchestration.decision_models", "ExecutionMode"),
    "ActionVerificationStatus": ("orchestration.decision_models", "ActionVerificationStatus"),
    "RecoveryDecisionType": ("orchestration.decision_models", "RecoveryDecisionType"),
    "ActionResultEvaluation": ("orchestration.decision_models", "ActionResultEvaluation"),
    "is_valid_contact_name": ("orchestration.decision_models", "is_valid_contact_name"),
}


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr_name = _EXPORTS[name]
        import importlib

        mod = importlib.import_module(mod_name)
        val = getattr(mod, attr_name)
        globals()[name] = val
        return val
    raise AttributeError(f"module 'orchestration' has no attribute {name!r}")


__all__ = list(_EXPORTS.keys())
