"""Isolated modular reference capability package (Phase 13 WP7).

Registered exclusively via register_reference_capability() in tests/demos so
production tool discovery stays untouched while proving zero-core-edit
extensibility across PlannerAgent -> PlanValidator -> Orchestrator ->
DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer ->
BaseTool -> VerifierAgent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from capabilities.reference.capability import get_reference_capability
from capabilities.reference.tools import ReferenceInspectTool, ReferenceRecordTool
from capabilities.reference.verification import ReferenceVerifier


def register_reference_capability(
    tool_registry: Any,
    verification_registry: Any,
    capability_registry: Optional[Any] = None,
    *,
    workspace_root: Optional[Path] = None,
    availability_check: Optional[Callable[[], Tuple[bool, str]]] = None,
) -> Tuple[ReferenceInspectTool, ReferenceRecordTool, ReferenceVerifier]:
    """Explicit registration helper binding reference tools, verifier, and capability spec."""
    inspect_tool = ReferenceInspectTool(
        workspace_root=workspace_root,
        availability_check=availability_check,
    )
    record_tool = ReferenceRecordTool(
        workspace_root=workspace_root,
        availability_check=availability_check,
    )
    verifier = ReferenceVerifier()

    tool_registry.register(inspect_tool)
    tool_registry.register(record_tool)

    if verification_registry is not None:
        for key in ("reference", "reference.inspect", "reference.record"):
            verification_registry.register_verifier(key, verifier)

    if capability_registry is not None and hasattr(capability_registry, "register_application"):
        capability_registry.register_application(get_reference_capability())

    return inspect_tool, record_tool, verifier


__all__ = [
    "get_reference_capability",
    "ReferenceInspectTool",
    "ReferenceRecordTool",
    "ReferenceVerifier",
    "register_reference_capability",
]
