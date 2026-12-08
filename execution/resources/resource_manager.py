"""
Canonical Resource Manager for Sam V2.
Enforces deterministic lock acquisition ordering to eliminate deadlocks.
"""

from __future__ import annotations
import threading
import time
from contextlib import contextmanager
from typing import Dict, List, Optional, Generator, Union, Any

from execution.resources.resource import Resource, LockMode, ResourceGrant
from execution.resources.lock_manager import ResourceLock
from execution.resources.errors import (
    ResourceError,
    ResourceTimeoutError,
    LockNotOwnedError,
    DoubleReleaseError,
    ResourceConflictError,
)
from core.cancellation.token import CancellationToken, CancellationError


class ResourceManager:
    """
    Singleton Resource Manager controlling all application and hardware locks.
    Guarantees deadlock-free multi-resource acquisition via deterministic alphabetical lock ordering.
    """

    _instance: Optional["ResourceManager"] = None
    _singleton_lock = threading.Lock()

    def __init__(self):
        self._locks: Dict[str, ResourceLock] = {}
        self._descriptions: Dict[str, str] = {}
        self._admin_lock = threading.Lock()
        self._active_grants: Dict[str, List[ResourceGrant]] = {}  # owner_id -> list of grants
        self._released_grant_ids: set = set()

    @classmethod
    def get_instance(cls) -> "ResourceManager":
        if cls._instance is None:
            with cls._singleton_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Resets the singleton (for testing isolation)."""
        with cls._singleton_lock:
            cls._instance = None

    def register_resource(self, resource_id: str, description: str = "") -> None:
        """Explicitly registers or documents a managed system resource."""
        norm_id = resource_id.strip().lower()
        with self._admin_lock:
            self._descriptions[norm_id] = description
            if norm_id not in self._locks:
                self._locks[norm_id] = ResourceLock(norm_id)

    def _get_or_create_lock(self, resource_id: str) -> ResourceLock:
        norm_id = resource_id.strip().lower()
        with self._admin_lock:
            if norm_id not in self._locks:
                self._locks[norm_id] = ResourceLock(norm_id)
            return self._locks[norm_id]

    def acquire(
        self,
        task_id: Optional[str] = None,
        resource_ids: Optional[Union[List[str], str]] = None,
        mode: Optional[LockMode] = None,
        lock_mode: Optional[LockMode] = None,
        owner_id: Optional[str] = None,
        timeout: Optional[float] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ResourceGrant:
        """
        Acquires locks for all requested resources in deterministic alphabetical order.
        Rolls back all acquired locks if any acquisition fails or times out.
        Returns a ResourceGrant representing the awarded locks.
        """
        effective_owner = task_id or owner_id or "anonymous"
        effective_mode = mode or lock_mode or LockMode.EXCLUSIVE

        if resource_ids is None:
            raw_ids = []
        elif isinstance(resource_ids, str):
            raw_ids = [resource_ids]
        else:
            raw_ids = list(resource_ids)

        if not raw_ids:
            return ResourceGrant(owner_id=effective_owner, lock_mode=effective_mode, acquired_resources=[])

        # Canonical normalization & alphabetical sorting to prevent deadlocks
        ordered_ids = sorted(list(set(r.strip().lower() for r in raw_ids if r and r.strip())))
        individual_grants: List[ResourceGrant] = []

        try:
            for res_id in ordered_ids:
                if cancellation_token and cancellation_token.is_cancelled:
                    raise ResourceTimeoutError(f"Acquisition of resource '{res_id}' cancelled for '{effective_owner}'.")

                lock = self._get_or_create_lock(res_id)
                grant = lock.acquire(
                    owner_id=effective_owner,
                    mode=effective_mode,
                    timeout=timeout,
                    cancellation_token=cancellation_token,
                )
                individual_grants.append(grant)

            composite_grant = ResourceGrant(
                owner_id=effective_owner,
                lock_mode=effective_mode,
                resource_id=ordered_ids[0] if len(ordered_ids) == 1 else "",
                acquired_resources=ordered_ids,
            )

            with self._admin_lock:
                if effective_owner not in self._active_grants:
                    self._active_grants[effective_owner] = []
                self._active_grants[effective_owner].append(composite_grant)

            return composite_grant

        except Exception:
            # Rollback any already acquired locks in reverse order
            for grant in reversed(individual_grants):
                try:
                    lock = self._get_or_create_lock(grant.resource_id)
                    lock.release(effective_owner)
                except Exception:
                    pass
            raise

    def release(
        self,
        grant_or_resources: Union[ResourceGrant, List[ResourceGrant], List[str], str],
        owner_id: Optional[str] = None,
    ) -> None:
        """
        Releases locks for specified grant or resources.
        Raises DoubleReleaseError if the grant has already been released.
        """
        if isinstance(grant_or_resources, ResourceGrant):
            grant = grant_or_resources
            with self._admin_lock:
                if grant.grant_id in self._released_grant_ids or not grant.is_active:
                    raise DoubleReleaseError(f"Resource grant '{grant.grant_id}' has already been released.")
                self._released_grant_ids.add(grant.grant_id)
                grant.released_at = time.time()

            ordered_ids = sorted(grant.acquired_resources, reverse=True)
            effective_owner = grant.owner_id
        elif isinstance(grant_or_resources, list) and grant_or_resources and isinstance(grant_or_resources[0], ResourceGrant):
            for g in grant_or_resources:
                self.release(g)
            return
        else:
            if isinstance(grant_or_resources, str):
                raw_ids = [grant_or_resources]
            else:
                raw_ids = list(grant_or_resources)
            ordered_ids = sorted(list(set(r.strip().lower() for r in raw_ids if r and r.strip())), reverse=True)
            effective_owner = owner_id or ""

        errors = []
        for res_id in ordered_ids:
            try:
                lock = self._get_or_create_lock(res_id)
                lock.release(effective_owner)
            except Exception as e:
                errors.append(e)

        with self._admin_lock:
            if effective_owner in self._active_grants:
                self._active_grants[effective_owner] = [
                    g for g in self._active_grants[effective_owner]
                    if not all(r in ordered_ids for r in g.acquired_resources)
                ]
                if not self._active_grants[effective_owner]:
                    self._active_grants.pop(effective_owner, None)

        if errors:
            raise errors[0]

    def release_all_for_owner(self, owner_id: str) -> None:
        """
        Forcefully releases all active resource grants and locks held by owner_id.
        Guarantees that no locks remain held after task failure, completion, or error.
        """
        effective_owner = (owner_id or "").strip()
        if not effective_owner:
            return

        with self._admin_lock:
            grants = list(self._active_grants.get(effective_owner, []))

        for grant in grants:
            try:
                self.release(grant)
            except Exception:
                pass

        # Defensive sweep: ensure any individual lock held by this owner is released
        with self._admin_lock:
            all_locks = list(self._locks.values())

        for lock in all_locks:
            try:
                if lock.exclusive_owner == effective_owner or effective_owner in lock.shared_owners:
                    lock.release(effective_owner)
            except Exception:
                pass

    def try_acquire(
        self,
        task_id: Optional[str] = None,
        resource_ids: Optional[Union[List[str], str]] = None,
        mode: Optional[LockMode] = None,
        lock_mode: Optional[LockMode] = None,
        owner_id: Optional[str] = None,
    ) -> Optional[ResourceGrant]:
        """Attempts non-blocking acquisition of all resources. Returns None if conflict."""
        effective_owner = task_id or owner_id or "anonymous"
        effective_mode = mode or lock_mode or LockMode.EXCLUSIVE

        if resource_ids is None:
            raw_ids = []
        elif isinstance(resource_ids, str):
            raw_ids = [resource_ids]
        else:
            raw_ids = list(resource_ids)

        if not raw_ids:
            return ResourceGrant(owner_id=effective_owner, lock_mode=effective_mode, acquired_resources=[])

        ordered_ids = sorted(list(set(r.strip().lower() for r in raw_ids if r and r.strip())))
        acquired_grants: List[ResourceGrant] = []

        for res_id in ordered_ids:
            lock = self._get_or_create_lock(res_id)
            grant = lock.try_acquire(effective_owner, effective_mode)
            if grant is None:
                # Rollback
                for g in acquired_grants:
                    try:
                        self._get_or_create_lock(g.resource_id).release(effective_owner)
                    except Exception:
                        pass
                return None
            acquired_grants.append(grant)

        composite_grant = ResourceGrant(
            owner_id=effective_owner,
            lock_mode=effective_mode,
            resource_id=ordered_ids[0] if len(ordered_ids) == 1 else "",
            acquired_resources=ordered_ids,
        )

        with self._admin_lock:
            if effective_owner not in self._active_grants:
                self._active_grants[effective_owner] = []
            self._active_grants[effective_owner].append(composite_grant)

        return composite_grant

    def inspect(self, resource_id: str) -> Dict[str, Any]:
        """Returns diagnostic inspection details for a resource."""
        norm_id = resource_id.strip().lower()
        with self._admin_lock:
            lock = self._locks.get(norm_id)
        if not lock:
            return {
                "resource_id": norm_id,
                "is_locked": False,
                "exclusive_owner": None,
                "shared_owners": [],
                "lock_mode": None,
            }
        return {
            "resource_id": norm_id,
            "is_locked": lock.is_locked,
            "exclusive_owner": lock.exclusive_owner,
            "shared_owners": list(lock.shared_owners),
            "lock_mode": lock.mode.value if lock.is_locked else None,
        }

    def is_locked(self, resource_id: str) -> bool:
        """Returns True if the resource is currently locked."""
        norm_id = resource_id.strip().lower()
        with self._admin_lock:
            lock = self._locks.get(norm_id)
        return lock.is_locked if lock else False

    def get_owners(self, resource_id: str) -> List[str]:
        """Returns current owners holding the lock."""
        norm_id = resource_id.strip().lower()
        with self._admin_lock:
            lock = self._locks.get(norm_id)
        return lock.current_owners if lock else []

    @contextmanager
    def hold(
        self,
        resource_ids: Union[List[str], str],
        owner_id: str,
        timeout: Optional[float] = None,
        lock_mode: LockMode = LockMode.EXCLUSIVE,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Generator[ResourceGrant, None, None]:
        """Context manager for safe resource acquisition and automatic release."""
        grant = self.acquire(
            resource_ids=resource_ids,
            owner_id=owner_id,
            timeout=timeout,
            lock_mode=lock_mode,
            cancellation_token=cancellation_token,
        )
        try:
            yield grant
        finally:
            self.release(grant)
