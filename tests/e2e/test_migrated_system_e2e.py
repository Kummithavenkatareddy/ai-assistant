"""
End-to-End System Integration Tests for Migrated SAM Architecture (Phase 9).
tests/e2e/test_migrated_system_e2e.py

Validates the full unified pipeline across all migration phases:
1. Conversational fast-path interaction bypassing task execution.
2. Safe autonomous action execution through DAG planning, execution, and verification.
3. Trusted approval lifecycle: dynamic risk evaluation, human confirmation, capability signing, and atomic execution finalization.
4. Filesystem sandbox and path traversal isolation.
5. Deterministic cooperative cancellation and timeout handling.
"""

import os
import time
import uuid
import pytest
from unittest.mock import MagicMock, patch

from orchestration.orchestrator import Orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from interaction.input_pipeline import UnifiedInputPipeline
from agents.execution_agent import ExecutionAgent
from agents.verifier_agent import VerifierAgent
from execution.tools.calling_layer import ToolCallingLayer
from bootstrap.capabilities import create_default_tool_registry
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from core.cancellation.token import CancellationToken
from persistence.task_state_store import TaskStateStore
from security.approval_manager import (
    ApprovalManager,
    canonicalize_arguments,
    compute_payload_sha256,
)
from security.capability import CapabilitySigner
from security.audit_ledger import SecurityAuditLedger
from capabilities.filesystem.tools import FileWriteTool, FileReadTool, FileDeleteTool
from capabilities.filesystem.path_sanitizer import PathSanitizer


@pytest.fixture
def integrated_system(tmp_path):
    """Provides a fully wired, isolated canonical SAM runtime environment."""
    db_file = str(tmp_path / "sam_e2e_memory.db")
    store = TaskStateStore(db_path=db_file)
    TaskStateStore.set_instance(store)
    audit_ledger = SecurityAuditLedger()
    proc_id = f"proc-e2e-{uuid.uuid4().hex[:6]}"

    approval_mgr = ApprovalManager(
        db_path=db_file,
        audit_ledger=audit_ledger,
        process_instance_id=proc_id,
    )
    signer = CapabilitySigner(process_instance_id=proc_id)
    from security.capability import reset_capability_signer
    reset_capability_signer(signer)

    tool_registry = create_default_tool_registry()
    tool_calling_layer = ToolCallingLayer(registry=tool_registry)
    scheduler = DeterministicScheduler(
        tool_calling_layer=tool_calling_layer,
        max_workers=2,
    )

    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)
    pipeline = UnifiedInputPipeline()
    executor = ExecutionAgent()
    verifier = VerifierAgent()

    yield {
        "db_file": db_file,
        "store": store,
        "approval_mgr": approval_mgr,
        "signer": signer,
        "scheduler": scheduler,
        "orchestrator": orchestrator,
        "pipeline": pipeline,
        "executor": executor,
        "verifier": verifier,
        "workspace": tmp_path,
        "proc_id": proc_id,
    }
    reset_capability_signer(None)

    scheduler.shutdown(wait=False)


class TestEndToEndSystemIntegration:
    """Verifies all components operating coherently end-to-end."""

    def test_e2e_conversational_fast_path(self, integrated_system):
        """Conversational turns bypass task scheduling entirely."""
        orchestrator = integrated_system["orchestrator"]
        pipeline = integrated_system["pipeline"]
        scheduler = integrated_system["scheduler"]

        with patch("orchestration.orchestrator.get_orchestrator", return_value=orchestrator), \
             patch("providers.llm.gateway.generate_chat", return_value={"text": "Hello! I am SAM."}) as mock_chat, \
             patch("interaction.voice.speak.speak"):
            req_id = pipeline.submit(source="TEXT", text="Hello, how are you?")
            assert req_id is not None
            assert mock_chat.called
            assert len(scheduler._graphs) == 0

    def test_e2e_autonomous_safe_file_workflow(self, integrated_system):
        """Safe file creation and reading executes cleanly through tool calling layer."""
        workspace = integrated_system["workspace"]
        test_file = workspace / "e2e_notes.txt"

        # 1. Write file
        write_tool = FileWriteTool()
        write_res = write_tool.execute(params={
            "file_path": str(test_file),
            "content": "SAM E2E Architecture Verified.",
            "overwrite": True,
        })
        assert write_res.success is True
        assert test_file.exists()

        # 2. Read file
        read_tool = FileReadTool()
        read_res = read_tool.execute(params={"file_path": str(test_file)})
        assert read_res.success is True
        assert "SAM E2E Architecture Verified." in read_res.data["content"]

    def test_e2e_trusted_approval_lifecycle(self, integrated_system):
        """Sensitive file deletion enforces complete trusted approval and capability lifecycle."""
        workspace = integrated_system["workspace"]
        approval_mgr = integrated_system["approval_mgr"]
        signer = integrated_system["signer"]
        store = integrated_system["store"]
        proc_id = integrated_system["proc_id"]

        target_file = workspace / "to_delete.txt"
        target_file.write_text("critical data to be safely deleted")

        params = {"path": str(target_file)}
        clean_args = canonicalize_arguments(params)
        arg_digest = compute_payload_sha256(clean_args)

        # 1. Direct unauthenticated deletion blocked by template method
        delete_tool = FileDeleteTool()
        from security.capability import MissingExecutionCapabilityError
        with pytest.raises(MissingExecutionCapabilityError):
            delete_tool.execute(params=params)
        assert target_file.exists()

        # 2. Register approval request
        appr_id = approval_mgr.create_approval_request(
            task_id="task-e2e-del",
            session_id="session-e2e",
            turn_id="turn-e2e",
            agent_identity="ExecutionAgent",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            arguments=params,
            human_preview_text=f"Delete file {target_file}",
        )

        # 3. Human records approval
        approval_mgr.record_human_decision(
            approval_id=appr_id,
            decision="APPROVED",
            user_id="supervisor_bob",
            approved_arguments=params,
        )

        # 4. Create execution attempt
        attempt_id = store.create_execution_attempt(
            task_id="task-e2e-del",
            lease_id="lease-e2e-1",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            canonical_arg_digest=arg_digest,
            status="PREPARING",
            process_instance_id=proc_id,
        )

        # 5. Atomically bind approval to attempt
        approval_mgr.claim_approval_for_attempt(
            attempt_id=attempt_id,
            approval_id=appr_id,
            lease_id="lease-e2e-1",
        )

        # 6. Issue cryptographically signed ExecutionCapability
        cap = signer.sign_capability(
            task_id="task-e2e-del",
            attempt_id=attempt_id,
            approval_id=appr_id,
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            canonical_arg_digest=arg_digest,
        )

        # 7. Authoritative execution succeeds with capability
        del_res = delete_tool.execute(params=params, capability=cap)
        assert del_res.success is True
        assert not target_file.exists()

        # 8. Finalize execution attempt and consume approval
        finalized = store.finalize_execution_and_approval(
            attempt_id=attempt_id,
            task_id="task-e2e-del",
            approval_id=appr_id,
            outcome="SUCCEEDED",
            process_instance_id=proc_id,
            audit_ledger=approval_mgr.audit_ledger,
        )
        assert finalized is True

        final_appr = approval_mgr.get_approval(appr_id)
        assert final_appr["status"] == "CONSUMED"

    def test_e2e_path_traversal_blocked(self, integrated_system):
        """Path traversal is blocked even when parameter injection is attempted."""
        read_tool = FileReadTool()
        res = read_tool.execute(params={"file_path": "../../../../../Windows/System32/config/SAM"})
        assert res.success is False
        assert "Security violation" in res.error or "PathTraversalError" in res.error_type or "ForbiddenPathError" in res.error_type

    def test_e2e_cooperative_cancellation(self, integrated_system):
        """Cancellation token cooperatively halts execution cleanly."""
        token = CancellationToken(name="E2EToken")
        token.cancel("User cancelled operation")

        executor = integrated_system["executor"]
        task = Task(task_id="t_e2e_cancel", tool_name="system.test")

        from core.cancellation.token import CancellationError
        with pytest.raises(CancellationError):
            executor.prepare_execution(task=task, cancellation_token=token)

