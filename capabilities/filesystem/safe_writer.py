"""
Safe Staged Filesystem Writer and Recoverable Deletion Engine for SAM.
execution/adapters/safe_writer.py

Implements transactional, fail-safe file operations:
1. Staged writes: Proposed content is written to a temporary file in the destination's directory (same volume).
2. Content integrity: Computes SHA-256 digest of content before execution and binds it.
3. Flush & Fsync: Guarantees disk persistence before atomic replacement.
4. Atomic replacement: Uses os.replace to replace destination atomically.
5. Backup & Rollback: Preserves recoverable copy of existing files during modification;
   cleans up without leaving partially written or corrupted files on failure.
6. Recoverable deletion: Moves files/directories to an application-controlled .sam_trash directory
   with indexed metadata instead of immediate unrecoverable destruction.
"""

from __future__ import annotations
import os
import sys
import json
import time
import uuid
import shutil
import hashlib
import difflib
import threading
from pathlib import Path
from typing import Optional, Dict, Any, Union, Tuple
from dataclasses import dataclass, field

from logs.logger import logger
from security.approval_manager import SecurityViolationError
from security.filesystem_policy import (
    ScopedFileSystemPolicy,
    get_filesystem_policy,
    FilePermissionScope,
    ForbiddenResourceError,
    PermissionDeniedError,
)
from capabilities.filesystem.path_sanitizer import (
    assert_no_reparse_chain,
    get_path_sanitizer,
    is_reparse_point,
    verify_handle_path_on_windows,
)


@dataclass
class SafeWriteResult:
    """Outcome of a staged or completed safe write operation."""
    success: bool
    file_path: Path
    bytes_written: int = 0
    content_sha256: str = ""
    is_overwrite: bool = False
    backup_path: Optional[Path] = None
    diff_summary: Optional[str] = None
    error: Optional[str] = None


@dataclass
class StagedWrite:
    """Represents proposed file content staged for review and approval."""
    stage_id: str
    target_path: Path
    staged_path: Path
    content_sha256: str
    is_overwrite: bool
    bytes_count: int
    diff_summary: str
    created_at: float = field(default_factory=time.time)


class SafeFileWriter:
    """
    Transactional file operations manager ensuring data integrity and safe rollback.
    """

    def __init__(self, trash_dir: Optional[Union[str, Path]] = None) -> None:
        self.policy = get_filesystem_policy()
        if trash_dir:
            resolved_trash = Path(trash_dir)
        elif os.environ.get("SAM_TRASH_DIR"):
            resolved_trash = Path(os.environ["SAM_TRASH_DIR"])
        elif os.environ.get("SAM_DATA_DIR"):
            resolved_trash = Path(os.environ["SAM_DATA_DIR"]) / ".sam_trash"
        else:
            resolved_trash = self.policy.project_root / ".sam_trash"
        self.trash_dir = resolved_trash.resolve()
        self._staged_writes: Dict[str, StagedWrite] = {}

    def _ensure_trash_dir(self) -> Path:
        """Ensures the application trash directory exists."""
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        return self.trash_dir

    @staticmethod
    def compute_sha256(content: Union[str, bytes]) -> str:
        """Calculates SHA-256 digest of text or bytes."""
        raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
        return hashlib.sha256(raw_bytes).hexdigest()

    def generate_preview(
        self,
        target_path: Union[str, Path],
        new_content: Union[str, bytes],
        session_id: str = "default_session",
    ) -> Dict[str, Any]:
        """
        Generates a human-meaningful change summary and unified diff for existing or new files.
        """
        canonical = self.policy.canonicalize_path(target_path)
        is_existing = canonical.exists() and canonical.is_file()
        content_hash = self.compute_sha256(new_content)
        new_str = new_content if isinstance(new_content, str) else new_content.decode("utf-8", errors="replace")

        if is_existing:
            try:
                with open(canonical, "r", encoding="utf-8", errors="replace") as f:
                    old_str = f.read()
                old_lines = old_str.splitlines(keepends=True)
                new_lines = new_str.splitlines(keepends=True)
                diff = "".join(difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile=f"a/{canonical.name}",
                    tofile=f"b/{canonical.name}",
                    n=3,
                ))
                summary = diff if diff else "(No changes detected)"
            except Exception as e:
                summary = f"(Existing file could not be read for diff: {e})"
        else:
            summary = f"New file creation ({len(new_str.splitlines())} lines, {len(new_str)} chars)"

        return {
            "target_path": str(canonical),
            "is_overwrite": is_existing,
            "content_sha256": content_hash,
            "bytes_count": len(new_content.encode("utf-8") if isinstance(new_content, str) else new_content),
            "diff_summary": summary,
        }

    def stage_write(
        self,
        target_path: Union[str, Path],
        content: Union[str, bytes],
        session_id: str = "default_session",
    ) -> StagedWrite:
        """
        Stages proposed write content to a temporary file in the destination's directory.
        """
        canonical = self.policy.canonicalize_path(target_path)
        if os.path.lexists(canonical) and is_reparse_point(canonical):
            raise SecurityViolationError(
                f"Refusing to stage write onto symlink/reparse target: '{canonical}'."
            )
        parent_dir = canonical.parent
        parent_dir.mkdir(parents=True, exist_ok=True)
        assert_no_reparse_chain(parent_dir, parent_dir.resolve(), get_path_sanitizer().allowed_roots)

        stage_id = f"stage_{uuid.uuid4().hex[:12]}"
        staged_tmp = parent_dir / f".sam_tmp_{stage_id}.tmp"

        raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
        content_hash = hashlib.sha256(raw_bytes).hexdigest()
        preview = self.generate_preview(canonical, content, session_id=session_id)

        try:
            with open(staged_tmp, "wb") as f:
                f.write(raw_bytes)
                f.flush()
                os.fsync(f.fileno())
        except Exception as e:
            if staged_tmp.exists():
                try:
                    os.remove(staged_tmp)
                except Exception:
                    pass
            raise IOError(f"Failed to stage write content: {e}")

        staged_obj = StagedWrite(
            stage_id=stage_id,
            target_path=canonical,
            staged_path=staged_tmp,
            content_sha256=content_hash,
            is_overwrite=canonical.exists(),
            bytes_count=len(raw_bytes),
            diff_summary=preview["diff_summary"],
        )
        self._staged_writes[stage_id] = staged_obj
        return staged_obj

    def commit_staged_write(
        self,
        stage_id: str,
        expected_sha256: Optional[str] = None,
        create_backup: bool = True,
    ) -> SafeWriteResult:
        """
        Commits a previously staged write atomically via os.replace.
        Validates content integrity hash before replacing.
        """
        staged = self._staged_writes.get(stage_id)
        if not staged:
            return SafeWriteResult(
                success=False,
                file_path=Path(""),
                error=f"Staged write '{stage_id}' not found.",
            )

        if not staged.staged_path.exists():
            return SafeWriteResult(
                success=False,
                file_path=staged.target_path,
                error="Staged temporary file is missing from disk.",
            )

        # Integrity verification
        with open(staged.staged_path, "rb") as f:
            actual_hash = hashlib.sha256(f.read()).hexdigest()

        if expected_sha256 and actual_hash != expected_sha256:
            # Hash mismatch — purge staged file immediately
            try:
                os.remove(staged.staged_path)
            except Exception:
                pass
            del self._staged_writes[stage_id]
            return SafeWriteResult(
                success=False,
                file_path=staged.target_path,
                error=f"Integrity check failed: Expected SHA-256 {expected_sha256}, got {actual_hash}.",
            )

        target = staged.target_path
        backup_path: Optional[Path] = None

        try:
            # Re-verify target and parent immediately before atomic commit (mitigates TOCTOU swaps)
            if os.path.lexists(target) and is_reparse_point(target):
                raise SecurityViolationError(
                    f"Target path became a symlink/reparse point before commit: '{target}'."
                )
            if os.path.lexists(target.parent) and is_reparse_point(target.parent):
                parent_resolved = target.parent.resolve()
                allowed_roots = get_path_sanitizer().allowed_roots
                if allowed_roots and not any(
                    parent_resolved == r or parent_resolved.is_relative_to(r)
                    for r in allowed_roots
                ):
                    raise SecurityViolationError(
                        f"Target parent escaped allowed roots before commit: '{target.parent}' -> '{parent_resolved}'."
                    )

            # Create backup if modifying existing file
            if target.exists() and create_backup:
                backup_path = target.parent / f".sam_bak_{stage_id}_{target.name}.bak"
                shutil.copy2(target, backup_path)

            # Atomic replace on same filesystem volume
            os.replace(staged.staged_path, target)

            # Remove staged reference
            del self._staged_writes[stage_id]

            logger.info(
                f"[SafeFileWriter] Atomically wrote {staged.bytes_count} bytes to '{target}' "
                f"(sha256={actual_hash[:12]}..., backup={backup_path.name if backup_path else 'none'})"
            )

            return SafeWriteResult(
                success=True,
                file_path=target,
                bytes_written=staged.bytes_count,
                content_sha256=actual_hash,
                is_overwrite=staged.is_overwrite,
                backup_path=backup_path,
                diff_summary=staged.diff_summary,
            )

        except Exception as exc:
            logger.error(f"[SafeFileWriter] Atomic replacement error on '{target}': {exc}", exc_info=True)
            # Rollback if target was corrupted and backup exists
            if backup_path and backup_path.exists() and not target.exists():
                try:
                    os.replace(backup_path, target)
                except Exception:
                    pass

            # Cleanup staged tmp
            if staged.staged_path.exists():
                try:
                    os.remove(staged.staged_path)
                except Exception:
                    pass

            if stage_id in self._staged_writes:
                del self._staged_writes[stage_id]

            return SafeWriteResult(
                success=False,
                file_path=target,
                error=f"Failed to atomically write file '{target}': {exc}",
            )

    def write_atomic(
        self,
        target_path: Union[str, Path],
        content: Union[str, bytes],
        session_id: str = "default_session",
        create_backup: bool = True,
    ) -> SafeWriteResult:
        """
        Convenience execution helper: Stages, verifies, and commits in one transactional workflow.
        """
        staged = self.stage_write(target_path, content, session_id=session_id)
        return self.commit_staged_write(
            stage_id=staged.stage_id,
            expected_sha256=staged.content_sha256,
            create_backup=create_backup,
        )

    def create_new_atomic(
        self,
        target_path: Union[str, Path],
        content: Union[str, bytes],
        session_id: str = "default_session",
    ) -> SafeWriteResult:
        """
        Atomically creates a brand-new file using O_CREAT | O_EXCL so concurrent creation
        or symlink placement at the destination fails closed without clobbering.
        """
        canonical = self.policy.canonicalize_path(target_path)
        sanitizer = get_path_sanitizer()
        assert_no_reparse_chain(target_path, canonical, sanitizer.allowed_roots)
        parent_dir = canonical.parent
        parent_dir.mkdir(parents=True, exist_ok=True)
        assert_no_reparse_chain(parent_dir, parent_dir.resolve(), sanitizer.allowed_roots)

        raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
        content_hash = hashlib.sha256(raw_bytes).hexdigest()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)

        fd: Optional[int] = None
        created = False
        try:
            fd = os.open(str(canonical), flags, 0o600)
            created = True
            ok, err_msg, _ = verify_handle_path_on_windows(fd, canonical, sanitizer.allowed_roots)
            if not ok:
                raise SecurityViolationError(err_msg)
            view = memoryview(raw_bytes)
            written = 0
            while written < len(raw_bytes):
                written += os.write(fd, view[written:])
            os.fsync(fd)
            os.close(fd)
            fd = None
            return SafeWriteResult(
                success=True,
                file_path=canonical,
                bytes_written=len(raw_bytes),
                content_sha256=content_hash,
                is_overwrite=False,
                diff_summary=f"Created new file ({len(raw_bytes)} bytes)",
            )
        except FileExistsError:
            return SafeWriteResult(
                success=False,
                file_path=canonical,
                error=f"File already exists: {canonical}",
            )
        except Exception as exc:
            if fd is not None:
                try:
                    os.close(fd)
                except Exception:
                    pass
            if created:
                try:
                    os.unlink(canonical)
                except Exception:
                    pass
            return SafeWriteResult(
                success=False,
                file_path=canonical,
                error=str(exc),
            )

    def safe_delete(
        self,
        target_path: Union[str, Path],
        recursive: bool = False,
        session_id: str = "default_session",
    ) -> Tuple[bool, str, Optional[Path]]:
        """
        Performs recoverable deletion: Moves the target to .sam_trash instead of unrecoverable removal.
        Returns: (success, message, trash_destination)
        """
        canonical = self.policy.canonicalize_path(target_path)
        sanitizer = get_path_sanitizer()
        assert_no_reparse_chain(target_path, canonical, sanitizer.allowed_roots)
        if os.path.lexists(canonical) and is_reparse_point(canonical):
            return False, f"Security violation: Refusing to delete symlink/reparse point '{canonical}'.", None

        if not canonical.exists():
            return False, f"Target path does not exist: {canonical}", None

        if canonical.is_dir() and not recursive:
            # Check if directory is empty
            if any(canonical.iterdir()):
                return False, f"Directory '{canonical}' is not empty and recursive=False.", None

        trash_root = self._ensure_trash_dir()
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        trash_id = f"{timestamp}_{uuid.uuid4().hex[:6]}_{canonical.name}"
        dest_trash = trash_root / trash_id

        try:
            shutil.move(str(canonical), str(dest_trash))

            # Record in trash index
            index_file = trash_root / "trash_index.json"
            index: Dict[str, Any] = {}
            if index_file.exists():
                try:
                    with open(index_file, "r", encoding="utf-8") as f:
                        index = json.load(f)
                except Exception:
                    index = {}

            index[trash_id] = {
                "original_path": str(canonical),
                "deleted_at": time.time(),
                "time_str": timestamp,
                "is_directory": dest_trash.is_dir(),
                "session_id": session_id,
            }

            with open(index_file, "w", encoding="utf-8") as f:
                json.dump(index, f, indent=2)

            logger.info(f"[SafeFileWriter] Recoverably moved '{canonical}' to trash '{dest_trash}'")
            return True, f"Successfully moved to trash: {canonical}", dest_trash

        except Exception as exc:
            logger.error(f"[SafeFileWriter] Safe delete error on '{canonical}': {exc}", exc_info=True)
            return False, f"Error deleting path '{canonical}': {exc}", None


# Global Singleton
_global_writer: Optional[SafeFileWriter] = None
_writer_lock = threading.Lock()


def get_safe_file_writer() -> SafeFileWriter:
    global _global_writer
    if _global_writer is None:
        with _writer_lock:
            if _global_writer is None:
                _global_writer = SafeFileWriter()
    return _global_writer

