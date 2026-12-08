"""
Scoped Filesystem Permission Policy Engine for SAM.
security/filesystem_policy.py

Enforces fine-grained, session/task-scoped access control over filesystem resources:
- Granular permission scopes: READ, WRITE, DELETE, LIST, TRAVERSE.
- Strict isolation: Read permission does NOT grant Write or Delete; Write does NOT grant Delete.
- Windows-specific hardening: Blocks DOS device names (CON, NUL, AUX, PRN, COM*, LPT*),
  UNC/reparse point escapes, and path traversal.
- SAM Self-Protection: Strictly guards internal databases (database/memory.db*),
  credentials (.env), and configuration from accidental or unauthorized access.
"""

from __future__ import annotations
import os
import re
import sys
import time
import threading
from enum import Enum, auto
from pathlib import Path
from typing import Dict, Set, List, Optional, Union, Tuple
from dataclasses import dataclass, field

from logs.logger import logger
from security.approval_manager import SecurityViolationError


class FilePermissionScope(str, Enum):
    """Specific permission scopes for filesystem interaction."""
    READ = "READ"
    WRITE = "WRITE"
    DELETE = "DELETE"
    LIST = "LIST"
    TRAVERSE = "TRAVERSE"


class FilesystemSecurityViolationError(SecurityViolationError):
    """Raised when an operation attempts to violate filesystem security or access an unauthorized path."""
    pass


class ForbiddenResourceError(FilesystemSecurityViolationError):
    """Raised when an operation targets protected system, credential, or internal database files."""
    pass


class PermissionDeniedError(FilesystemSecurityViolationError):
    """Raised when an operation lacks explicit scoped authorization."""
    pass


# Reserved Windows device names that must be rejected regardless of extension or casing
WINDOWS_RESERVED_NAMES = frozenset({
    "con", "prn", "aux", "nul",
    "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9",
    "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
})

# System-level protected directories
PROTECTED_SYSTEM_PATHS = [
    Path(os.environ.get("SystemRoot", "C:\\Windows")).resolve(),
    Path(os.environ.get("ProgramFiles", "C:\\Program Files")).resolve(),
    Path(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")).resolve(),
    (Path.home() / ".ssh").resolve(),
    (Path.home() / ".aws").resolve(),
    (Path.home() / ".gnupg").resolve(),
]


@dataclass
class ScopedPermissionGrant:
    """Represents an explicitly granted permission scope over a path."""
    canonical_path: Path
    scopes: Set[FilePermissionScope]
    is_directory: bool = False
    recursive: bool = False
    session_id: str = "default_session"
    task_id: Optional[str] = None
    granted_at: float = field(default_factory=time.time)
    expires_at: Optional[float] = None
    revoked: bool = False

    @property
    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return time.time() > self.expires_at

    @property
    def is_valid(self) -> bool:
        return not self.revoked and not self.is_expired


class ScopedFileSystemPolicy:
    """
    Authoritative policy engine for fine-grained filesystem permission checking.
    """

    def __init__(self, project_root: Optional[Union[str, Path]] = None) -> None:
        self._lock = threading.RLock()
        self._grants: Dict[str, List[ScopedPermissionGrant]] = {}  # session_id -> list of grants
        self.project_root = Path(project_root or os.getcwd()).resolve()
        
        # Protected internal directories and files within SAM
        self.internal_protected_paths = [
            (self.project_root / "database").resolve(),
            (self.project_root / ".env").resolve(),
            (self.project_root / ".git").resolve(),
        ]
        if os.environ.get("SAM_DATA_DIR"):
            sam_data_path = Path(os.environ["SAM_DATA_DIR"]).resolve()
            self.internal_protected_paths.append((sam_data_path / "database").resolve())
            self.internal_protected_paths.append(sam_data_path)

    @staticmethod
    def is_dos_device_name(name_or_path: str) -> bool:
        """
        Detects if a path or filename matches a Windows reserved DOS device name
        such as CON, NUL, AUX, PRN, COM1-9, LPT1-9, including with extensions (e.g. nul.txt).
        """
        if not name_or_path:
            return False
        # Extract filename component
        base = os.path.basename(name_or_path).split(".")[0].strip().lower()
        return base in WINDOWS_RESERVED_NAMES

    @staticmethod
    def contains_unc_or_device_escape(raw_path: str) -> bool:
        """
        Detects raw device prefixes or UNC paths that could escape local drive scoping.
        """
        norm = raw_path.replace("/", "\\").strip()
        if norm.startswith(("\\\\.\\", "\\\\?\\")):
            return True
        # UNC network shares (e.g. \\server\share)
        if norm.startswith("\\\\") and not norm.startswith("\\\\\\"):
            return True
        return False

    def is_protected_target(self, path: Union[str, Path]) -> Tuple[bool, str]:
        """
        Determines whether a path targets an internal SAM database, credential file,
        system directory, or reserved Windows device name.
        """
        raw_str = str(path).strip()
        if not raw_str:
            return True, "Path is empty."

        # Check null byte injection
        if "\x00" in raw_str:
            return True, "Path contains null-byte character."

        # Check UNC / Device prefix
        if self.contains_unc_or_device_escape(raw_str):
            return True, "UNC network paths and raw device prefixes are forbidden."

        # Check DOS device names in any path segment
        parts = re.split(r"[\\/]", raw_str)
        for part in parts:
            if self.is_dos_device_name(part):
                return True, f"Path segment '{part}' matches reserved Windows DOS device name."

        # Resolve path safely
        try:
            resolved = Path(raw_str).expanduser().resolve()
        except Exception as e:
            return True, f"Failed to canonicalize path: {e}"

        # Check Windows system paths
        for sys_path in PROTECTED_SYSTEM_PATHS:
            try:
                if resolved == sys_path or resolved.is_relative_to(sys_path):
                    return True, f"Path resides within protected system directory: {sys_path}"
            except (AttributeError, ValueError):
                pass

        # Check SAM internal database and secret files
        for internal in self.internal_protected_paths:
            try:
                if resolved == internal or resolved.is_relative_to(internal):
                    return True, f"Path targets protected SAM internal state or secret: {internal.name}"
            except (AttributeError, ValueError):
                pass

        # Explicit check for memory.db and SQLite sidecars anywhere
        lower_name = resolved.name.lower()
        if lower_name.startswith("memory.db") or lower_name.endswith((".db-wal", ".db-shm")):
            return True, "Direct access to SQLite database files is strictly forbidden."

        return False, ""

    def canonicalize_path(self, raw_path: Union[str, Path]) -> Path:
        """
        Validates and canonicalizes a path, ensuring no null bytes, device names, or system escapes.
        """
        is_prot, reason = self.is_protected_target(raw_path)
        if is_prot:
            raise ForbiddenResourceError(f"Access forbidden: {reason}")

        try:
            resolved = Path(raw_path).expanduser().resolve()
        except Exception as e:
            raise FilesystemSecurityViolationError(f"Cannot resolve path '{raw_path}': {e}")

        return resolved

    def grant_scope(
        self,
        path: Union[str, Path],
        scopes: Set[FilePermissionScope],
        is_directory: bool = False,
        recursive: bool = False,
        session_id: str = "default_session",
        task_id: Optional[str] = None,
        ttl_seconds: Optional[float] = 3600.0,
    ) -> ScopedPermissionGrant:
        """
        Authoritatively registers an explicit permission scope over a path for a session/task.
        """
        canonical = self.canonicalize_path(path)
        expires_at = (time.time() + ttl_seconds) if ttl_seconds is not None else None

        grant = ScopedPermissionGrant(
            canonical_path=canonical,
            scopes=set(scopes),
            is_directory=is_directory,
            recursive=recursive,
            session_id=session_id,
            task_id=task_id,
            expires_at=expires_at,
        )

        with self._lock:
            if session_id not in self._grants:
                self._grants[session_id] = []
            self._grants[session_id].append(grant)

        logger.info(
            f"[FilesystemPolicy] Granted scopes {[s.value for s in scopes]} on "
            f"'{canonical}' (is_dir={is_directory}, recursive={recursive}, session={session_id})"
        )
        return grant

    def check_permission(
        self,
        path: Union[str, Path],
        required_scope: FilePermissionScope,
        session_id: str = "default_session",
        task_id: Optional[str] = None,
    ) -> bool:
        """
        Verifies whether an operation with required_scope is authorized on path.
        """
        try:
            canonical = self.canonicalize_path(path)
        except Exception:
            return False

        with self._lock:
            grants = list(self._grants.get(session_id, []))

        # Check for matching active grant
        for g in grants:
            if not g.is_valid:
                continue

            if task_id and g.task_id and g.task_id != task_id:
                continue

            if required_scope not in g.scopes:
                continue

            # Path matching
            if g.is_directory:
                if canonical == g.canonical_path:
                    return True
                if g.recursive:
                    try:
                        if canonical.is_relative_to(g.canonical_path):
                            return True
                    except (AttributeError, ValueError):
                        pass
                else:
                    # Immediate children only
                    if canonical.parent == g.canonical_path:
                        return True
            else:
                if canonical == g.canonical_path:
                    return True

        return False

    def assert_permission(
        self,
        path: Union[str, Path],
        required_scope: FilePermissionScope,
        session_id: str = "default_session",
        task_id: Optional[str] = None,
    ) -> Path:
        """
        Asserts that the path is authorized for required_scope. Returns canonical Path.
        Raises PermissionDeniedError or ForbiddenResourceError on violation.
        """
        canonical = self.canonicalize_path(path)
        if not self.check_permission(canonical, required_scope, session_id=session_id, task_id=task_id):
            raise PermissionDeniedError(
                f"Unauthorized filesystem operation: Scope '{required_scope.value}' is not granted for '{canonical}' in session '{session_id}'."
            )
        return canonical

    def revoke_scope(self, path: Union[str, Path], session_id: str = "default_session") -> int:
        """Revokes all grants matching the canonical path in the given session."""
        try:
            canonical = self.canonicalize_path(path)
        except Exception:
            return 0

        count = 0
        with self._lock:
            for g in self._grants.get(session_id, []):
                if g.canonical_path == canonical and not g.revoked:
                    g.revoked = True
                    count += 1
        return count

    def revoke_session(self, session_id: str) -> int:
        """Revokes all grants belonging to a session (e.g. on disconnect or cleanup)."""
        count = 0
        with self._lock:
            for g in self._grants.get(session_id, []):
                if not g.revoked:
                    g.revoked = True
                    count += 1
            if session_id in self._grants:
                del self._grants[session_id]
        return count

    def reset(self) -> None:
        """Clears all grants process-wide (primarily for test fixtures)."""
        with self._lock:
            self._grants.clear()


# Global Singleton
_global_policy: Optional[ScopedFileSystemPolicy] = None
_policy_lock = threading.Lock()


def get_filesystem_policy() -> ScopedFileSystemPolicy:
    global _global_policy
    if _global_policy is None:
        with _policy_lock:
            if _global_policy is None:
                _global_policy = ScopedFileSystemPolicy()
    return _global_policy

