"""
Resource and Lock Management package for Sam V2.
"""

from execution.resources.resource import (
    Resource,
    LockMode,
    ResourceGrant,
)
from execution.resources.lock_manager import (
    ResourceLock,
)
from execution.resources.resource_manager import (
    ResourceManager,
)
from execution.resources.errors import (
    ResourceError,
    ResourceTimeoutError,
    LockNotOwnedError,
    DoubleReleaseError,
    ResourceConflictError,
)
from execution.resources.desktop_focus import (
    DesktopFocusManager,
    get_desktop_focus_manager,
    reset_desktop_focus_manager,
)

__all__ = [
    "Resource",
    "LockMode",
    "ResourceGrant",
    "ResourceLock",
    "ResourceManager",
    "ResourceError",
    "ResourceTimeoutError",
    "LockNotOwnedError",
    "DoubleReleaseError",
    "ResourceConflictError",
    "DesktopFocusManager",
    "get_desktop_focus_manager",
    "reset_desktop_focus_manager",
]
