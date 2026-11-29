"""
Orchestration Cancellation Package.
orchestration/cancellation/__init__.py

Re-exports neutral cooperative cancellation primitives (core.cancellation.token,
which has zero upward orchestration/execution dependencies so drivers may use it
safely) alongside the orchestration-level TaskCancellationCoordinator.
"""

from core.cancellation.token import CancellationError, CancellationToken
from orchestration.lifecycle.cancellation_coordinator import TaskCancellationCoordinator

__all__ = [
    "CancellationToken",
    "CancellationError",
    "TaskCancellationCoordinator",
]
