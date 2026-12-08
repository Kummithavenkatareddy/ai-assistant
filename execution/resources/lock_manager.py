"""
Thread-safe Read/Write (Shared/Exclusive) lock implementation for Sam V2 resources.
"""

import threading
import time
from typing import Optional, Set, List
from execution.resources.resource import LockMode, ResourceGrant
from execution.resources.errors import LockNotOwnedError, ResourceTimeoutError
from core.cancellation.token import CancellationToken, CancellationError


class ResourceLock:
    """
    Individual named resource lock supporting Exclusive (Write) and Shared (Read) modes.
    Thread-safe, re-entrant, and cancellation-aware.
    """

    def __init__(self, resource_id: str):
        self.resource_id = resource_id
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        
        self._exclusive_owner: Optional[str] = None
        self._exclusive_thread_id: Optional[int] = None
        self._exclusive_depth: int = 0
        self._shared_owners: Set[str] = set()

    @property
    def is_locked(self) -> bool:
        with self._lock:
            return self._exclusive_owner is not None or len(self._shared_owners) > 0

    @property
    def exclusive_owner(self) -> Optional[str]:
        with self._lock:
            return self._exclusive_owner

    @property
    def shared_owners(self) -> List[str]:
        with self._lock:
            return sorted(list(self._shared_owners))

    @property
    def current_owners(self) -> List[str]:
        with self._lock:
            if self._exclusive_owner:
                return [self._exclusive_owner]
            return sorted(list(self._shared_owners))

    @property
    def mode(self) -> Optional[LockMode]:
        with self._lock:
            if self._exclusive_owner:
                return LockMode.EXCLUSIVE
            elif self._shared_owners:
                return LockMode.SHARED
            return None

    @property
    def current_mode(self) -> Optional[LockMode]:
        return self.mode

    def try_acquire(self, owner_id: str, mode: LockMode = LockMode.EXCLUSIVE) -> Optional[ResourceGrant]:
        """Attempts non-blocking acquisition."""
        with self._lock:
            tid = threading.get_ident()
            if mode == LockMode.EXCLUSIVE:
                if self._exclusive_owner is None and len(self._shared_owners) == 0:
                    self._exclusive_owner = owner_id
                    self._exclusive_thread_id = tid
                    self._exclusive_depth = 1
                    return ResourceGrant(resource_id=self.resource_id, owner_id=owner_id, lock_mode=mode)
                elif self._exclusive_owner == owner_id and self._exclusive_thread_id == tid:
                    # Reentrant exclusive hold by same owner on same execution thread
                    self._exclusive_depth += 1
                    return ResourceGrant(resource_id=self.resource_id, owner_id=owner_id, lock_mode=mode)
                return None
            else:  # SHARED
                if self._exclusive_owner is None or (self._exclusive_owner == owner_id and self._exclusive_thread_id == tid):
                    self._shared_owners.add(owner_id)
                    return ResourceGrant(resource_id=self.resource_id, owner_id=owner_id, lock_mode=mode)
                return None

    def acquire(
        self,
        owner_id: str,
        mode: LockMode = LockMode.EXCLUSIVE,
        timeout: Optional[float] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ResourceGrant:
        """
        Acquires lock with timeout and cancellation support.
        Raises ResourceTimeoutError or CancellationError.
        """
        start_time = time.time()
        with self._condition:
            while True:
                if cancellation_token and cancellation_token.is_cancelled:
                    raise ResourceTimeoutError([self.resource_id], owner_id, timeout or 0.0)

                grant = self.try_acquire(owner_id, mode)
                if grant is not None:
                    return grant

                if timeout is not None:
                    elapsed = time.time() - start_time
                    remaining = timeout - elapsed
                    if remaining <= 0:
                        raise ResourceTimeoutError([self.resource_id], owner_id, timeout)
                    wait_time = min(remaining, 0.05)
                else:
                    wait_time = 0.05

                self._condition.wait(timeout=wait_time)

    def release(self, owner_id: str) -> None:
        """Releases the lock held by the given owner."""
        with self._condition:
            released = False
            if self._exclusive_owner == owner_id:
                self._exclusive_depth = max(0, self._exclusive_depth - 1)
                if self._exclusive_depth == 0:
                    self._exclusive_owner = None
                    self._exclusive_thread_id = None
                released = True
            elif owner_id in self._shared_owners:
                self._shared_owners.remove(owner_id)
                released = True

            if not released:
                raise LockNotOwnedError(self.resource_id, owner_id)

            if self._exclusive_owner is None:
                self._condition.notify_all()
            else:
                self._condition.notify_all()
