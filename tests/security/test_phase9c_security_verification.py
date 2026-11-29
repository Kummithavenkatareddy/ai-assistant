"""
Phase 9C WP0: Follow-Up Security Verification Tests.

Covers:
1. Atomic execution reservation eliminating check-then-act races for custom sensitive
   subclasses (consume=False + reserve=True -> consume in finally) across both direct
   BaseTool.execute() and ToolCallingLayer.execute_call() paths, synchronized via
   threading.Barrier(2).
2. Approval claim + capability issuance + execution attempt + audit ledger integrity
   under concurrent competing execution attempts.
3. SAM_DIAGNOSTIC_LOG_CONTENT=1 secret redaction across API keys, session tokens,
   passwords, Authorization headers, ExecutionCapabilities, and nested structured fields.
"""

from concurrent.futures import ThreadPoolExecutor
import logging
import sqlite3
import threading
from typing import Any, Dict, Optional

import pytest

from contracts.action_result import ActionResult
from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema
from execution.tools.base import BaseTool
from interaction.pending.confirmation_manager import ConfirmationManager, reset_confirmation_manager
from interaction.sessions.context import TaskContext
from persistence.task_state_store import TaskStateStore
from interaction.input_pipeline import UnifiedInputPipeline
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from contracts.action_schema import ToolCallRequest
from security.approval_manager import (
    ApprovalManager,
    canonicalize_arguments,
    compute_payload_sha256,
    reset_approval_manager,
)
from security.audit_ledger import SecurityAuditLedger
from security.capability import (
    CapabilitySigner,
    InvalidExecutionCapabilityError,
    get_capability_signer,
    reset_capability_signer,
)
from security.log_redaction import redact_secret_text, redact_structured_data


class CustomBarrierSensitiveTool(BaseTool):
    """Custom sensitive subclass accepting capability and holding inside _do_execute until released."""

    def __init__(self, signer: CapabilitySigner, inside_event: threading.Event, release_event: threading.Event):
        super().__init__(
            name="files.custom_sensitive_concurrent",
            description="Custom sensitive tool for atomic reservation race testing",
            input_schema=ToolSchema(
                name="files.custom_sensitive_concurrent",
                description="Sensitive operation",
                parameters={"path": ToolParameter(name="path", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.DANGEROUS,
        )
        self.signer = signer
        self.inside_event = inside_event
        self.release_event = release_event
        self.invocation_count = 0
        self._count_lock = threading.Lock()

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        capability: Optional[Any] = None,
    ) -> ActionResult:
        with self._count_lock:
            self.invocation_count += 1
        # Signal that worker 1 is actively executing inside _do_execute BEFORE finally runs
        self.inside_event.set()
        self.release_event.wait(timeout=5.0)
        return ActionResult.execution_success(action=self.name, data={"path": params["path"], "cap_used": bool(capability)})


@pytest.fixture
def isolated_wp0_env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "phase9c_wp0.db")
    store = TaskStateStore(db_path=db_file)
    monkeypatch.setattr(TaskStateStore, "_instance", store)

    proc_id = "proc-phase9c-wp0"
    signer = CapabilitySigner(process_instance_id=proc_id)
    reset_capability_signer(signer)

    ledger = SecurityAuditLedger()
    am = ApprovalManager(db_path=db_file, process_instance_id=proc_id, audit_ledger=ledger)
    reset_approval_manager(am)

    cm = ConfirmationManager()
    reset_confirmation_manager(cm)

    yield db_file, store, signer, am, cm
    reset_confirmation_manager()
    reset_approval_manager(None)
    reset_capability_signer(None)


def test_wp0_concurrent_same_capability_direct_basetool_executes_at_most_once(isolated_wp0_env):
    """Two synchronized threads invoking BaseTool.execute directly with the same capability."""
    _, _, signer, _, _ = isolated_wp0_env
    inside_event = threading.Event()
    release_event = threading.Event()
    tool = CustomBarrierSensitiveTool(signer, inside_event, release_event)

    params = {"path": "/workspace/secret.txt"}
    arg_digest = compute_payload_sha256(canonicalize_arguments(params))
    cap = signer.sign_capability(
        task_id="task_wp0_direct",
        attempt_id="att_wp0_direct",
        approval_id="appr_wp0_direct",
        tool_name=tool.name,
        operation="custom_sensitive_concurrent",
        canonical_resource_id="/workspace/secret.txt",
        canonical_arg_digest=arg_digest,
    )

    barrier = threading.Barrier(2)
    results = []
    errors = []
    lock = threading.Lock()

    def worker():
        barrier.wait(timeout=5.0)
        try:
            res = tool.execute(
                params=params,
                capability=cap,
                attempt_id="att_wp0_direct",
                operation="custom_sensitive_concurrent",
                canonical_resource_id="/workspace/secret.txt",
            )
            with lock:
                results.append(res)
        except Exception as exc:
            with lock:
                errors.append(exc)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()

    # Wait until the winning worker is inside _do_execute (before its finally block!)
    assert inside_event.wait(timeout=5.0)
    # Give the competing worker a moment to hit verify_capability before releasing
    t_wait_deadline = 0.0
    release_event.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert tool.invocation_count == 1
    assert len(results) == 1
    assert results[0].success is True
    assert len(errors) == 1
    assert isinstance(errors[0], InvalidExecutionCapabilityError)


def test_wp0_concurrent_same_capability_while_inflight_blocked_even_before_finally(isolated_wp0_env):
    """Deterministically prove worker 2 is rejected while worker 1 is mid-_do_execute (before finally)."""
    _, _, signer, _, _ = isolated_wp0_env
    inside_event = threading.Event()
    release_event = threading.Event()
    tool = CustomBarrierSensitiveTool(signer, inside_event, release_event)

    params = {"path": "/workspace/inflight.txt"}
    arg_digest = compute_payload_sha256(canonicalize_arguments(params))
    cap = signer.sign_capability(
        task_id="task_wp0_inflight",
        attempt_id="att_wp0_inflight",
        approval_id="appr_wp0_inflight",
        tool_name=tool.name,
        operation="custom_sensitive_concurrent",
        canonical_resource_id="/workspace/inflight.txt",
        canonical_arg_digest=arg_digest,
    )

    first_result = []

    def worker1():
        first_result.append(
            tool.execute(
                params=params,
                capability=cap,
                attempt_id="att_wp0_inflight",
                operation="custom_sensitive_concurrent",
                canonical_resource_id="/workspace/inflight.txt",
            )
        )

    t1 = threading.Thread(target=worker1)
    t1.start()
    assert inside_event.wait(timeout=5.0)

    # While worker 1 is paused inside _do_execute (finally has NOT run yet), worker 2 attempts execution
    with pytest.raises(InvalidExecutionCapabilityError, match="reserved|consumed"):
        tool.execute(
            params=params,
            capability=cap,
            attempt_id="att_wp0_inflight",
            operation="custom_sensitive_concurrent",
            canonical_resource_id="/workspace/inflight.txt",
        )

    release_event.set()
    t1.join(timeout=5.0)
    assert len(first_result) == 1 and first_result[0].success is True
    assert tool.invocation_count == 1


def test_wp0_concurrent_calling_layer_same_capability_and_approval_lifecycle(isolated_wp0_env):
    """Synchronized two-worker ToolCallingLayer execution on custom sensitive tool."""
    db_file, store, signer, am, cm = isolated_wp0_env
    inside_event = threading.Event()
    release_event = threading.Event()
    tool = CustomBarrierSensitiveTool(signer, inside_event, release_event)
    reg = ToolRegistry()
    reg.register(tool)
    layer = ToolCallingLayer(registry=reg)

    params = {"path": "/workspace/layer_race.txt"}
    arg_digest = compute_payload_sha256(canonicalize_arguments(params))

    # Test 1: Pre-supplied same capability shared by two concurrent ToolCallingLayer workers
    cap = signer.sign_capability(
        task_id="task_wp0_layer_cap",
        attempt_id="att_wp0_layer_cap",
        approval_id="appr_wp0_layer_cap",
        tool_name=tool.name,
        operation="custom_sensitive_concurrent",
        canonical_resource_id="/workspace/layer_race.txt",
        canonical_arg_digest=arg_digest,
    )
    barrier = threading.Barrier(2)
    cap_results = []
    cap_lock = threading.Lock()

    def cap_worker(idx: int):
        req = ToolCallRequest(call_id=f"c_cap_{idx}", tool_name=tool.name, arguments=dict(params), task_id="task_wp0_layer_cap")
        ctx = TaskContext(task_id="task_wp0_layer_cap", metadata={"attempt_id": "att_wp0_layer_cap"})
        setattr(ctx, "capability", cap)
        barrier.wait(timeout=5.0)
        res = layer.execute_call(req, context=ctx)
        with cap_lock:
            cap_results.append(res)

    release_event.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(cap_worker, 1)
        f2 = pool.submit(cap_worker, 2)
        f1.result(timeout=5.0)
        f2.result(timeout=5.0)

    assert tool.invocation_count == 1
    assert sum(1 for r in cap_results if r.success) == 1
    assert sum(1 for r in cap_results if not r.success) == 1

    # Test 2: Full ApprovalManager + TaskStateStore claim path with two synchronized competing workers
    tool.invocation_count = 0
    appr_id = am.create_approval_request(
        task_id="task_wp0_appr",
        session_id="sess_wp0",
        turn_id="turn_wp0",
        agent_identity="Planner",
        tool_name=tool.name,
        operation="custom_sensitive_concurrent",
        canonical_resource_id="/workspace/layer_race.txt",
        arguments=params,
        human_preview_text=f"Approve {tool.name}",
    )
    am.record_human_decision(approval_id=appr_id, decision="APPROVED", user_id="operator", approved_arguments=params)
    cm.mark_confirmed("task_wp0_appr", tool.name, params, approval_id=appr_id)

    barrier2 = threading.Barrier(2)
    appr_results = []

    def appr_worker(idx: int):
        req = ToolCallRequest(call_id=f"c_appr_{idx}", tool_name=tool.name, arguments=dict(params), task_id="task_wp0_appr")
        ctx = TaskContext(task_id="task_wp0_appr")
        barrier2.wait(timeout=5.0)
        res = layer.execute_call(req, context=ctx)
        with cap_lock:
            appr_results.append(res)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(appr_worker, 1)
        f2 = pool.submit(appr_worker, 2)
        f1.result(timeout=5.0)
        f2.result(timeout=5.0)

    assert tool.invocation_count == 1
    winners = [r for r in appr_results if r.success]
    losers = [r for r in appr_results if not r.success]
    assert len(winners) == 1 and len(losers) == 1
    assert am.get_approval(appr_id)["status"] == "CONSUMED"
    attempt = store.get_execution_attempt(winners[0]["attempt_id"])
    assert attempt is not None and attempt["status"] == "SUCCEEDED"
    with sqlite3.connect(db_file) as conn:
        assert am.audit_ledger.verify_audit_ledger_integrity(conn) == (True, None)


def test_wp0_diagnostic_logging_redacts_structured_secrets(monkeypatch, caplog):
    """Even when SAM_DIAGNOSTIC_LOG_CONTENT=1, structured secrets must remain redacted."""
    api_key = "sk-synthetic-openai-key-999999999"
    session_tok = "tok-synthetic-session-abcde"
    password_val = "synthetic_pw_!99"
    auth_bearer = "bearer-synthetic-jwt-xyz123"
    cap_id = "cap-0123456789abcdef0123456789abcdef"

    # Unit helper checks
    raw_msg = (
        f"Authorization: Bearer {auth_bearer} X-Session-Token: {session_tok} "
        f"api_key={api_key} password={password_val} capability={cap_id}"
    )
    redacted_txt = redact_secret_text(raw_msg)
    for secret in (api_key, session_tok, password_val, auth_bearer, cap_id):
        assert secret not in redacted_txt
    assert "[REDACTED]" in redacted_txt

    nested_struct = {
        "api_key": api_key,
        "session_token": session_tok,
        "password": password_val,
        "authorization": f"Bearer {auth_bearer}",
        "execution_capability": cap_id,
        "headers": {"X-Session-Token": session_tok, "safe": "ok"},
        "safe_note": "check logs",
    }
    redacted_struct = redact_structured_data(nested_struct)
    serialized = str(redacted_struct)
    for secret in (api_key, session_tok, password_val, auth_bearer, cap_id):
        assert secret not in serialized
    assert redacted_struct["headers"]["safe"] == "ok"
    assert redacted_struct["safe_note"] == "check logs"

    # Integration check through UnifiedInputPipeline.submit with SAM_DIAGNOSTIC_LOG_CONTENT=1
    monkeypatch.setenv("SAM_DIAGNOSTIC_LOG_CONTENT", "1")
    monkeypatch.setattr("providers.llm.gateway.generate_chat", lambda **_: {"text": "ok"})
    monkeypatch.setattr("interaction.voice.speak.speak", lambda *a, **k: None)

    from contracts.agents.intent import IntentDecisionContract, IntentType
    pipeline = UnifiedInputPipeline()
    with monkeypatch.context() as mp:
        mp.setattr(
            "agents.main_agent.MainAgent.classify_sync",
            lambda self, ctx: IntentDecisionContract(
                intent_type=IntentType.CHAT,
                confidence=0.95,
                original_text=ctx.user_text,
                normalized_user_request="diagnostic check",
                classification_reason="chat",
                session_id=ctx.session_id,
                conversation_id=ctx.conversation_id,
            ),
        )
        with caplog.at_level(logging.DEBUG, logger="sam"):
            pipeline.submit(
                "TEXT",
                f"Authorization: Bearer {auth_bearer} api_key={api_key} password={password_val} capability={cap_id}",
                metadata={"session_token": session_tok, "authorization": f"Bearer {auth_bearer}"},
            )

    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    for secret in (api_key, session_tok, password_val, auth_bearer, cap_id):
        assert secret not in all_logs
