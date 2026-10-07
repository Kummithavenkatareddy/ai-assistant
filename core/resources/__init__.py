"""
Resource and Lock Management package for Sam V2.
"""

from core.resources.resource import (
    Resource,
    LockMode,
    ResourceGrant,
)
from core.resources.lock_manager import (
    ResourceLock,
)
from core.resources.resource_manager import (
    ResourceManager,
)
from core.resources.errors import (
    ResourceError,
    ResourceTimeoutError,
    LockNotOwnedError,
    DoubleReleaseError,
    ResourceConflictError,
)
from core.resources.desktop_focus import (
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
