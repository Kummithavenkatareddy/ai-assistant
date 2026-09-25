"""
Authoritative Runtime Mode Configuration for Sam Desktop AI Assistant.

Governs the migration feature flag:
- LEGACY: 100% legacy production path. Zero V2 execution.
- V2: Production text inputs route to V2 Production Adapter. Legacy execution disabled for text.
- SHADOW: Production text inputs execute legacy normally, while V2 executes dry-run validation/planning (zero side-effects).

Invalid configuration fails safely to LEGACY and logs a clear diagnostic event.
"""

from __future__ import annotations

import os
import logging
from enum import Enum
from typing import Union

logger = logging.getLogger("SAM.RuntimeMode")


class RuntimeMode(str, Enum):
    LEGACY = "legacy"
    V2 = "v2"
    SHADOW = "shadow"


# Runtime override cache for programmatic switching and testing
_runtime_mode_override: Union[RuntimeMode, None] = None


def get_runtime_mode() -> RuntimeMode:
    """
    Returns the active RuntimeMode.
    Evaluates programmatic override first, then SAM_RUNTIME_MODE environment variable.
    Defaults strictly to LEGACY.
    Any unrecognized or invalid value fails safely to LEGACY with a warning diagnostic.
    """
    global _runtime_mode_override
    if _runtime_mode_override is not None:
        return _runtime_mode_override

    raw_val = os.getenv("SAM_RUNTIME_MODE", "legacy").strip().lower()
    try:
        return RuntimeMode(raw_val)
    except ValueError:
        logger.warning(
            f"[RUNTIME_MODE][DIAGNOSTIC] Invalid SAM_RUNTIME_MODE='{raw_val}'. "
            f"Failing safely to default 'legacy'. Supported modes: ['legacy', 'v2', 'shadow']."
        )
        return RuntimeMode.LEGACY


def set_runtime_mode(mode: Union[RuntimeMode, str, None]) -> RuntimeMode:
    """
    Sets a programmatic runtime mode override (useful for testing or runtime toggle).
    Passing None clears the override and restores environment variable resolution.
    """
    global _runtime_mode_override
    if mode is None:
        _runtime_mode_override = None
        return get_runtime_mode()

    if isinstance(mode, RuntimeMode):
        _runtime_mode_override = mode
        logger.info(f"[RUNTIME_MODE] Runtime mode explicitly set to: {mode.value}")
        return mode

    raw_val = str(mode).strip().lower()
    try:
        resolved = RuntimeMode(raw_val)
        _runtime_mode_override = resolved
        logger.info(f"[RUNTIME_MODE] Runtime mode explicitly set to: {resolved.value}")
        return resolved
    except ValueError:
        logger.warning(
            f"[RUNTIME_MODE][DIAGNOSTIC] Invalid runtime mode '{mode}'. "
            f"Failing safely to 'legacy'."
        )
        _runtime_mode_override = RuntimeMode.LEGACY
        return RuntimeMode.LEGACY


def is_legacy_mode() -> bool:
    return get_runtime_mode() == RuntimeMode.LEGACY


def is_v2_mode() -> bool:
    return get_runtime_mode() == RuntimeMode.V2


def is_shadow_mode() -> bool:
    return get_runtime_mode() == RuntimeMode.SHADOW
