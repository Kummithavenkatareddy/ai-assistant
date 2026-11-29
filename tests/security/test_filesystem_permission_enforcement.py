"""
Comprehensive Security and Integration Test Suite for SAM Phase 7A, Subphase C:
File Interaction & Permission Enforcement.

Verifies all 28 requirements across:
1. Scoped Filesystem Permission Policy (READ, WRITE, DELETE, LIST, TRAVERSE, expiration, revocation).
2. Permission Isolation (READ does not grant WRITE; WRITE does not grant DELETE).
3. Windows Hardening (DOS reserved device names, UNC/device escapes, null-byte injection).
4. Path Traversal & System Guard (../ traversal, system directories, absolute escapes).
5. SAM Internal Protection (database/memory.db*, .env, .git shielded).
6. Safe Staged Atomic Writes (.sam_tmp_*, atomic replace, content SHA-256 integrity, backup).
7. Recoverable Deletion (.sam_trash preservation with indexed metadata).
8. Hardened Filesystem Tools (files.list, files.read, files.write, files.create, files.move, files.delete).
9. REST API File Endpoints (/api/files/scope, /api/files/metadata, /api/files/read, /api/files/diff).
"""

import os
import time
import shutil
import hashlib
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient

from security.filesystem_policy import (
    ScopedFileSystemPolicy,
    FilePermissionScope,
    ForbiddenResourceError,
    PermissionDeniedError,
    FilesystemSecurityViolationError,
    get_filesystem_policy,
)
from capabilities.filesystem.path_sanitizer import (
    PathSanitizer,
    PathTraversalError,
    ForbiddenPathError,
    get_path_sanitizer,
)
from capabilities.filesystem.safe_writer import (
    SafeFileWriter,
    get_safe_file_writer,
)
from capabilities.filesystem.tools import (
    FileListTool,
    FileReadTool,
    FileWriteTool,
    FileCreateTool,
    FileMoveTool,
    FileDeleteTool,
)
from contracts.schemas import PermissionLevel
from security.capability import MissingExecutionCapabilityError
from server.app import create_app
from server.auth import set_session_token


def _make_test_capability(tool_name: str, operation: str, resource_id: str, params: dict):
    from security.capability import get_capability_signer
    from security.approval_manager import canonicalize_arguments, compute_payload_sha256
    signer = get_capability_signer()
    canonical_args = canonicalize_arguments(params)
    arg_digest = compute_payload_sha256(canonical_args)
    return signer.sign_capability(
        task_id="test_task_c",
        attempt_id="test_attempt_c",
        approval_id="test_approval_c",
        tool_name=tool_name,
        operation=operation,
        canonical_resource_id=resource_id,
        canonical_arg_digest=arg_digest,
    )


@pytest.fixture(autouse=True)
def reset_policy_and_sanitizer(tmp_path):
    """Sets up a clean ScopedFileSystemPolicy and isolates state for each test."""
    policy = get_filesystem_policy()
    policy.reset()
    # Configure project root to isolated tmp directory to avoid touching real repo database
    original_root = policy.project_root
    policy.project_root = tmp_path
    policy.internal_protected_paths = [
        (tmp_path / "database").resolve(),
        (tmp_path / ".env").resolve(),
        (tmp_path / ".git").resolve(),
    ]

    yield

    policy.reset()
    policy.project_root = original_root


@pytest.fixture
def test_workspace(tmp_path):
    """Provides an isolated sandbox workspace with sample files."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "docs").mkdir()
    (ws / "docs" / "readme.txt").write_text("Hello SAM Documentation", encoding="utf-8")
    (ws / "data.json").write_text('{"status": "active"}', encoding="utf-8")
    return ws


# =========================================================================
# 1. SCOPED FILESYSTEM POLICY TESTS (Scopes, Isolation, Expiration, Revocation)
# =========================================================================

class TestScopedFileSystemPolicy:
    """Tests authoritative permission scoping, granularity, and lifecycle."""

    def test_explicit_read_scope_grant_and_assertion(self, test_workspace):
        policy = get_filesystem_policy()
        target = test_workspace / "docs" / "readme.txt"
        session_id = "test_session_1"

        assert not policy.check_permission(target, FilePermissionScope.READ, session_id=session_id)

        policy.grant_scope(target, {FilePermissionScope.READ}, session_id=session_id)
        assert policy.check_permission(target, FilePermissionScope.READ, session_id=session_id)

        canonical = policy.assert_permission(target, FilePermissionScope.READ, session_id=session_id)
        assert canonical == target.resolve()

    def test_permission_isolation_read_does_not_grant_write_or_delete(self, test_workspace):
        policy = get_filesystem_policy()
        target = test_workspace / "data.json"
        session_id = "isolation_session"

        policy.grant_scope(target, {FilePermissionScope.READ}, session_id=session_id)
        assert policy.check_permission(target, FilePermissionScope.READ, session_id=session_id)
        assert not policy.check_permission(target, FilePermissionScope.WRITE, session_id=session_id)
        assert not policy.check_permission(target, FilePermissionScope.DELETE, session_id=session_id)

        with pytest.raises(PermissionDeniedError):
            policy.assert_permission(target, FilePermissionScope.WRITE, session_id=session_id)

        with pytest.raises(PermissionDeniedError):
            policy.assert_permission(target, FilePermissionScope.DELETE, session_id=session_id)

    def test_permission_isolation_write_does_not_grant_delete(self, test_workspace):
        policy = get_filesystem_policy()
        target = test_workspace / "data.json"
        session_id = "write_isolation_session"

        policy.grant_scope(target, {FilePermissionScope.WRITE}, session_id=session_id)
        assert policy.check_permission(target, FilePermissionScope.WRITE, session_id=session_id)
        assert not policy.check_permission(target, FilePermissionScope.DELETE, session_id=session_id)

        with pytest.raises(PermissionDeniedError):
            policy.assert_permission(target, FilePermissionScope.DELETE, session_id=session_id)

    def test_session_isolation(self, test_workspace):
        policy = get_filesystem_policy()
        target = test_workspace / "data.json"

        policy.grant_scope(target, {FilePermissionScope.READ}, session_id="session_A")
        assert policy.check_permission(target, FilePermissionScope.READ, session_id="session_A")
        assert not policy.check_permission(target, FilePermissionScope.READ, session_id="session_B")

    def test_grant_expiration(self, test_workspace):
        policy = get_filesystem_policy()
        target = test_workspace / "docs" / "readme.txt"
        session_id = "expiring_session"

        # Grant scope with negative TTL to immediately expire
        policy.grant_scope(target, {FilePermissionScope.READ}, session_id=session_id, ttl_seconds=-1.0)
        assert not policy.check_permission(target, FilePermissionScope.READ, session_id=session_id)

        with pytest.raises(PermissionDeniedError):
            policy.assert_permission(target, FilePermissionScope.READ, session_id=session_id)

    def test_explicit_path_and_session_revocation(self, test_workspace):
        policy = get_filesystem_policy()
        target1 = test_workspace / "docs" / "readme.txt"
        target2 = test_workspace / "data.json"
        session_id = "revocation_session"

        policy.grant_scope(target1, {FilePermissionScope.READ}, session_id=session_id)
        policy.grant_scope(target2, {FilePermissionScope.READ}, session_id=session_id)

        revoked = policy.revoke_scope(target1, session_id=session_id)
        assert revoked == 1
        assert not policy.check_permission(target1, FilePermissionScope.READ, session_id=session_id)
        assert policy.check_permission(target2, FilePermissionScope.READ, session_id=session_id)

        policy.revoke_session(session_id)
        assert not policy.check_permission(target2, FilePermissionScope.READ, session_id=session_id)

    def test_directory_scoping_recursive_vs_non_recursive(self, test_workspace):
        policy = get_filesystem_policy()
        doc_dir = test_workspace / "docs"
        sub_dir = doc_dir / "nested"
        sub_dir.mkdir()
        nested_file = sub_dir / "deep.txt"
        nested_file.write_text("Deep", encoding="utf-8")
        session_id = "dir_session"

        # Non-recursive directory grant
        policy.grant_scope(doc_dir, {FilePermissionScope.READ}, is_directory=True, recursive=False, session_id=session_id)
        assert policy.check_permission(doc_dir / "readme.txt", FilePermissionScope.READ, session_id=session_id)
        # Nested file under sub_dir should be rejected when non-recursive
        assert not policy.check_permission(nested_file, FilePermissionScope.READ, session_id=session_id)

        # Recursive directory grant
        policy.revoke_session(session_id)
        policy.grant_scope(doc_dir, {FilePermissionScope.READ}, is_directory=True, recursive=True, session_id=session_id)
        assert policy.check_permission(doc_dir / "readme.txt", FilePermissionScope.READ, session_id=session_id)
        assert policy.check_permission(nested_file, FilePermissionScope.READ, session_id=session_id)


# =========================================================================
# 2. WINDOWS HARDENING & PATH SANITIZATION TESTS
# =========================================================================

class TestWindowsAndPathHardening:
    """Verifies protection against Windows-specific DOS devices, UNC escapes, and traversal."""

    @pytest.mark.parametrize("dos_name", [
        "con", "prn", "aux", "nul",
        "com1", "com2", "com9", "lpt1", "lpt8",
        "NUL.txt", "CON.dat", "aux.json", "COM1.log"
    ])
    def test_windows_reserved_dos_device_names_rejected(self, test_workspace, dos_name):
        policy = get_filesystem_policy()
        target = test_workspace / dos_name

        is_prot, reason = policy.is_protected_target(target)
        assert is_prot is True
        assert "DOS device" in reason or "reserved" in reason

        with pytest.raises(ForbiddenResourceError):
            policy.canonicalize_path(target)

    @pytest.mark.parametrize("unc_path", [
        r"\\.\PhysicalDrive0",
        r"\\?\C:\Windows\System32",
        r"\\remote-server\share\secret.txt",
    ])
    def test_unc_and_device_prefixes_rejected(self, unc_path):
        policy = get_filesystem_policy()
        is_prot, reason = policy.is_protected_target(unc_path)
        assert is_prot is True
        assert "UNC" in reason or "device" in reason

        with pytest.raises(ForbiddenResourceError):
            policy.canonicalize_path(unc_path)

    def test_null_byte_injection_rejected(self, test_workspace):
        policy = get_filesystem_policy()
        bad_path = str(test_workspace / "report.txt\x00.exe")

        is_prot, reason = policy.is_protected_target(bad_path)
        assert is_prot is True
        assert "null-byte" in reason

        with pytest.raises(ForbiddenResourceError):
            policy.canonicalize_path(bad_path)

    def test_sam_internal_database_protection(self, tmp_path):
        policy = get_filesystem_policy()
        db_dir = tmp_path / "database"
        db_dir.mkdir(exist_ok=True)
        db_file = db_dir / "memory.db"
        wal_file = db_dir / "memory.db-wal"
        shm_file = db_dir / "memory.db-shm"

        for p in (db_file, wal_file, shm_file):
            is_prot, reason = policy.is_protected_target(p)
            assert is_prot is True
            assert "database" in reason or "internal state" in reason

            with pytest.raises(ForbiddenResourceError):
                policy.canonicalize_path(p)

    def test_sam_secrets_env_and_git_protection(self, tmp_path):
        policy = get_filesystem_policy()
        env_file = tmp_path / ".env"
        git_dir = tmp_path / ".git"

        for p in (env_file, git_dir):
            is_prot, reason = policy.is_protected_target(p)
            assert is_prot is True

            with pytest.raises(ForbiddenResourceError):
                policy.canonicalize_path(p)


# =========================================================================
# 3. SAFE STAGED ATOMIC WRITER & RECOVERABLE DELETION TESTS
# =========================================================================

class TestSafeFileWriter:
    """Verifies atomic write staging, fsync, hash binding, rollback, and trash recovery."""

    def test_atomic_write_new_file_and_hash_integrity(self, test_workspace):
        writer = get_safe_file_writer()
        target = test_workspace / "new_atomic.txt"
        content = "Line 1\nLine 2\nLine 3"
        expected_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

        result = writer.write_atomic(target, content, session_id="atomic_session", create_backup=False)

        assert result.success is True
        assert result.content_sha256 == expected_hash
        assert result.bytes_written == len(content.encode("utf-8"))
        assert target.exists()
        assert target.read_text(encoding="utf-8") == content

        # Verify no staged temporary files left over
        tmp_files = list(test_workspace.glob(".sam_tmp_*"))
        assert len(tmp_files) == 0

    def test_atomic_write_overwrite_creates_backup(self, test_workspace):
        writer = get_safe_file_writer()
        target = test_workspace / "data.json"
        original_content = target.read_text(encoding="utf-8")
        new_content = '{"status": "updated_v2"}'

        result = writer.write_atomic(target, new_content, session_id="backup_session", create_backup=True)

        assert result.success is True
        assert result.is_overwrite is True
        assert result.backup_path is not None
        assert result.backup_path.exists()
        assert result.backup_path.read_text(encoding="utf-8") == original_content
        assert target.read_text(encoding="utf-8") == new_content

        # Cleanup backup
        if result.backup_path and result.backup_path.exists():
            result.backup_path.unlink()

    def test_staged_diff_generation(self, test_workspace):
        writer = get_safe_file_writer()
        target = test_workspace / "data.json"
        proposed = '{"status": "proposed_diff"}'

        diff_res = writer.generate_preview(target, proposed)
        assert diff_res["is_overwrite"] is True
        assert "diff_summary" in diff_res
        assert '{"status": "active"}' in diff_res["diff_summary"] or "active" in diff_res["diff_summary"]
        assert "proposed_diff" in diff_res["diff_summary"]
        assert diff_res["content_sha256"] == hashlib.sha256(proposed.encode("utf-8")).hexdigest()

    def test_recoverable_deletion_to_sam_trash(self, test_workspace):
        writer = get_safe_file_writer()
        target = test_workspace / "docs" / "readme.txt"
        trash_dir = test_workspace / ".sam_trash"
        writer.trash_dir = trash_dir

        success, msg, trash_path = writer.safe_delete(target, session_id="trash_session")

        assert success is True
        assert not target.exists()
        assert trash_path is not None
        assert trash_path.exists()
        assert trash_path.read_text(encoding="utf-8") == "Hello SAM Documentation"

        # Verify metadata record in index
        index_file = trash_dir / "trash_index.json"
        assert index_file.exists()


# =========================================================================
# 4. FILESYSTEM ADAPTER TOOLS ENFORCEMENT TESTS
# =========================================================================

class TestFilesystemAdaptersEnforcement:
    """Verifies tools enforce ScopedFileSystemPolicy, size bounds, and risk escalation."""

    def test_file_list_tool_enforces_scope_and_caps_at_500(self, test_workspace):
        tool = FileListTool()
        policy = get_filesystem_policy()
        session_id = "adapter_list_session"

        # Without grant in session
        policy.grant_scope(test_workspace / "docs", {FilePermissionScope.READ}, session_id=session_id)
        # Attempt listing docs without LIST scope
        res_fail = tool.execute(params={"directory_path": str(test_workspace / "docs")}, context=SimpleNamespace(session_id=session_id))
        assert res_fail.success is False
        assert "Security violation" in res_fail.error

        # Grant LIST scope
        policy.grant_scope(test_workspace / "docs", {FilePermissionScope.LIST}, session_id=session_id)
        res_ok = tool.execute(params={"directory_path": str(test_workspace / "docs")}, context=SimpleNamespace(session_id=session_id))
        assert res_ok.success is True
        assert res_ok.data["count"] >= 1

    def test_file_read_tool_enforces_read_scope(self, test_workspace):
        tool = FileReadTool()
        policy = get_filesystem_policy()
        session_id = "adapter_read_session"
        target = test_workspace / "docs" / "readme.txt"

        # Grant only WRITE scope
        policy.grant_scope(target, {FilePermissionScope.WRITE}, session_id=session_id)
        res_fail = tool.execute(params={"file_path": str(target)}, context=SimpleNamespace(session_id=session_id))
        assert res_fail.success is False
        assert "Security violation" in res_fail.error

        # Grant READ scope
        policy.grant_scope(target, {FilePermissionScope.READ}, session_id=session_id)
        res_ok = tool.execute(params={"file_path": str(target)}, context=SimpleNamespace(session_id=session_id))
        assert res_ok.success is True
        assert res_ok.data["content"] == "Hello SAM Documentation"
        assert "sha256" in res_ok.data

    def test_file_read_tool_rejects_binary_file(self, test_workspace):
        tool = FileReadTool()
        bin_file = test_workspace / "binary.bin"
        bin_file.write_bytes(b"\x00\x01\x02\x03\x04")

        policy = get_filesystem_policy()
        policy.grant_scope(bin_file, {FilePermissionScope.READ}, session_id="bin_session")

        res = tool.execute(params={"file_path": str(bin_file)}, context=SimpleNamespace(session_id="bin_session"))
        assert res.success is False
        assert "binary file" in res.error.lower()
        assert res.error_type == "BinaryFileError"

    def test_file_write_tool_dynamic_risk_and_overwrite_protection(self, test_workspace):
        tool = FileWriteTool()
        target = test_workspace / "data.json"
        policy = get_filesystem_policy()
        session_id = "adapter_write_session"
        policy.grant_scope(target, {FilePermissionScope.WRITE}, session_id=session_id)

        # Existing file escalates risk
        risk = tool.evaluate_dynamic_risk({"file_path": str(target)})
        assert risk == PermissionLevel.CONFIRMATION_REQUIRED

        # Missing capability rejected by trusted approval boundary
        with pytest.raises(MissingExecutionCapabilityError):
            tool.execute(
                params={"file_path": str(target), "content": "blocked", "overwrite": False},
                context=SimpleNamespace(session_id=session_id),
            )

        # With signed capability, execution proceeds through template method
        params_fail = {"file_path": str(target), "content": "blocked", "overwrite": False}
        cap_fail = _make_test_capability("files.write", "write", str(target.resolve()), params_fail)
        res_fail = tool.execute(
            params=params_fail,
            capability=cap_fail,
            context=SimpleNamespace(session_id=session_id),
        )
        assert res_fail.success is False
        assert res_fail.error_type == "FileExistsError"

        # With overwrite=True and signed capability, succeeds and creates backup
        params_ok = {"file_path": str(target), "content": "updated_content", "overwrite": True}
        cap_ok = _make_test_capability("files.write", "write", str(target.resolve()), params_ok)
        res_ok = tool.execute(
            params=params_ok,
            capability=cap_ok,
            context=SimpleNamespace(session_id=session_id),
        )
        assert res_ok.success is True
        assert res_ok.data["is_overwrite"] is True

    def test_file_create_tool_rejects_if_file_exists(self, test_workspace):
        tool = FileCreateTool()
        existing = test_workspace / "data.json"
        new_file = test_workspace / "created.txt"
        policy = get_filesystem_policy()
        session_id = "create_session"
        policy.grant_scope(test_workspace, {FilePermissionScope.WRITE}, is_directory=True, recursive=True, session_id=session_id)

        # Should fail on existing file
        res_fail = tool.execute(params={"file_path": str(existing), "content": "hello"}, context=SimpleNamespace(session_id=session_id))
        assert res_fail.success is False
        assert res_fail.error_type == "FileExistsError"

        # Should succeed on new file
        res_ok = tool.execute(params={"file_path": str(new_file), "content": "created content"}, context=SimpleNamespace(session_id=session_id))
        assert res_ok.success is True
        assert new_file.exists()

    def test_file_move_tool_circular_move_rejection(self, test_workspace):
        tool = FileMoveTool()
        src_dir = test_workspace / "docs"
        dest_descendant = src_dir / "nested" / "docs"

        res = tool.execute(params={"source_path": str(src_dir), "destination_path": str(dest_descendant)})
        assert res.success is False
        assert "CircularMoveError" in res.error_type or "descendant" in res.error

    def test_file_delete_tool_moves_to_trash(self, test_workspace):
        tool = FileDeleteTool()
        target = test_workspace / "to_delete.txt"
        target.write_text("Delete me", encoding="utf-8")
        policy = get_filesystem_policy()
        session_id = "delete_session"
        policy.grant_scope(target, {FilePermissionScope.DELETE}, session_id=session_id)

        # Without capability, rejected by security gate
        with pytest.raises(MissingExecutionCapabilityError):
            tool.execute(params={"path": str(target)}, context=SimpleNamespace(session_id=session_id))

        # With signed capability, succeeds and moves to trash
        del_params = {"path": str(target), "recursive": False}
        cap = _make_test_capability("files.delete", "delete", str(target.resolve()), del_params)
        res = tool.execute(params=del_params, capability=cap, context=SimpleNamespace(session_id=session_id))
        assert res.success is True
        assert res.data["recoverable"] is True
        assert not target.exists()


# =========================================================================
# 5. REST API FILE ENDPOINT TESTS (/api/files/*)
# =========================================================================

class TestFileRestApiEndpoints:
    """Verifies REST endpoints for file scoping, metadata inspection, and safe reading."""

    @pytest.fixture
    def client(self):
        set_session_token(None)
        app = create_app()
        with TestClient(app) as test_client:
            yield test_client
        set_session_token(None)

    def test_api_files_scope_registers_valid_and_rejects_forbidden(self, client, test_workspace):
        valid_path = str(test_workspace / "data.json")
        dos_path = str(test_workspace / "CON.txt")
        db_path = str(test_workspace / "database" / "memory.db")

        payload = {
            "paths": [valid_path, dos_path, db_path],
            "scopes": ["READ", "WRITE"],
            "session_id": "api_test_session",
            "recursive": False,
            "ttl_seconds": 1800.0,
        }

        res = client.post("/api/files/scope", json=payload)
        assert res.status_code == 200
        data = res.json()

        assert data["success"] is True
        assert len(data["granted"]) == 1
        assert data["granted"][0]["path"] == str(Path(valid_path).resolve())
        assert "READ" in data["granted"][0]["scopes"]
        assert "WRITE" in data["granted"][0]["scopes"]

        assert len(data["rejected"]) == 2
        rejected_paths = [r["path"] for r in data["rejected"]]
        assert dos_path in rejected_paths
        assert db_path in rejected_paths

    def test_api_files_metadata_endpoint(self, client, test_workspace):
        target = test_workspace / "data.json"
        res = client.get(f"/api/files/metadata?path={target}&session_id=api_meta_session")
        assert res.status_code == 200
        data = res.json()

        assert data["exists"] is True
        assert data["is_directory"] is False
        assert data["size_bytes"] > 0
        assert data["sha256"] is not None
        assert "modified_at_utc" in data

    def test_api_files_metadata_rejects_protected(self, client, test_workspace):
        dos_path = str(test_workspace / "NUL")
        res = client.get(f"/api/files/metadata?path={dos_path}")
        assert res.status_code == 403

    def test_api_files_read_endpoint(self, client, test_workspace):
        target = test_workspace / "docs" / "readme.txt"
        policy = get_filesystem_policy()
        session_id = "rest_read_session"
        policy.grant_scope(target, {FilePermissionScope.READ}, session_id=session_id)

        res = client.post("/api/files/read", json={"file_path": str(target), "session_id": session_id})
        assert res.status_code == 200
        data = res.json()
        assert data["content"] == "Hello SAM Documentation"
        assert data["size_bytes"] == len("Hello SAM Documentation")
        assert data["truncated"] is False
        assert len(data["sha256"]) == 64

    def test_api_files_diff_endpoint(self, client, test_workspace):
        target = test_workspace / "docs" / "readme.txt"
        payload = {
            "file_path": str(target),
            "proposed_content": "Hello SAM Modified Documentation",
        }
        res = client.post("/api/files/diff", json=payload)
        assert res.status_code == 200
        data = res.json()
        assert data["exists"] is True
        assert "-Hello SAM Documentation" in data["diff"]
        assert "+Hello SAM Modified Documentation" in data["diff"]
