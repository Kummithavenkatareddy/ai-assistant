"""
Unit and Integration Tests for Phase 5: Agent Harness, Sandbox, and Filesystem Execution.
Verifies:
- PathSanitizer traversal detection, null-byte blocking, and forbidden system directory shielding.
- Filesystem adapter integration (FileListTool, FileReadTool, FileWriteTool, FileDeleteTool).
- Terminal process execution hardening and process tree kill on cancellation/timeout.
"""

import os
import time
import pytest
from pathlib import Path

from execution.security.path_sanitizer import (
    PathSanitizer,
    PathTraversalError,
    ForbiddenPathError,
    get_path_sanitizer,
    PROTECTED_SYSTEM_PATHS,
)
from execution.adapters.files import (
    FileListTool,
    FileReadTool,
    FileWriteTool,
    FileDeleteTool,
)
from execution.drivers.desktop.terminal_actions import (
    execute_command,
    kill_process_tree,
)
from core.cancellation.token import CancellationToken
from security.capability import CapabilitySigner


@pytest.fixture
def workspace_env(tmp_path):
    """Sets up an isolated workspace sandbox."""
    workspace = tmp_path / "sandbox_workspace"
    workspace.mkdir()
    sanitizer = PathSanitizer(allowed_roots=[workspace])
    return workspace, sanitizer


class TestPathSanitizer:
    """Verifies low-level path traversal protection and forbidden directory enforcement."""

    def test_valid_path_inside_workspace_accepted(self, workspace_env):
        workspace, sanitizer = workspace_env
        valid_file = workspace / "nested" / "doc.txt"
        valid_file.parent.mkdir()
        valid_file.write_text("safe content")

        resolved = sanitizer.sanitize_path(valid_file)
        assert resolved == valid_file.resolve()

    def test_path_traversal_outside_workspace_rejected(self, workspace_env):
        workspace, sanitizer = workspace_env
        traversal_path = workspace / ".." / "escaped.txt"

        with pytest.raises(PathTraversalError):
            sanitizer.sanitize_path(traversal_path)

    def test_null_byte_injection_rejected(self, workspace_env):
        workspace, sanitizer = workspace_env
        bad_path = str(workspace / "file.txt\x00.exe")

        with pytest.raises(PathTraversalError):
            sanitizer.sanitize_path(bad_path)

    def test_empty_or_none_path_rejected(self, workspace_env):
        _, sanitizer = workspace_env
        with pytest.raises(PathTraversalError):
            sanitizer.sanitize_path("")
        with pytest.raises(PathTraversalError):
            sanitizer.sanitize_path(None)

    def test_forbidden_system_directory_rejected(self, workspace_env):
        _, sanitizer = workspace_env
        for protected in PROTECTED_SYSTEM_PATHS:
            with pytest.raises(ForbiddenPathError):
                sanitizer.sanitize_path(protected)


class TestFilesystemAdaptersPathSanitization:
    """Verifies that all filesystem adapter tools enforce PathSanitizer boundaries."""

    def test_file_read_blocks_path_traversal(self):
        tool = FileReadTool()
        result = tool.execute(params={"file_path": "../../Windows/System32/drivers/etc/hosts"})
        assert result.success is False
        assert "Security violation" in result.error or "PathTraversalError" in result.error_type or "ForbiddenPathError" in result.error_type

    def test_file_write_blocks_path_traversal(self):
        tool = FileWriteTool()
        result = tool.execute(params={"file_path": "../../escaped_write.txt", "content": "malicious"})
        assert result.success is False
        assert "Security violation" in result.error or "PathTraversalError" in result.error_type or "ForbiddenPathError" in result.error_type

    def test_file_delete_blocks_path_traversal(self):
        tool = FileDeleteTool()
        from security.capability import get_capability_signer
        signer = get_capability_signer()
        from security.approval_manager import canonicalize_arguments, compute_payload_sha256
        args = {"path": "../../../system.ini"}
        cap = signer.sign_capability(
            task_id="t-del-trav",
            attempt_id="att-del-trav",
            approval_id="appr-del-trav",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments(args)),
        )
        # Even WITH valid capability, traversal is strictly blocked by PathSanitizer
        result = tool.execute(params=args, capability=cap)
        assert result.success is False
        assert "Security violation" in result.error or "PathTraversalError" in result.error_type

    def test_file_list_blocks_path_traversal(self):
        tool = FileListTool()
        result = tool.execute(params={"directory_path": "../../Windows"})
        assert result.success is False


class TestTerminalProcessHardening:
    """Verifies child process execution, cancellation, and timeout process-tree termination."""

    def test_safe_terminal_command_succeeds(self):
        success, output = execute_command("echo hello_world", timeout=5)
        assert success is True
        assert "hello_world" in output

    def test_cooperative_cancellation_terminates_process_tree(self):
        token = CancellationToken(name="TermCancel")
        # Start a process that sleeps or pings
        cmd = "python -c \"import time; time.sleep(10)\""

        # Cancel token after small delay in background
        import threading
        def delayed_cancel():
            time.sleep(0.2)
            token.cancel("User aborted shell")

        threading.Thread(target=delayed_cancel, daemon=True).start()

        start = time.time()
        success, output = execute_command(cmd, timeout=10, cancellation_token=token)
        elapsed = time.time() - start

        assert success is False
        assert "cancelled" in output.lower()
        # Ensure it didn't block for the full 10s sleep
        assert elapsed < 3.0

    def test_timeout_terminates_process_tree(self):
        cmd = "python -c \"import time; time.sleep(10)\""
        start = time.time()
        success, output = execute_command(cmd, timeout=1)
        elapsed = time.time() - start

        assert success is False
        assert "timed out" in output.lower()
        # Ensure timeout was enforced near 1s without hanging for 10s
        assert elapsed < 4.0
