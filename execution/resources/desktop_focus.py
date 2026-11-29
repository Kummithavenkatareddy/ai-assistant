"""
Desktop Focus Manager for Sam V2.
core/resources/desktop_focus.py

Phase 7: Hardened Tool Calling and Execution.
Guarantees exclusive keyboard/mouse/input control lifecycle:
ACQUIRE -> execute -> verify -> release
Guarantees no locks remain held after task failure or exceptions.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Generator, Optional, List

from execution.resources.resource_manager import ResourceManager
from execution.resources.resource import ResourceGrant, LockMode
from core.cancellation.token import CancellationToken
from contracts.action_schema import ResourceLockTimeoutError

logger = logging.getLogger(__name__)

DESKTOP_FOCUS_RESOURCES: List[str] = ["desktop_focus", "desktop_input"]


class DesktopFocusManager:
    """
    Authoritative manager for exclusive desktop keyboard/mouse/input focus.
    Enforces the lifecycle:
    ACQUIRE -> execute -> verify -> release
    Ensures locks are released even on task failure or unhandled exception.
    """

    def __init__(self, resource_manager: Optional[ResourceManager] = None):
        self.resource_manager = resource_manager or ResourceManager.get_instance()

    def acquire_focus(
        self,
        task_id: str,
        timeout: float = 10.0,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ResourceGrant:
        """
        Acquires exclusive desktop focus lock for task_id.
        Raises ResourceLockTimeoutError if cannot acquire within timeout.
        """
        effective_owner = (task_id or "default_task").strip()
        logger.info("[DesktopFocus] ACQUIRE focus requested for task '%s' (timeout=%.1fs)", effective_owner, timeout)
        try:
            grant = self.resource_manager.acquire(
                task_id=effective_owner,
                resource_ids=DESKTOP_FOCUS_RESOURCES,
                mode=LockMode.EXCLUSIVE,
                timeout=timeout,
                cancellation_token=cancellation_token,
            )
            logger.info("[DesktopFocus] ACQUIRE focus granted to task '%s' (grant=%s)", effective_owner, grant.grant_id)
            return grant
        except Exception as exc:
            logger.warning("[DesktopFocus] ACQUIRE focus failed for task '%s': %s", effective_owner, exc)
            raise ResourceLockTimeoutError(
                resources=DESKTOP_FOCUS_RESOURCES,
                task_id=effective_owner,
                timeout=timeout,
            ) from exc

    def release_focus(self, grant_or_task_id: Any) -> None:
        """
        Releases the desktop focus lock.
        """
        try:
            if isinstance(grant_or_task_id, ResourceGrant):
                self.resource_manager.release(grant_or_task_id)
            else:
                self.resource_manager.release(
                    grant_or_resources=DESKTOP_FOCUS_RESOURCES,
                    owner_id=str(grant_or_task_id),
                )
            logger.info("[DesktopFocus] RELEASE focus completed for '%s'", grant_or_task_id)
        except Exception as exc:
            logger.debug("[DesktopFocus] Notice during release focus: %s", exc)

    def is_focus_held(self) -> bool:
        """Returns True if desktop focus is currently locked by any owner."""
        return any(self.resource_manager.is_locked(r) for r in DESKTOP_FOCUS_RESOURCES)

    def get_focus_owner(self) -> Optional[str]:
        """Returns current task or owner holding desktop focus."""
        for r in DESKTOP_FOCUS_RESOURCES:
            owners = self.resource_manager.get_owners(r)
            if owners:
                return owners[0]
        return None

    @contextmanager
    def focus_scope(
        self,
        task_id: str,
        timeout: float = 10.0,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Generator[ResourceGrant, None, None]:
        """
        Enforces the canonical exclusive desktop input lifecycle:
        ACQUIRE
        -> yield (execute + verify)
        -> RELEASE (in finally block, guaranteeing cleanup on failure)
        """
        grant = self.acquire_focus(task_id, timeout=timeout, cancellation_token=cancellation_token)
        try:
            yield grant
        finally:
            self.release_focus(grant)


_DEFAULT_FOCUS_MANAGER: Optional[DesktopFocusManager] = None


def get_desktop_focus_manager() -> DesktopFocusManager:
    """Returns the process-wide DesktopFocusManager singleton."""
    global _DEFAULT_FOCUS_MANAGER
    if _DEFAULT_FOCUS_MANAGER is None:
        _DEFAULT_FOCUS_MANAGER = DesktopFocusManager()
    return _DEFAULT_FOCUS_MANAGER


def reset_desktop_focus_manager() -> None:
    """Resets the process-wide DesktopFocusManager singleton."""
    global _DEFAULT_FOCUS_MANAGER
    _DEFAULT_FOCUS_MANAGER = None


__all__ = [
    "DESKTOP_FOCUS_RESOURCES",
    "DesktopFocusManager",
    "get_desktop_focus_manager",
    "reset_desktop_focus_manager",
]
