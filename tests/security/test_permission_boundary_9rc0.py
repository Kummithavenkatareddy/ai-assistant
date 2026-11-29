"""Phase 9R-C0 pure permission policy & anti-side-effect security regression tests."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from capabilities.whatsapp.driver import WhatsAppAutomation
from security.approval_manager import (
    ApprovalAttemptBindingMismatchError,
    ApprovalManager,
)
from security.capability import CapabilitySigner
from security.permission_manager import PermissionManager, RiskLevel
from security import terminal_policy
from persistence.task_state_store import TaskStateStore


def test_permission_manager_has_no_driver_imports_in_ast():
    """Static AST check: security/permission_manager.py and security/terminal_policy.py never import drivers."""
    for rel in ("security/permission_manager.py", "security/terminal_policy.py"):
        tree = ast.parse(Path(rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("execution."), f"{rel} must not import {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("execution."), f"{rel} must not import {mod}"


def test_whatsapp_permission_evaluation_triggers_zero_uia_or_driver_calls():
    """PermissionManager._evaluate_risk must never instantiate WhatsAppAutomation or call resolve_recipient."""
    pm = PermissionManager()
    with patch.object(WhatsAppAutomation, "__init__", side_effect=AssertionError("Must not instantiate WhatsAppAutomation")), \
         patch.object(WhatsAppAutomation, "resolve_recipient", side_effect=AssertionError("Must not call resolve_recipient")):
        r1 = pm._evaluate_risk("whatsapp_send", {"contact": "Rahul", "message": "Hello"})
        assert r1.risk == RiskLevel.CONFIRMATION_REQUIRED

        r2 = pm._evaluate_risk("whatsapp.send_message", {
            "contact_name": "Suhas Naik",
            "message": "Good morning",
            "recipient_type": "CONTACT",
        })
        assert r2.is_allowed is True
        assert r2.risk == RiskLevel.SAFE


def test_missing_unknown_and_forged_whatsapp_identity_rejected():
    """Missing recipients fail closed; ambiguous/untrusted/forged metadata cannot auto-authorize."""
    pm = PermissionManager()

    # Missing identity fails closed
    missing = pm._evaluate_risk("whatsapp.send_message", {"message": "hello"})
    assert missing.is_allowed is False
    assert missing.risk == RiskLevel.DANGEROUS

    # Untrusted source cannot auto-approve even with CONTACT type
    untrusted = pm._evaluate_risk("whatsapp.send_message", {
        "contact": "Rahul",
        "message": "hello",
        "recipient_type": "CONTACT",
        "input_source": "WEB_CONTENT",
    })
    assert untrusted.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Forged override flags fail closed
    forged = pm._evaluate_risk("whatsapp.send_message", {
        "contact": "Rahul",
        "message": "hello",
        "recipient_type": "CONTACT",
        "skip_recipient_check": True,
    })
    assert forged.is_allowed is False
    assert forged.risk == RiskLevel.DANGEROUS

    # Forged is_group=False cannot downgrade resolved GROUP identity
    forged_group = pm._evaluate_risk("whatsapp.send_message", {
        "contact": "Project Group",
        "message": "hi all",
        "is_group": False,
        "recipient_type": "CONTACT",
        "_recipient_validated": True,
        "_resolved_identity": SimpleNamespace(
            status="RESOLVED",
            is_group=True,
            recipient_type="GROUP",
            display_name="Project Group",
            name="Project Group",
            source="whatsapp_verified",
        ),
    })
    assert forged_group.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Contact label conflicting with resolved identity must require confirmation
    mismatched = pm._evaluate_risk("whatsapp.send_message", {
        "contact": "Attacker",
        "message": "hi",
        "recipient_type": "CONTACT",
        "_resolved_identity": SimpleNamespace(
            status="RESOLVED",
            is_group=False,
            recipient_type="CONTACT",
            display_name="Rahul",
            name="Rahul",
            source="whatsapp_verified",
        ),
    })
    assert mismatched.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Valid trusted individual metadata stays SAFE
    valid = pm._evaluate_risk("whatsapp.send_message", {
        "contact": "Rahul",
        "message": "On my way",
        "recipient_type": "CONTACT",
        "_resolved_identity": SimpleNamespace(
            status="RESOLVED",
            is_group=False,
            recipient_type="CONTACT",
            display_name="Rahul",
            name="Rahul",
            source="whatsapp_verified",
        ),
    })
    assert valid.is_allowed is True
    assert valid.risk == RiskLevel.SAFE


def test_changed_recipient_or_payload_invalidates_durable_approval(tmp_path, monkeypatch):
    """Mutating canonical WhatsApp recipient or message payload after approval fails atomic claim."""
    db_file = str(tmp_path / "wa_bind.db")
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATABASE_PATH", db_file)

    store = TaskStateStore(db_path=db_file)
    signer = CapabilitySigner(process_instance_id="proc-9rc0-wa")
    am = ApprovalManager(db_path=db_file, process_instance_id=signer.process_instance_id)

    from contracts.task_state import CanonicalTaskState
    store.create_canonical_task_once(
        CanonicalTaskState(task_id="task_wa_bind", goal="Send WhatsApp", session_id="s1")
    )

    approved_args = {"contact_name": "Rahul", "message": "Meet at 5"}
    appr_id = am.create_pending_approval(
        task_id="task_wa_bind",
        session_id="s1",
        turn_id="t1",
        agent_identity="ExecutionAgent",
        tool_name="whatsapp.send_message",
        operation="send_message",
        canonical_resource_id="Rahul",
        arguments=approved_args,
        human_preview_text="Send 'Meet at 5' to Rahul",
    )
    assert am.record_human_decision(approval_id=appr_id, decision="APPROVED", session_id="s1") is True
    dec = am.get_approval(appr_id)
    assert dec["status"] == "APPROVED"

    # Mutated recipient claim attempt MUST fail
    from security.approval_manager import canonicalize_arguments, compute_payload_sha256
    att_bad_res = store.create_execution_attempt(
        task_id="task_wa_bind",
        approval_id=None,
        lease_id="lease-bad-res",
        tool_name="whatsapp.send_message",
        operation="send_message",
        canonical_resource_id="Eve",
        canonical_arg_digest=dec["canonical_arg_digest"],
        process_instance_id=signer.process_instance_id,
    )
    with pytest.raises(ApprovalAttemptBindingMismatchError):
        am.claim_approval_for_attempt(
            attempt_id=att_bad_res,
            approval_id=appr_id,
            lease_id="lease-bad-res",
        )

    # Mutated payload digest claim attempt MUST fail
    tampered_digest = compute_payload_sha256(
        canonicalize_arguments({"contact_name": "Rahul", "message": "Transfer money now"})
    )
    att_bad_msg = store.create_execution_attempt(
        task_id="task_wa_bind",
        approval_id=None,
        lease_id="lease-bad-msg",
        tool_name="whatsapp.send_message",
        operation="send_message",
        canonical_resource_id="Rahul",
        canonical_arg_digest=tampered_digest,
        process_instance_id=signer.process_instance_id,
    )
    with pytest.raises(ApprovalAttemptBindingMismatchError):
        am.claim_approval_for_attempt(
            attempt_id=att_bad_msg,
            approval_id=appr_id,
            lease_id="lease-bad-msg",
        )


def test_terminal_risk_evaluation_launches_zero_subprocesses():
    """Terminal policy classification via PermissionManager & terminal_policy launches zero processes."""
    pm = PermissionManager()
    with patch("subprocess.Popen", side_effect=AssertionError("Must not launch subprocess")), \
         patch("subprocess.run", side_effect=AssertionError("Must not run subprocess")):
        r_safe = pm._evaluate_risk("terminal_run", {"command": "git status"})
        assert r_safe.is_allowed is True
        assert r_safe.risk == RiskLevel.SAFE

        r_mod = pm._evaluate_risk("terminal_run", {"command": "mkdir build_out"})
        assert r_mod.is_allowed is True
        assert r_mod.risk == RiskLevel.CONFIRMATION_REQUIRED

        r_deny = pm._evaluate_risk("terminal_run", {"command": "rm -rf /"})
        assert r_deny.is_allowed is False
        assert r_deny.risk == RiskLevel.DANGEROUS

        r_esc = pm._evaluate_risk("terminal_run", {"command": "powershell -c whoami"})
        assert r_esc.is_allowed is False
        assert r_esc.risk == RiskLevel.DANGEROUS

        r_chain = pm._evaluate_risk("terminal.execute", {"command": "echo hi && del secret.txt"})
        assert r_chain.is_allowed is False
        assert r_chain.risk == RiskLevel.DANGEROUS

        ok, lvl, _ = terminal_policy.evaluate_risk("git push origin main")
        assert ok is True
        assert lvl == terminal_policy.RiskLevel.DANGEROUS
