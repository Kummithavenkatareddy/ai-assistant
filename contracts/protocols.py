"""
Runtime-Neutral Structural Protocols for Sam V2 Contracts.
contracts/protocols.py

Eliminates TYPE_CHECKING and runtime imports from core/ inside contracts/
by defining structural typing protocols satisfied by runtime context, task,
graph, cancellation, and event objects.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class CancellationTokenProtocol(Protocol):
    """Minimal cooperative cancellation interface consumed across layers.

    Uses the intersection of method names present on ``CancellationToken``
    so that ``isinstance(token, CancellationTokenProtocol)`` returns True
    for the concrete implementation without requiring name alignment in the
    concrete class.  Additional convenience methods (``throw_if_cancelled``,
    ``throw_if_cancellation_requested``) remain on the concrete class only.
    """

    @property
    def is_cancelled(self) -> bool:
        ...

    def cancel(self, reason: str = "") -> None:
        ...


@runtime_checkable
class TurnContextProtocol(Protocol):
    """Minimal user-turn context interface for planner and coordinator contracts."""

    session_id: str
    turn_id: str


@runtime_checkable
class TaskContextProtocol(Protocol):
    """Minimal task execution context interface for tools, executor, and verifier contracts."""

    task_id: str
    session_id: str
    turn_id: str


@runtime_checkable
class TaskProtocol(Protocol):
    """Minimal task node interface exposed to planner, executor, and verifier contracts."""

    task_id: str
    goal: str
    tool_name: str
    tool_args: Dict[str, Any]


@runtime_checkable
class TaskGraphProtocol(Protocol):
    """Minimal directed task graph interface for planner contracts."""

    graph_id: str


@runtime_checkable
class SystemEventProtocol(Protocol):
    """Minimal runtime event interface consumed by coordinator contracts."""

    event_type: Any


__all__ = [
    "CancellationTokenProtocol",
    "TurnContextProtocol",
    "TaskContextProtocol",
    "TaskProtocol",
    "TaskGraphProtocol",
    "SystemEventProtocol",
]
