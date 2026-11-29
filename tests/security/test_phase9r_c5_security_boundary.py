"""Phase 9R-C5 Wave 3 security boundary consolidation & fail-closed regression tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from contracts.agents.execution import StepExecutionRequest
from execution.tools.registry import get_tool_registry
from security.approval_manager import (
    ApprovalManager,
    canonicalize_arguments,
    compute_payload_sha256,
    get_tool_defaults_resolver,
)
from security.permission_manager import PermissionManager, RiskLevel


def test_step_execution_request_nested_depth_exceeded_fails_closed():
    nested: dict = {"leaf": "ok"}
    for _ in range(8):
        nested = {"sub": nested}

    with pytest.raises(ValidationError, match="validation depth"):
        StepExecutionRequest(
            task_id="t_depth",
            step_id="s1",
            tool_name="weather.query",
            parameters=nested,
        )

    with pytest.raises(ValidationError, match="validation depth"):
        StepExecutionRequest(
            task_id="t_depth_meta",
            step_id="s1",
            tool_name="weather.query",
            parameters={},
            metadata=nested,
        )


def test_whatsapp_conflicting_resolved_and_pre_resolved_identity_requires_confirmation():
    pm = PermissionManager()
    res = pm._evaluate_risk(
        "whatsapp.send_message",
        {
            "contact": "Alice",
            "message": "Hi",
            "_resolved_identity": {
                "status": "RESOLVED",
                "display_name": "Alice",
                "is_group": True,
                "group_jid": "120363999@g.us",
                "source": "contacts_db",
            },
            "pre_resolved_identity": {
                "status": "RESOLVED",
                "display_name": "Alice",
                "is_group": False,
                "recipient_type": "CONTACT",
                "source": "contacts_db",
            },
        },
    )
    assert res.risk == RiskLevel.CONFIRMATION_REQUIRED


def test_approval_manager_normalizes_omitted_schema_defaults_via_callback(tmp_path):
    # Ensure registry initializes callback without importing execution inside security/
    _ = get_tool_registry()
    assert get_tool_defaults_resolver() is not None

    db_path = str(tmp_path / "approvals_defaults.db")
    from persistence.task_state_store import TaskStateStore
    store = TaskStateStore(db_path=db_path)
    am = ApprovalManager(db_path=db_path, process_instance_id="proc_defaults")

    store.record_task_created("task_def", action="search docs")
    full_args = {"query": "sam architecture", "site": "google"}
    appr_id = am.create_approval_request(
        task_id="task_def",
        session_id="sess_def",
        turn_id="turn_1",
        agent_identity="ExecutorAgent",
        tool_name="browser.search",
        operation="search",
        arguments=full_args,
        human_preview_text="Search google for sam architecture",
        canonical_resource_id="browser:google",
    )
    # Tampered argument must still fail closed with ApprovalBindingMismatchError
    from security.approval_manager import ApprovalBindingMismatchError
    with pytest.raises(ApprovalBindingMismatchError):
        am.record_human_decision(
            approval_id=appr_id,
            decision="APPROVED",
            session_id="sess_def",
            approved_arguments={"query": "malicious query"},
        )

    # Caller approves omitting optional default site="google"
    ok = am.record_human_decision(
        approval_id=appr_id,
        decision="APPROVED",
        session_id="sess_def",
        approved_arguments={"query": "sam architecture"},
    )
    assert ok is True
    assert am.get_approval(appr_id)["status"] == "APPROVED"
    import sqlite3
    with sqlite3.connect(db_path) as check_conn:
        valid, err = am.audit_ledger.verify_audit_ledger_integrity(check_conn)
    assert valid is True, err
