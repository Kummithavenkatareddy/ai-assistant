"""
Unit and Integration Tests for Phase 6: Human-in-the-Loop Approval System.
Verifies:
- AgentHarness and Coordinator non-blocking WAITING_FOR_CONFIRMATION / WAITING_FOR_USER execution without thread starvation.
- Affirmative and negative confirmation resolution flows.
- Startup crash recovery sweep cleanly cleans orphaned attempts, approvals, and logs audit events.
"""

import time
import uuid
import sqlite3
import pytest
from unittest.mock import MagicMock

from execution.harness import AgentHarness, HarnessStepDecision
from orchestration.orchestrator import Orchestrator
from persistence.task_state_store import TaskStateStore
from orchestration.scheduling.scheduler import DeterministicScheduler
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from orchestration.task_graph.states import TaskStatus
from contracts.task_state import TaskStateEnum
from security.approval_manager import ApprovalManager, get_approval_manager, reset_approval_manager
from security.audit_ledger import SecurityAuditLedger
from security.capability import CapabilitySigner, reset_capability_signer


@pytest.fixture
def temp_db(tmp_path):
    """Provides an isolated SQLite database path."""
    db_file = str(tmp_path / "test_hitl.db")
    store = TaskStateStore(db_path=db_file)
    return db_file, store


class TestHarnessThreadNonStarvation:
    """Verifies AgentHarness parks tasks without blocking worker threads in busy loops."""

    def test_harness_parks_on_user_wait_without_thread_blocking(self, temp_db):
        import json
        from contracts.task_state import CanonicalTaskState

        db_file, store = temp_db
        harness = AgentHarness(task_store=store)

        task_id = "task_hitl_park_1"
        task = CanonicalTaskState(
            task_id=task_id,
            goal="Delete old log files",
            status=TaskStateEnum.RUNNING.value,
        )
        store.save_canonical_task(task)

        def mock_decision(prompt: str) -> str:
            return json.dumps({
                "thought": "Need user confirmation before deleting",
                "action": "request_user",
                "parameters": {
                    "question": "Do you approve deleting the database?",
                    "reason": "Confirmation required",
                },
            })

        from unittest.mock import patch

        start_time = time.time()
        with patch("providers.llm.gateway.generate_embeddings", return_value=[0.0] * 768):
            result = harness.run_loop(
                task_id=task_id,
                observer=lambda *args: {"state": "ready"},
                decision_engine=mock_decision,
                tool_executor=lambda a, p: {"success": True},
            )
        elapsed = time.time() - start_time

        # Must yield without blocking worker threads in sleep loops
        assert elapsed < 3.0
        assert result.decision == HarnessStepDecision.WAIT_FOR_USER
        assert result.status == TaskStateEnum.WAITING_FOR_USER.value
        assert "Do you approve deleting" in result.pending_question

        # Verify task is parked in store
        task_state = store.get_canonical_task(task_id)
        assert task_state.status == TaskStateEnum.WAITING_FOR_USER.value


class TestCanonicalConfirmationResolution:
    """Verifies Orchestrator + ApprovalManager handles confirmation decisions cleanly without blocking."""

    def test_affirmative_confirmation_proceeds(self, temp_db):
        db_file, store = temp_db
        TaskStateStore.set_instance(store)
        reset_approval_manager(None)
        reset_capability_signer(None)

        scheduler = DeterministicScheduler(max_workers=2)
        orch = Orchestrator(scheduler=scheduler, task_store=store)
        am = get_approval_manager(db_path=db_file)

        try:
            graph = TaskGraph(graph_id="graph_confirm_1", session_id="sess_c1")
            task = Task(
                task_id="task_confirm_1",
                parent_task_id="task_confirm_1",
                permission_level="CONFIRMATION_REQUIRED",
                tool_name="files.delete",
            )
            graph.add_task(task)
            scheduler.submit_graph(graph)

            appr_id = am.create_approval_request(
                task_id="task_confirm_1",
                session_id="sess_c1",
                turn_id="turn_c1",
                agent_identity="ExecutionAgent",
                tool_name="files.delete",
                operation="delete",
                canonical_resource_id="filesystem",
                arguments={"path": "C:\\target.txt"},
                human_preview_text="Delete C:\\target.txt",
            )

            res = orch.resolve_approval(
                decision="APPROVED",
                approval_id=appr_id,
                session_id="sess_c1",
            )
            assert res["success"] is True
            assert res["status"] == "APPROVED"
            assert am.get_approval(appr_id)["status"] == "APPROVED"
        finally:
            scheduler.shutdown(wait=False)

    def test_negative_confirmation_cancels(self, temp_db):
        db_file, store = temp_db
        TaskStateStore.set_instance(store)
        reset_approval_manager(None)
        reset_capability_signer(None)

        scheduler = DeterministicScheduler(max_workers=2)
        orch = Orchestrator(scheduler=scheduler, task_store=store)
        am = get_approval_manager(db_path=db_file)

        try:
            graph = TaskGraph(graph_id="graph_confirm_2", session_id="sess_c2")
            task = Task(
                task_id="task_confirm_2",
                parent_task_id="task_confirm_2",
                permission_level="CONFIRMATION_REQUIRED",
                tool_name="terminal.execute",
            )
            graph.add_task(task)
            scheduler.submit_graph(graph)

            appr_id = am.create_approval_request(
                task_id="task_confirm_2",
                session_id="sess_c2",
                turn_id="turn_c2",
                agent_identity="ExecutionAgent",
                tool_name="terminal.execute",
                operation="execute",
                canonical_resource_id="terminal",
                arguments={"command": "format c:"},
                human_preview_text="Execute terminal command",
            )

            res = orch.resolve_approval(
                decision="REJECTED",
                approval_id=appr_id,
                session_id="sess_c2",
            )
            assert res["success"] is True
            assert res["status"] == "REJECTED"
            assert am.get_approval(appr_id)["status"] == "REJECTED"
        finally:
            scheduler.shutdown(wait=False)


class TestStartupCrashRecoverySweep:
    """Verifies that orphan approvals and attempts from crashed processes are cleaned up."""

    def test_startup_crash_recovery_sweep(self, temp_db):
        db_file, store = temp_db
        audit_ledger = SecurityAuditLedger()

        old_proc = "proc-dead-999"
        curr_proc = "proc-alive-001"

        now = time.time()
        conn = sqlite3.connect(db_file)
        # 1. Insert orphan PENDING approval from dead process
        conn.execute(
            """
            INSERT INTO trusted_approvals (
                approval_id, task_id, session_id, turn_id, agent_identity,
                tool_name, operation, resource_type, canonical_resource_id, canonical_arg_digest,
                canonical_args_json, human_preview_text, risk_level, status, process_instance_id,
                created_at_utc, expires_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("appr-dead-pending", "task-1", "sess-1", "turn-1", "Agent",
             "files.delete", "delete", "filesystem", "filesystem", "digest1",
             "{}", "Delete file", "CONFIRMATION_REQUIRED", "PENDING", old_proc, now, now + 300),
        )

        # 2. Insert orphan CLAIMED approval from dead process
        conn.execute(
            """
            INSERT INTO trusted_approvals (
                approval_id, task_id, session_id, turn_id, agent_identity,
                tool_name, operation, resource_type, canonical_resource_id, canonical_arg_digest,
                canonical_args_json, human_preview_text, risk_level, status, process_instance_id,
                created_at_utc, expires_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("appr-dead-claimed", "task-2", "sess-2", "turn-2", "Agent",
             "files.delete", "delete", "filesystem", "filesystem", "digest2",
             "{}", "Delete file", "CONFIRMATION_REQUIRED", "CLAIMED", old_proc, now, now + 300),
        )

        # 3. Insert orphan INVOKING attempt from dead process
        conn.execute(
            """
            INSERT INTO execution_attempts (
                attempt_id, task_id, lease_id, approval_id, tool_name, operation,
                canonical_resource_id, canonical_arg_digest, status, process_instance_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("att-dead-invoking", "task-3", "lease-3", "appr-dead-claimed",
             "files.delete", "delete", "filesystem", "digest3", "INVOKING", old_proc),
        )
        conn.commit()
        conn.close()

        # New ApprovalManager starts up on curr_proc
        new_mgr = ApprovalManager(
            db_path=db_file,
            audit_ledger=audit_ledger,
            process_instance_id=curr_proc,
        )

        # Perform startup recovery sweep
        stats = new_mgr.startup_crash_recovery_sweep()

        assert stats["revoked_approvals"] >= 1
        assert stats["failed_execution_approvals"] >= 1
        assert stats["outcome_unknown_attempts"] >= 1

        # Verify database statuses
        conn = sqlite3.connect(db_file)
        c = conn.cursor()
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = 'appr-dead-pending'")
        assert c.fetchone()[0] == "REVOKED"

        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = 'appr-dead-claimed'")
        assert c.fetchone()[0] == "FAILED_EXECUTION"

        c.execute("SELECT status FROM execution_attempts WHERE attempt_id = 'att-dead-invoking'")
        assert c.fetchone()[0] == "OUTCOME_UNKNOWN"
        conn.close()
