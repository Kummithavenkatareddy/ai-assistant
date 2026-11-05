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

from core.agent_harness import AgentHarness, HarnessStepDecision
from core.task_state_store import TaskStateStore
from core.session.context import SessionContext
from core.coordinator.coordinator import Coordinator
from core.coordinator.router import FastRouter
from core.scheduler.scheduler import DeterministicScheduler
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskStatus
from contracts.task_state import TaskStateEnum
from security.approval_manager import ApprovalManager, get_approval_manager, reset_approval_manager
from security.audit_ledger import SecurityAuditLedger
from security.capability import CapabilitySigner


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


class TestCoordinatorConfirmationResolution:
    """Verifies Coordinator handles confirmation turns and executes/cancels accordingly."""

    def test_affirmative_confirmation_proceeds(self, temp_db):
        db_file, store = temp_db
        scheduler = DeterministicScheduler(max_workers=2)
        coordinator = Coordinator(
            scheduler=scheduler,
            model_manager=MagicMock(),
            planner=MagicMock(),
        )

        sid = coordinator.session_manager.active_session_id
        session = coordinator.session_manager.get_session(sid)

        # Submit task graph awaiting confirmation
        graph = TaskGraph(graph_id="graph_confirm_1")
        task = Task(
            task_id="task_confirm_1",
            permission_level="CONFIRMATION_REQUIRED",
            tool_name="system.test",
        )
        graph.add_task(task)
        scheduler.submit_graph(graph)
        coordinator.session_manager.register_graph(sid, "graph_confirm_1")

        # Register a pending confirmation
        conf_id = coordinator.session_manager.add_pending_confirmation(
            session_id=sid,
            task_id="task_confirm_1",
            graph_id="graph_confirm_1",
            action_name="files.delete",
            details={"path": "C:\\target.txt"},
        )
        assert len(session.pending_confirmations) == 1

        # User confirms with affirmative word
        res = coordinator.handle_turn("yes", session_id=sid, wait_for_completion=False)
        assert res.status == "SUCCESS"
        assert "Confirmed" in res.response_text
        assert len(session.pending_confirmations) == 0

        scheduler.shutdown(wait=False)

    def test_negative_confirmation_cancels(self, temp_db):
        db_file, store = temp_db
        scheduler = DeterministicScheduler(max_workers=2)
        coordinator = Coordinator(
            scheduler=scheduler,
            model_manager=MagicMock(),
            planner=MagicMock(),
        )

        sid = coordinator.session_manager.active_session_id
        session = coordinator.session_manager.get_session(sid)

        # Submit task graph awaiting confirmation
        graph = TaskGraph(graph_id="graph_confirm_2")
        task = Task(
            task_id="task_confirm_2",
            permission_level="CONFIRMATION_REQUIRED",
            tool_name="system.test",
        )
        graph.add_task(task)
        scheduler.submit_graph(graph)
        coordinator.session_manager.register_graph(sid, "graph_confirm_2")

        conf_id = coordinator.session_manager.add_pending_confirmation(
            session_id=sid,
            task_id="task_confirm_2",
            graph_id="graph_confirm_2",
            action_name="terminal.execute",
            details={"command": "format c:"},
        )
        assert len(session.pending_confirmations) == 1

        # User denies
        res = coordinator.handle_turn("no", session_id=sid, wait_for_completion=False)
        assert res.status == "CANCELLED"
        assert "cancelled" in res.response_text.lower()
        assert len(session.pending_confirmations) == 0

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
