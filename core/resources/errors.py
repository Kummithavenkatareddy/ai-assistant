"""
Exceptions for Sam V2 Resource and Lock Management.
"""

from typing import Optional, List


class ResourceError(Exception):
    """Base class for all resource management errors."""
    pass


class ResourceTimeoutError(ResourceError):
    """Raised when acquiring a resource lock times out."""
    def __init__(self, resource_ids: List[str], owner_id: str, timeout: float):
        super().__init__(
            f"Timed out after {timeout:.2f}s attempting to acquire resource(s) {resource_ids} for owner '{owner_id}'."
        )
        self.resource_ids = resource_ids
        self.owner_id = owner_id
        self.timeout = timeout


class LockNotOwnedError(ResourceError):
    """Raised when attempting to release a lock not owned by the caller."""
    def __init__(self, resource_id: str, owner_id: str):
        super().__init__(f"Cannot release resource '{resource_id}': lock is not owned by owner '{owner_id}'.")
        self.resource_id = resource_id
        self.owner_id = owner_id


class DoubleReleaseError(ResourceError):
    """Raised when attempting to release an already released lock."""
    def __init__(self, resource_id: str, owner_id: Optional[str] = None):
        msg = f"Resource '{resource_id}' was already released"
        if owner_id:
            msg += f" by owner '{owner_id}'."
        else:
            msg += "."
        super().__init__(msg)
        self.resource_id = resource_id
        self.owner_id = owner_id


class ResourceConflictError(ResourceError):
    """Raised when a non-blocking lock request conflicts with an existing holder."""
    def __init__(self, resource_id: str, current_owners: List[str]):
        super().__init__(f"Resource '{resource_id}' is currently held by {current_owners}.")
        self.resource_id = resource_id
        self.current_owners = current_owners
