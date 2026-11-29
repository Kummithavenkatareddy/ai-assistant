"""
Path Sanitizer and Workspace Isolation for Sam V2.
execution/security/path_sanitizer.py

Guarantees:
- Path Traversal Protection: Eliminates traversal attacks (../../, symlink escapes, UNC paths, null bytes).
- Workspace Boundary Enforcement: Verifies all file operations resolve strictly inside authorized directories.
- Critical System Protection: Explicitly disallows writes to critical OS and credential directories.
"""

from __future__ import annotations
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Optional, List, Union

from security.approval_manager import SecurityViolationError
from security.filesystem_policy import (
    WINDOWS_RESERVED_NAMES,
    ScopedFileSystemPolicy,
    get_filesystem_policy,
    FilePermissionScope,
)
from logs.logger import logger


class PathTraversalError(SecurityViolationError):
    """Raised when a path attempts directory traversal outside authorized workspace."""
    pass


class ForbiddenPathError(SecurityViolationError):
    """Raised when a path targets a protected system directory."""
    pass


# Default protected paths that should never be modified or accessed by automation
PROTECTED_SYSTEM_PATHS = [
    Path(os.environ.get("SystemRoot", "C:\\Windows")).resolve(),
    Path(os.environ.get("ProgramFiles", "C:\\Program Files")).resolve(),
    Path(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")).resolve(),
    (Path.home() / ".ssh").resolve(),
    (Path.home() / ".aws").resolve(),
    (Path.home() / ".gnupg").resolve(),
]


class PathSanitizer:
    """
    Authoritative filesystem path sanitizer and sandbox boundary validator.
    """

    def __init__(self, allowed_roots: Optional[List[Union[str, Path]]] = None):
        self.allowed_roots: List[Path] = []
        if allowed_roots:
            self.set_allowed_roots(allowed_roots)
        else:
            # Default to current working directory and system temp directory
            self.allowed_roots = [
                Path.cwd().resolve(),
                Path(tempfile.gettempdir()).resolve(),
            ]

    def set_allowed_roots(self, roots: List[Union[str, Path]]) -> None:
        """Sets the authorized workspace roots."""
        self.allowed_roots = [Path(r).expanduser().resolve() for r in roots]

    def add_allowed_root(self, root: Union[str, Path]) -> None:
        """Adds a permitted root directory."""
        resolved = Path(root).expanduser().resolve()
        if resolved not in self.allowed_roots:
            self.allowed_roots.append(resolved)

    def sanitize_path(
        self,
        raw_path: Union[str, Path],
        allowed_roots: Optional[List[Union[str, Path]]] = None,
        check_exists: bool = False,
    ) -> Path:
        """
        Validates, canonicalizes, and verifies that raw_path resides strictly within an authorized workspace root.
        
        Args:
            raw_path: The user or agent provided path.
            allowed_roots: Specific allowed roots for this check (defaults to instance allowed_roots).
            check_exists: If True, asserts the path exists on disk.
            
        Returns:
            Resolved, canonical Path object.
            
        Raises:
            PathTraversalError: If the path escapes the allowed roots.
            ForbiddenPathError: If the path targets a sensitive system location.
            FileNotFoundError: If check_exists is True and the path does not exist.
        """
        if raw_path is None:
            raise PathTraversalError("Path cannot be None.")

        path_str = str(raw_path).strip()
        if not path_str:
            raise PathTraversalError("Path cannot be empty.")

        # Guard against null-byte injection
        if "\x00" in path_str:
            raise PathTraversalError(f"Null byte detected in path: {raw_path!r}")

        # Guard against UNC and raw device prefix escapes
        if ScopedFileSystemPolicy.contains_unc_or_device_escape(path_str):
            raise PathTraversalError(f"UNC network paths and raw device escapes are rejected: {raw_path!r}")

        # Guard against Windows DOS reserved device names (CON, NUL, AUX, PRN, COM*, LPT*)
        parts = re.split(r"[\\/]", path_str)
        for part in parts:
            if ScopedFileSystemPolicy.is_dos_device_name(part):
                raise ForbiddenPathError(f"Path segment '{part}' matches reserved Windows DOS device name.")

        # Expand user and resolve symlinks and relative references
        try:
            resolved = Path(path_str).expanduser().resolve()
        except Exception as e:
            raise PathTraversalError(f"Failed to resolve path '{raw_path}': {e}")

        # Check for protected system directories
        for forbidden in PROTECTED_SYSTEM_PATHS:
            try:
                if resolved == forbidden or resolved.is_relative_to(forbidden):
                    raise ForbiddenPathError(f"Path '{resolved}' targets protected system directory '{forbidden}'.")
            except (AttributeError, ValueError):
                pass

        # Check for SAM internal database and secret files
        policy = get_filesystem_policy()
        for internal in policy.internal_protected_paths:
            try:
                if resolved == internal or resolved.is_relative_to(internal):
                    raise ForbiddenPathError(f"Path targets protected SAM internal state: {internal.name}")
            except (AttributeError, ValueError):
                pass

        lower_name = resolved.name.lower()
        if lower_name.startswith("memory.db") or lower_name.endswith((".db-wal", ".db-shm")):
            raise ForbiddenPathError("Direct access to SQLite database files is strictly forbidden.")

        # Check against allowed roots
        effective_roots = (
            [Path(r).expanduser().resolve() for r in allowed_roots]
            if allowed_roots is not None
            else self.allowed_roots
        )

        if effective_roots:
            is_contained = False
            for root in effective_roots:
                try:
                    resolved.relative_to(root)
                    is_contained = True
                    break
                except ValueError:
                    continue

            if not is_contained:
                raise PathTraversalError(
                    f"Path '{resolved}' traverses outside authorized workspace boundaries: {effective_roots}"
                )

        if check_exists and not resolved.exists():
            raise FileNotFoundError(f"Path does not exist: {resolved}")

        return resolved


# Global singleton instance for system-wide access
_default_sanitizer: Optional[PathSanitizer] = None


def get_path_sanitizer() -> PathSanitizer:
    global _default_sanitizer
    if _default_sanitizer is None:
        _default_sanitizer = PathSanitizer()
    return _default_sanitizer


__all__ = [
    "PathSanitizer",
    "PathTraversalError",
    "ForbiddenPathError",
    "get_path_sanitizer",
    "PROTECTED_SYSTEM_PATHS",
]
