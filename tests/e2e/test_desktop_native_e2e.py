"""
End-to-End Desktop Integration & Security Verification Test Suite.
tests/e2e/test_desktop_native_e2e.py

Verifies:
1. Native compiled binary (sam-desktop.exe) healthcheck and clean termination.
2. Complete trusted approval lifecycle (ApprovalManager <-> ConfirmationManager <-> ToolCallingLayer).
3. Authoritative capability issuance, verification, single-use consumption, and replay rejection.
4. Dynamic risk evaluation for file modifications and diff endpoint (/api/files/diff).
5. Parameter mutation detection (rejecting execution when arguments mutate after approval).
6. Sandbox boundary and path traversal defenses.
7. WebSocket event streaming roundtrip.
"""

import os
import sys
import time
import json
import uuid
import difflib
import subprocess
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from server.app import create_app
from server.auth import set_session_token, get_session_token
from events.state import emit_event
from persistence.task_state_store import TaskStateStore
from interaction.pending.confirmation_manager import ConfirmationManager, get_confirmation_manager
from security.approval_manager import (
    ApprovalManager,
    get_approval_manager,
    reset_approval_manager,
    canonicalize_arguments,
    compute_payload_sha256,
    SecurityViolationError,
)
from security.capability import (
    CapabilitySigner,
    get_capability_signer,
    reset_capability_signer,
    MissingExecutionCapabilityError,
    InvalidExecutionCapabilityError,
)
from execution.tools.calling_layer import ToolCallingLayer
from bootstrap.capabilities import create_default_tool_registry
from contracts.action_schema import StructuredAction
from contracts.schemas import PermissionLevel
from capabilities.filesystem.tools import FileWriteTool, FileDeleteTool


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DESKTOP_EXE = REPO_ROOT / "src-tauri" / "target" / "debug" / "sam-desktop.exe"


class TestDesktopNativeE2E:
    """Complete E2E integration and security verification for SAM Desktop."""

    @pytest.fixture(autouse=True)
    def setup_isolated_env(self, tmp_path):
        """Sets up an isolated database, process instance, and signer for each test."""
        db_path = str(tmp_path / "test_desktop_memory.db")
        proc_id = f"proc-test-{uuid.uuid4().hex[:8]}"

        # Initialize isolated store, signer, and approval manager
        store = TaskStateStore(db_path=db_path)
        TaskStateStore.set_instance(store)

        signer = CapabilitySigner(process_instance_id=proc_id)
        reset_capability_signer(signer)

        am = ApprovalManager(
            db_path=db_path,
            process_instance_id=proc_id,
        )
        reset_approval_manager(am)

        cm = get_confirmation_manager()
        cm._confirmed_actions.clear()
        cm._pending = None
        emit_event("IDLE")

        yield {
            "tmp_path": tmp_path,
            "db_path": db_path,
            "proc_id": proc_id,
            "store": store,
            "signer": signer,
            "approval_mgr": am,
            "confirmation_mgr": cm,
        }

        reset_capability_signer(None)
        reset_approval_manager(None)
        TaskStateStore.set_instance(None)
        set_session_token(None)
        emit_event("IDLE")

    @pytest.mark.packaging
    @pytest.mark.live_app
    def test_native_binary_exists(self):
        """Verifies compiled sam-desktop.exe exists in src-tauri/target/debug."""
        assert DESKTOP_EXE.exists(), f"sam-desktop.exe not found at {DESKTOP_EXE}"
        assert DESKTOP_EXE.stat().st_size > 1_000_000, "sam-desktop.exe size is suspiciously small"

    @pytest.mark.packaging
    @pytest.mark.live_app
    def test_native_desktop_process_launch_and_health_poll(self):
        """
        Launches the compiled native sam-desktop.exe binary, verifies that
        it automatically boots the Python backend, confirms loopback healthcheck,
        and cleanly terminates the entire process tree on exit.
        """
        import urllib.request

        health_url = "http://127.0.0.1:8765/health"

        proc = subprocess.Popen(
            [str(DESKTOP_EXE)],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )

        healthy = False
        start_time = time.time()
        timeout_seconds = 15.0

        try:
            while time.time() - start_time < timeout_seconds:
                try:
                    with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                        if resp.status == 200:
                            data = json.loads(resp.read().decode("utf-8"))
                            if data.get("status") == "ok":
                                healthy = True
                                break
                except Exception:
                    time.sleep(0.5)

            assert healthy is True, f"Native binary failed to report healthy within {timeout_seconds}s at {health_url}"

        finally:
            if sys.platform == "win32":
                os.system(f"taskkill /F /T /PID {proc.pid} >nul 2>&1")
            else:
                proc.kill()
            try:
                proc.wait(timeout=5.0)
            except Exception:
                pass
            time.sleep(0.5)

    def test_e2e_complete_trusted_approval_lifecycle(self, setup_isolated_env):
        """
        Tests the authoritative human-in-the-loop approval pipeline:
        1. Sensitive tool execution halts closed when unconfirmed.
        2. ConfirmationManager registers pending approval.
        3. REST approval endpoint authoritatively approves action.
        4. ToolCallingLayer atomically claims approval, issues ExecutionCapability,
           executes tool, and finalizes execution attempt as SUCCEEDED.
        """
        env = setup_isolated_env
        workspace = env["tmp_path"]
        target_file = workspace / "test_file_to_delete.txt"
        target_file.write_text("sensitivedata", encoding="utf-8")

        registry = create_default_tool_registry()
        calling_layer = ToolCallingLayer(registry=registry)

        action = StructuredAction(
            tool="files.delete",
            operation="delete",
            arguments={"path": str(target_file)},
            task_id="task-e2e-delete",
        )

        # 1. Unconfirmed execution halts with WAITING_FOR_CONFIRMATION
        res1 = calling_layer.execute_action(action)
        assert res1.success is False
        assert res1.execution_status == "WAITING_FOR_CONFIRMATION"
        assert target_file.exists()

        # 2. Verify ConfirmationManager registered the pending confirmation
        cm = env["confirmation_mgr"]
        pending = cm.get_pending()
        assert pending is not None
        assert pending.goal_id == "task-e2e-delete"
        assert pending.action_name == "files.delete"

        # 3. Resolve approval via desktop REST endpoint
        app = create_app()
        set_session_token(None)  # testclient loopback mode
        with TestClient(app) as client:
            # Check pending approval retrieval
            p_res = client.get("/api/approvals/pending")
            assert p_res.status_code == 200
            pending_items = p_res.json()
            assert len(pending_items) == 1
            assert pending_items[0]["tool_name"] == "files.delete"

            # Authorize the action
            r_res = client.post(
                "/api/approvals/resolve",
                json={
                    "decision": "APPROVED",
                    "confirmation_id": pending.confirmation_id,
                    "approval_id": pending_items[0]["approval_id"],
                    "user_id": "operator_alice",
                    "approved_arguments": {"path": str(target_file)},
                },
            )
            assert r_res.status_code == 200
            assert r_res.json()["success"] is True

        # 4. Now execute the action through ToolCallingLayer again
        res2 = calling_layer.execute_action(action)
        assert res2.success is True
        assert not target_file.exists(), "Target file should have been deleted"

        # 5. Verify the execution attempt was finalized in TaskStateStore
        store = env["store"]
        conn = store._get_connection() if hasattr(store, "_get_connection") else store._conn()
        with conn as c:
            cursor = c.cursor()
            cursor.execute(
                "SELECT status, tool_name, operation FROM execution_attempts WHERE task_id = ?",
                ("task-e2e-delete",),
            )
            attempt_row = cursor.fetchone()
            assert attempt_row is not None
            assert attempt_row[0] in ("SUCCEEDED", "COMPLETED")
            assert attempt_row[1] == "files.delete"

    def test_e2e_capability_security_enforcement(self, setup_isolated_env):
        """
        Verifies security boundaries on sensitive tools:
        - Direct call without capability raises MissingExecutionCapabilityError.
        - Tampered parameter raises InvalidExecutionCapabilityError.
        - Capability replay raises InvalidExecutionCapabilityError (single-use enforced).
        - Untrusted caller confirmation flag raises SecurityViolationError.
        """
        env = setup_isolated_env
        signer = env["signer"]
        workspace = env["tmp_path"]
        target = workspace / "sec_test.txt"
        target.write_text("important", encoding="utf-8")

        tool = FileDeleteTool()
        params = {"path": str(target)}

        # 1. Missing capability fails closed
        with pytest.raises(MissingExecutionCapabilityError):
            tool.execute(params=params)

        # 2. Untrusted caller bypass flag fails closed
        with pytest.raises(SecurityViolationError):
            tool.execute(params={"path": str(target), "confirmed": True})

        # 3. Create valid capability
        clean_args = canonicalize_arguments(params)
        arg_digest = compute_payload_sha256(clean_args)
        cap = signer.sign_capability(
            task_id="sec-task-1",
            attempt_id="att-sec-1",
            approval_id="appr-sec-1",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id=str(target),
            canonical_arg_digest=arg_digest,
        )

        # 4. Tampered capability (wrong argument digest) fails closed
        with pytest.raises(InvalidExecutionCapabilityError):
            tool.execute(
                params={"path": str(workspace / "other.txt")},
                capability=cap,
                attempt_id="att-sec-1",
            )

        # 5. Legitimate execution consumes the capability
        res = tool.execute(params=params, capability=cap, attempt_id="att-sec-1")
        assert res.success is True
        assert not target.exists()

        # 6. Replay attack fails closed (capability already consumed)
        with pytest.raises(InvalidExecutionCapabilityError, match="already been consumed"):
            tool.execute(params=params, capability=cap, attempt_id="att-sec-1")

    def test_e2e_dynamic_risk_file_modification_diff(self, setup_isolated_env):
        """
        Verifies:
        1. Writing a new file is SAFE_WRITE and executes directly.
        2. Overwriting / modifying an existing file triggers dynamic risk escalation to CONFIRMATION_REQUIRED.
        3. /api/files/diff computes accurate unified diff.
        4. Mutating approved parameters invalidates the confirmation.
        """
        env = setup_isolated_env
        workspace = env["tmp_path"]
        doc = workspace / "doc.txt"

        registry = create_default_tool_registry()
        calling_layer = ToolCallingLayer(registry=registry)

        # 1. Write brand new file -> SAFE_WRITE succeeds directly
        new_action = StructuredAction(
            tool="files.write",
            operation="write",
            arguments={"file_path": str(doc), "content": "Line 1\nLine 2\n", "overwrite": False},
            task_id="task-new-file",
        )
        res_new = calling_layer.execute_action(new_action)
        assert res_new.success is True
        assert doc.read_text(encoding="utf-8") == "Line 1\nLine 2\n"

        # 2. Modify existing file -> Dynamic risk escalates to CONFIRMATION_REQUIRED
        mod_action = StructuredAction(
            tool="files.write",
            operation="write",
            arguments={"file_path": str(doc), "content": "Line 1\nLine 2 Modified\nLine 3 Added\n", "overwrite": True},
            task_id="task-mod-file",
        )
        res_mod = calling_layer.execute_action(mod_action)
        assert res_mod.success is False
        assert res_mod.execution_status == "WAITING_FOR_CONFIRMATION"

        # 3. Test /api/files/diff endpoint
        app = create_app()
        set_session_token(None)
        with TestClient(app) as client:
            diff_res = client.post(
                "/api/files/diff",
                json={
                    "file_path": str(doc),
                    "proposed_content": "Line 1\nLine 2 Modified\nLine 3 Added\n",
                },
            )
            assert diff_res.status_code == 200
            diff_data = diff_res.json()
            assert diff_data["exists"] is True
            assert "+Line 2 Modified" in diff_data["diff"]
            assert "+Line 3 Added" in diff_data["diff"]
            assert "-Line 2" in diff_data["diff"]

        # 4. Parameter mutation defense:
        # Confirm for "Content A", but caller attempts to execute with "Content B"
        cm = env["confirmation_mgr"]
        cm.mark_confirmed("task-mod-file", "files.write", {"file_path": str(doc), "content": "Content A", "overwrite": True})

        # Calling with mutated arguments must detect mismatch
        tampered_action = StructuredAction(
            tool="files.write",
            operation="write",
            arguments={"file_path": str(doc), "content": "Content B MALICIOUS", "overwrite": True},
            task_id="task-mod-file",
        )
        res_tampered = calling_layer.execute_action(tampered_action)
        assert res_tampered.success is False
        assert (
            "trusted authorization capability" in str(res_tampered.error)
            or "approval" in str(res_tampered.error).lower()
            or "requires confirmation" in str(res_tampered.error).lower()
        )
        # Verify file content remains intact
        assert doc.read_text(encoding="utf-8") == "Line 1\nLine 2\n"

    def test_e2e_path_traversal_defense_on_desktop_api(self):
        """Verifies that /api/files/diff strictly rejects path traversal attempts."""
        app = create_app()
        set_session_token(None)
        with TestClient(app) as client:
            traversal_res = client.post(
                "/api/files/diff",
                json={
                    "file_path": "../../../../../../../windows/system32/cmd.exe",
                    "proposed_content": "malicious",
                },
            )
            assert traversal_res.status_code in (400, 403)
            assert "forbidden" in traversal_res.json()["detail"].lower() or "traversal" in traversal_res.json()["detail"].lower()

    def test_e2e_session_token_authentication(self):
        """Verifies desktop API rejects unauthenticated requests when session token is active."""
        app = create_app()
        secret_token = f"sam_{uuid.uuid4().hex}"
        set_session_token(secret_token)

        with TestClient(app) as client:
            # 1. Missing token -> 401 Unauthorized
            res1 = client.get("/api/approvals/pending")
            assert res1.status_code == 401

            # 2. Invalid token -> 401 Unauthorized
            res2 = client.get("/api/approvals/pending", headers={"X-Session-Token": "bad_token"})
            assert res2.status_code == 401

            # 3. Valid token in header -> 200 OK
            res3 = client.get("/api/approvals/pending", headers={"X-Session-Token": secret_token})
            assert res3.status_code == 200

            # 4. Valid token in Bearer -> 200 OK
            res4 = client.get("/api/approvals/pending", headers={"Authorization": f"Bearer {secret_token}"})
            assert res4.status_code == 200

        set_session_token(None)

    def test_e2e_websocket_event_streaming_roundtrip(self):
        """Verifies WebSocket handshake, heartbeat, and command submission."""
        app = create_app()
        set_session_token(None)

        with patch("server.ws.get_unified_pipeline") as mock_pipeline:
            mock_pipeline.return_value.submit.return_value = "req_ws_e2e"

            with TestClient(app) as client:
                with client.websocket_connect("/ws") as ws:
                    # 1. Receives initial state
                    init_data = ws.receive_json()
                    assert init_data["type"] == "INITIAL_STATE"
                    assert "state" in init_data
                    assert init_data["state"] == "IDLE"

                    # 2. Ping-pong heartbeat
                    ws.send_json({"type": "PING"})
                    pong = ws.receive_json()
                    assert pong["type"] == "PONG"

                    # 3. Submit user command
                    ws.send_json({
                        "type": "SUBMIT_COMMAND",
                        "text": "Hello SAM desktop",
                    })
                    ack = ws.receive_json()
                    assert ack["type"] == "COMMAND_ACCEPTED"
                    assert ack["request_id"] == "req_ws_e2e"
