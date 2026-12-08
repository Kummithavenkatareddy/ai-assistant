"""
Path Sanitizer and Workspace Isolation for Sam V2.
execution/security/path_sanitizer.py

Guarantees:
- Path Traversal Protection: Eliminates traversal attacks (../../, symlink escapes, UNC paths, null bytes).
- Workspace Boundary Enforcement: Verifies all file operations resolve strictly inside authorized directories.
- Critical System Protection: Explicitly disallows writes to critical OS and credential directories.
"""

from __future__ import annotations
import ctypes
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Optional, List, Union, Tuple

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


def is_reparse_point(path: Union[str, Path]) -> bool:
    """Returns True if path is a symlink or Windows NTFS reparse point (e.g. junction)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    if file_attrs and (file_attrs & reparse_flag):
        return True
    return False


def _normalize_win32_final_path(raw_final: str) -> str:
    """Strips Windows extended-length device prefixes from GetFinalPathNameByHandleW output."""
    if raw_final.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw_final[8:]
    if raw_final.startswith("\\\\?\\"):
        return raw_final[4:]
    return raw_final


def verify_handle_path_on_windows(
    fd: int,
    expected_canonical: Union[str, Path],
    allowed_roots: Optional[List[Path]] = None,
) -> Tuple[bool, str, Optional[Path]]:
    """
    Verifies an already-open OS file descriptor against expected_canonical and allowed_roots.

    On Windows, resolves the handle via kernel32!GetFinalPathNameByHandleW so that
    double-open gaps and symlink/junction redirection before open are detected on the
    exact open handle. Note: user-space Win32 handle checks mitigate check-then-open races
    on the handle itself, but cannot replicate kernel-level minifilter/OPEN_BY_FILE_ID locks.
    """
    expected = Path(expected_canonical).resolve()
    effective_roots = allowed_roots if allowed_roots is not None else get_path_sanitizer().allowed_roots
    policy = get_filesystem_policy()

    if sys.platform == "win32":
        import msvcrt  # noqa: PLC0415

        try:
            handle = msvcrt.get_osfhandle(fd)
            buf_size = 32768
            buf = ctypes.create_unicode_buffer(buf_size)
            length = ctypes.windll.kernel32.GetFinalPathNameByHandleW(
                ctypes.c_void_p(handle),
                buf,
                buf_size,
                0,  # FILE_NAME_NORMALIZED | VOLUME_NAME_DOS
            )
            if length == 0 or length >= buf_size:
                return False, f"GetFinalPathNameByHandleW failed for handle (length={length}).", None
            actual_str = _normalize_win32_final_path(buf.value)
            actual = Path(actual_str).resolve()
        except Exception as exc:
            return False, f"Failed to verify Windows file handle path: {exc}", None

        if os.path.normcase(os.path.normpath(str(actual))) != os.path.normcase(os.path.normpath(str(expected))):
            return (
                False,
                f"Handle path mismatch (possible TOCTOU/reparse redirection): expected '{expected}', got '{actual}'.",
                actual,
            )
    else:
        actual = expected
        try:
            st_fd = os.fstat(fd)
            if expected.exists():
                st_path = os.stat(expected)
                if (st_fd.st_dev, st_fd.st_ino) != (st_path.st_dev, st_path.st_ino):
                    return False, "File descriptor inode/device mismatch (possible TOCTOU swap).", None
        except Exception as exc:
            return False, f"Failed to verify POSIX file handle identity: {exc}", None

    # Validate protected system/internal paths and allowed roots on the handle-resolved path
    for forbidden in PROTECTED_SYSTEM_PATHS:
        try:
            if actual == forbidden or actual.is_relative_to(forbidden):
                return False, f"Handle targets protected system path '{forbidden}'.", actual
        except (AttributeError, ValueError):
            pass

    for internal in policy.internal_protected_paths:
        try:
            if actual == internal or actual.is_relative_to(internal):
                return False, f"Handle targets protected SAM internal state '{internal.name}'.", actual
        except (AttributeError, ValueError):
            pass

    if effective_roots:
        contained = False
        for root in effective_roots:
            try:
                actual.relative_to(root)
                contained = True
                break
            except ValueError:
                continue
        if not contained:
            return False, f"Handle path '{actual}' escapes authorized workspace boundaries.", actual

    return True, "", actual


def assert_no_reparse_chain(
    raw_path: Union[str, Path],
    resolved_canonical: Path,
    allowed_roots: Optional[List[Path]] = None,
) -> None:
    """
    Verifies no intermediate subpath or leaf strictly inside allowed_roots is a reparse point/symlink
    that redirects outside allowed_roots or diverges from resolved_canonical.
    """
    roots = [Path(r).resolve() for r in (allowed_roots or [])]
    if not roots:
        return

    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = (Path.cwd() / candidate).absolute()

    # Walk parent chain downward only for components strictly inside an allowed root
    chain: List[Path] = [candidate] + list(candidate.parents)
    for node in chain:
        inside_root = False
        for root in roots:
            try:
                if node != root and node.is_relative_to(root):
                    inside_root = True
                    break
            except (AttributeError, ValueError):
                continue
        if inside_root and os.path.lexists(node) and is_reparse_point(node):
            target_resolved = Path(node).resolve()
            still_contained = any(
                (target_resolved == r or target_resolved.is_relative_to(r))
                for r in roots
            )
            if not still_contained:
                raise PathTraversalError(
                    f"Reparse point/symlink escape detected at '{node}' -> '{target_resolved}'."
                )
            # Also reject leaf reparse points directly to prevent symlink swap confusion
            if node == candidate:
                raise PathTraversalError(
                    f"Direct symlink/reparse-point target is disallowed for safety: '{node}'."
                )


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

        assert_no_reparse_chain(path_str, resolved, effective_roots)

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
    "is_reparse_point",
    "verify_handle_path_on_windows",
    "assert_no_reparse_chain",
]
