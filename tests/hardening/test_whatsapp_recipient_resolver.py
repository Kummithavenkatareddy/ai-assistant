"""
Hardening Tests: WhatsApp Recipient Resolution Pipeline
======================================================
Tests:
A) send message to gaand chat saying test
   - GROUP resolved
   - PermissionManager -> CONFIRMATION_REQUIRED
   - No send before confirmation
B) send message to an existing person
   - DIRECT_CHAT/CONTACT resolved
   - Existing person flow remains unchanged (SAFE)
C) Search query returning both person and group candidates
   - Candidate types remain distinct
   - Resolver does not collapse them into person candidates
D) Search query returning exactly one GROUP candidate
   - candidates=1, not candidates=0
   - Structured logs emitted
   - Recipient carries recipient_type='GROUP', is_group=True, display_name='GAAND CHAT... 📉'
"""

import pytest
import logging
from unittest.mock import MagicMock, patch

from capabilities.whatsapp.contact_resolver import (
    WhatsAppSearchResult,
    WhatsAppResultType,
    ContactIdentity,
    ResolutionStatus,
    WhatsAppContactResolver,
    WhatsAppRecipientResolver,
    aggregate_search_results_into_identities,
    normalize_name,
)
from capabilities.whatsapp.driver import (
    WhatsAppAutomation,
    WhatsAppContactResolutionSession,
    ContactResolutionSessionState,
)
from capabilities.whatsapp.tools import WhatsAppSendMessageTool
from security.permission_manager import PermissionManager, RiskLevel


def _build_canonical_whatsapp_harness(tmp_path, fake_automation, monkeypatch, proc_id: str = "proc-wa-9rc1"):
    """Builds canonical isolated Orchestrator -> Scheduler -> ExecutionAgent -> ToolCallingLayer -> ApprovalManager -> VerifierAgent."""
    import orchestration.orchestrator as orch_mod
    from contracts.action_result import ActionResult
    from interaction.pending.confirmation_manager import ConfirmationManager, reset_confirmation_manager
    from orchestration.orchestrator import Orchestrator
    from execution.resources.resource_manager import ResourceManager
    from orchestration.scheduling.scheduler import DeterministicScheduler
    from interaction.sessions.manager import reset_session_manager
    from orchestration.task_graph.task import Task
    from orchestration.task_graph.task_graph import TaskGraph
    from persistence.task_state_store import TaskStateStore
    from agents.verifier_agent import VerifierAgent
    from execution.tools.calling_layer import ToolCallingLayer
    from execution.tools.registry import ToolRegistry
    from execution.verification.base import BaseVerifier
    from execution.verification.registry import VerificationRegistry
    from security.approval_manager import ApprovalManager, reset_approval_manager
    from security.audit_ledger import SecurityAuditLedger
    from security.capability import CapabilitySigner, reset_capability_signer

    db_file = str(tmp_path / f"wa_{proc_id}.db")
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATABASE_PATH", db_file)

    store = TaskStateStore(db_path=db_file)
    TaskStateStore.set_instance(store)
    signer = CapabilitySigner(process_instance_id=proc_id)
    reset_capability_signer(signer)
    am = ApprovalManager(db_path=db_file, process_instance_id=proc_id, audit_ledger=SecurityAuditLedger())
    reset_approval_manager(am)
    cm = ConfirmationManager()
    reset_confirmation_manager(cm)

    rm = ResourceManager()
    reg = ToolRegistry()
    wa_tool = WhatsAppSendMessageTool(automation=fake_automation)
    reg.register(wa_tool)
    calling_layer = ToolCallingLayer(registry=reg, resource_manager=rm)

    class _WhatsAppVerifier(BaseVerifier):
        domain = "whatsapp"

        def verify(self, action_result: ActionResult, context=None) -> ActionResult:
            ok = bool(action_result.get("success"))
            res = (
                ActionResult.execution_success(action=action_result.action, result=action_result.data)
                if ok
                else ActionResult.execution_failure(action=action_result.action, error=action_result.get("error") or "failed")
            )
            res.verified = ok
            res.verification_status = "VERIFIED" if ok else "FAILED"
            return res

    vreg = VerificationRegistry()
    verifier_impl = _WhatsAppVerifier()
    vreg.register_verifier("whatsapp", verifier_impl)
    vreg.register_verifier("whatsapp.send_message", verifier_impl)
    verifier = VerifierAgent(registry=vreg)

    scheduler = DeterministicScheduler(tool_calling_layer=calling_layer, resource_manager=rm, max_workers=2)
    scheduler.verifier_agent = verifier
    from orchestration.orchestrator import set_orchestrator
    orch = Orchestrator(scheduler=scheduler, task_store=store)
    set_orchestrator(orch)
    reset_session_manager()

    def _plan_wa(goal: str, session_id: str = "sess_wa", request_id=None, params=None):
        tg = TaskGraph(graph_id="plan_wa", session_id=session_id)
        tg.add_task(Task(
            task_id="step_wa",
            step_id="step_wa",
            session_id=session_id,
            goal=goal,
            tool_name="whatsapp.send_message",
            tool_arguments=dict(params or {}),
            retry_policy={"max_retries": 0},
        ))
        return tg

    return {
        "db_path": db_file,
        "store": store,
        "am": am,
        "cm": cm,
        "signer": signer,
        "scheduler": scheduler,
        "orch": orch,
        "plan_fn": _plan_wa,
    }


def _wait_wa(pred, timeout=5.0):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(0.02)
    return pred()


class TestWhatsAppRecipientResolution:
    def test_d_single_group_candidate_discovery_and_resolution(self, caplog):
        """
        Test D: Search query returning exactly one GROUP candidate.
        Expected:
        - candidates=1, not candidates=0
        - candidate_type=GROUP
        - match_type=EXACT or PREFIX
        - status=RESOLVED
        - resolved recipient carries recipient_type='GROUP', is_group=True, display_name='GAAND CHAT... 📉'
        """
        caplog.set_level(logging.INFO)

        raw_results = [
            WhatsAppSearchResult(
                result_type=WhatsAppResultType.GROUP,
                display_name="GAAND CHAT... 📉",
                extracted_contact_name="GAAND CHAT... 📉",
                source_section="Chats",
                snippet="GAAND CHAT... 📉 22/09/2026",
                selectable=True,
                ui_element=MagicMock(name="UI_GAAND_CHAT_GROUP"),
            )
        ]

        # 1. Aggregate results - MUST NOT discard GROUP results when target_type is ANY or CONTACT
        identities, cand_map = aggregate_search_results_into_identities(raw_results, target_type="ANY")
        assert len(identities) == 1, f"Expected 1 candidate identity, got {len(identities)}"
        assert identities[0].is_group is True
        assert identities[0].display_name == "GAAND CHAT... 📉"
        assert identities[0].recipient_type == "GROUP"

        # 2. Resolve via WhatsAppRecipientResolver
        resolver = WhatsAppRecipientResolver()
        resolution = resolver.resolve(requested_query="gaand chat", candidates=identities)

        assert resolution.status in (ResolutionStatus.EXACT, ResolutionStatus.RESOLVED)
        assert resolution.selected_contact is not None
        assert resolution.selected_contact.display_name == "GAAND CHAT... 📉"
        assert resolution.selected_contact.is_group is True

        # 3. Convert to resolved recipient
        resolved_recipient = resolver.to_resolved_recipient("gaand chat", resolution)
        assert resolved_recipient.status == "RESOLVED"
        assert resolved_recipient.recipient_type == "GROUP"
        assert resolved_recipient.is_group is True
        assert resolved_recipient.display_name == "GAAND CHAT... 📉"
        assert resolved_recipient.name == "GAAND CHAT... 📉"

        # 4. Verify structured logs
        log_text = caplog.text
        assert "[WHATSAPP][RECIPIENT_RESOLUTION]" in log_text
        assert "candidate='GAAND CHAT... 📉'" in log_text
        assert "candidate_type=GROUP" in log_text
        assert "status=RESOLVED" in log_text
        assert "[WHATSAPP][RECIPIENT]" in log_text
        assert "display_name='GAAND CHAT... 📉'" in log_text
        assert "recipient_type=GROUP" in log_text
        assert "is_group=true" in log_text

    def test_c_search_returning_both_person_and_group_keeps_distinct(self):
        """
        Test C: Search query returning both person and group candidates.
        Expected:
        - Candidate types remain distinct
        - Resolver does not collapse them into person candidates
        """
        person_elem = MagicMock(name="UI_PERSON_ALPHA")
        group_elem = MagicMock(name="UI_GROUP_ALPHA")

        raw_results = [
            WhatsAppSearchResult(
                result_type=WhatsAppResultType.CONTACT,
                display_name="Project Alpha",
                extracted_contact_name="Project Alpha",
                source_section="Contacts",
                snippet="+91 9876543210",
                selectable=True,
                ui_element=person_elem,
            ),
            WhatsAppSearchResult(
                result_type=WhatsAppResultType.GROUP,
                display_name="Project Alpha",
                extracted_contact_name="Project Alpha",
                source_section="Chats",
                snippet="Project Alpha: Meeting at 3pm",
                selectable=True,
                ui_element=group_elem,
            ),
        ]

        identities, cand_map = aggregate_search_results_into_identities(raw_results, target_type="ANY")
        # Must produce TWO distinct identities: one PERSON (CONTACT) and one GROUP
        assert len(identities) == 2, f"Expected 2 distinct identities, got {len(identities)}"

        person_ident = next((i for i in identities if not i.is_group), None)
        group_ident = next((i for i in identities if i.is_group), None)

        assert person_ident is not None
        assert person_ident.recipient_type == "CONTACT"
        assert group_ident is not None
        assert group_ident.recipient_type == "GROUP"

        # Resolver deduplication and evaluation
        resolver = WhatsAppRecipientResolver()
        resolution = resolver.resolve(requested_query="Project Alpha", candidates=identities)

        # Since both match with identical high scores, resolver must declare AMBIGUOUS (not collapse into person)
        assert resolution.status == ResolutionStatus.AMBIGUOUS
        assert len(resolution.candidates) == 2
        cand_types = {getattr(c[0], "recipient_type", "") for c in resolution.candidates}
        assert "CONTACT" in cand_types
        assert "GROUP" in cand_types

    def test_a_send_message_to_group_requires_permission_confirmation(self, tmp_path, monkeypatch):
        """
        Test A: send message to gaand chat saying test via canonical pipeline:
        - GROUP resolved
        - PermissionManager -> CONFIRMATION_REQUIRED
        - Durable trusted_approvals PENDING created; 0 sends before confirmation
        - Mutated recipient/message fails claim binding
        - Explicit rejection blocks send; explicit approval sends once & finishes VERIFIED
        """
        import sqlite3
        from contracts.agents.orchestration import OrchestrationRequest
        from orchestration.orchestrator import reset_orchestrator
        from persistence.task_state_store import TaskStateStore
        from security.approval_manager import ApprovalAttemptBindingMismatchError, reset_approval_manager
        from security.capability import reset_capability_signer
        from interaction.pending.confirmation_manager import reset_confirmation_manager

        pm = PermissionManager()

        group_item = MagicMock()
        group_item.Name = "GAAND CHAT... 📉"

        raw_results = [
            WhatsAppSearchResult(
                result_type=WhatsAppResultType.GROUP,
                display_name="GAAND CHAT... 📉",
                extracted_contact_name="GAAND CHAT... 📉",
                source_section="Chats",
                snippet="GAAND CHAT... 📉 22/09/2026",
                selectable=True,
                ui_element=group_item,
            )
        ]

        automation = WhatsAppAutomation()
        with patch.object(automation, "_discover_candidates_mock", return_value=aggregate_search_results_into_identities(raw_results)):
            with patch.object(automation, "focus_whatsapp_window", return_value=(True, 12345)):
                automation.root_control = MagicMock()
                resolved = automation.resolve_recipient("gaand chat", recipient_type="CONTACT")

                assert resolved.status == "RESOLVED"
                assert resolved.is_group is True
                assert resolved.recipient_type == "GROUP"
                assert resolved.display_name == "GAAND CHAT... 📉"

        perm_res = pm._evaluate_risk("whatsapp_send", {
            "contact": resolved.display_name,
            "contact_name": resolved.display_name,
            "message": "test message to group",
            "is_group": resolved.is_group,
            "recipient_type": resolved.recipient_type,
        })
        assert perm_res.risk == RiskLevel.CONFIRMATION_REQUIRED
        assert "requires user confirmation" in perm_res.reason

        fake_adapter = MagicMock()
        fake_adapter.resolve_recipient.return_value = resolved
        fake_adapter.send_message.return_value = (
            True,
            "Message sent",
            {"verified": True, "verification_status": "VERIFIED"},
        )

        env = _build_canonical_whatsapp_harness(tmp_path, fake_adapter, monkeypatch, proc_id="proc-test-a")
        try:
            orch = env["orch"]
            store = env["store"]
            am = env["am"]
            group_params = {
                "contact_name": resolved.display_name,
                "message": "test message to group",
                "recipient_type": "GROUP",
                "is_group": True,
            }

            # 1. Submit unconfirmed GROUP task -> pauses WAITING_FOR_USER with PENDING in trusted_approvals
            orch.plan_task_graph = lambda goal, session_id="sess_a", request_id=None: env["plan_fn"](goal, session_id, request_id, group_params)
            orch.submit_task(OrchestrationRequest(task_id="task_group_rej", goal="Send WhatsApp", session_id="sess_a"))
            assert _wait_wa(lambda: (t := store.get_canonical_task("task_group_rej")) and t.status == "WAITING_FOR_USER")
            assert fake_adapter.send_message.call_count == 0

            pending = am.list_pending_approvals(session_id="sess_a")
            assert len(pending) == 1
            conn = sqlite3.connect(env["db_path"])
            try:
                row = conn.execute("SELECT status, canonical_resource_id FROM trusted_approvals WHERE approval_id = ?", (pending[0]["approval_id"],)).fetchone()
                assert row is not None and row[0] == "PENDING"
            finally:
                conn.close()

            # 2. Mutating recipient or message fails resolution/claim binding -> 0 sends
            bad_args = orch.resolve_approval(
                decision="APPROVED",
                approval_id=pending[0]["approval_id"],
                session_id="sess_a",
                approved_arguments={"contact_name": "EvilGroup", "message": "test message to group"},
            )
            assert bad_args["success"] is False
            assert fake_adapter.send_message.call_count == 0

            # 3. Rejecting blocks side effects permanently -> 0 sends
            rej = orch.resolve_approval(decision="REJECTED", approval_id=pending[0]["approval_id"], session_id="sess_a")
            assert rej["success"] is True and rej["status"] == "REJECTED"
            assert _wait_wa(lambda: (t := store.get_canonical_task("task_group_rej")) and t.status in ("CANCELLED", "FAILED", "REJECTED"))
            assert fake_adapter.send_message.call_count == 0

            # 4. Fresh task with explicit APPROVED executes once and completes VERIFIED
            orch.plan_task_graph = lambda goal, session_id="sess_a", request_id=None: env["plan_fn"](goal, session_id, request_id, group_params)
            orch.submit_task(OrchestrationRequest(task_id="task_group_ok", goal="Send WhatsApp", session_id="sess_a"))
            assert _wait_wa(lambda: (t := store.get_canonical_task("task_group_ok")) and t.status == "WAITING_FOR_USER")
            pending2 = am.list_pending_approvals(session_id="sess_a")
            assert len(pending2) == 1

            # Approve original parameters first, then verify direct claim with mutated payload fails ApprovalBindingMismatchError
            ok = orch.resolve_approval(decision="APPROVED", approval_id=pending2[0]["approval_id"], session_id="sess_a")
            assert ok["success"] is True and ok["status"] == "APPROVED"
            done = _wait_wa(lambda: (t := store.get_canonical_task("task_group_ok")) and t.status == "COMPLETED" and t)
            assert done and done.status == "COMPLETED"
            assert fake_adapter.send_message.call_count == 1

            # Verify direct APPROVED-claim with mutated payload raises ApprovalBindingMismatchError & sends 0
            orch.plan_task_graph = lambda goal, session_id="sess_a", request_id=None: env["plan_fn"](goal, session_id, request_id, group_params)
            orch.submit_task(OrchestrationRequest(task_id="task_group_tamper", goal="Send WhatsApp", session_id="sess_a"))
            assert _wait_wa(lambda: (t := store.get_canonical_task("task_group_tamper")) and t.status == "WAITING_FOR_USER")
            pending3 = am.list_pending_approvals(session_id="sess_a")
            assert len(pending3) == 1
            assert am.record_human_decision(approval_id=pending3[0]["approval_id"], decision="APPROVED", session_id="sess_a") is True

            from security.approval_manager import canonicalize_arguments, compute_payload_sha256
            tamper_args = {
                "contact_name": resolved.display_name,
                "message": "tampered body",
                "recipient_type": "GROUP",
                "is_group": True,
            }
            tamper_att = store.create_execution_attempt(
                task_id=pending3[0]["task_id"],
                approval_id=None,
                lease_id="lease_tamper",
                tool_name="whatsapp.send_message",
                operation="send_message",
                canonical_resource_id=resolved.display_name,
                canonical_arg_digest=compute_payload_sha256(canonicalize_arguments(tamper_args)),
                process_instance_id=env["signer"].process_instance_id,
            )
            with pytest.raises(ApprovalAttemptBindingMismatchError):
                am.claim_approval_for_attempt(
                    attempt_id=tamper_att,
                    approval_id=pending3[0]["approval_id"],
                    lease_id="lease_tamper",
                )
            assert fake_adapter.send_message.call_count == 1
        finally:
            env["scheduler"].shutdown(wait=False)
            reset_orchestrator()
            reset_approval_manager(None)
            reset_confirmation_manager(None)
            reset_capability_signer(None)
            TaskStateStore.set_instance(None)

    def test_b_send_message_to_existing_person_flow_unchanged(self):
        """
        Test B: send message to an existing person
        Expected:
        - DIRECT_CHAT/CONTACT resolved
        - existing person flow remains unchanged (SAFE)
        """
        pm = PermissionManager()

        person_item = MagicMock()
        person_item.Name = "Suhas Naik"

        raw_results = [
            WhatsAppSearchResult(
                result_type=WhatsAppResultType.DIRECT_CHAT,
                display_name="Suhas Naik",
                extracted_contact_name="Suhas Naik",
                source_section="Chats",
                snippet="+91 9999999999",
                selectable=True,
                ui_element=person_item,
            )
        ]

        automation = WhatsAppAutomation()
        with patch.object(automation, "_discover_candidates_mock", return_value=aggregate_search_results_into_identities(raw_results)):
            with patch.object(automation, "focus_whatsapp_window", return_value=(True, 12345)):
                automation.root_control = MagicMock()
                resolved = automation.resolve_recipient("suhas naik", recipient_type="CONTACT")

                assert resolved.status == "RESOLVED"
                assert resolved.is_group is False
                assert resolved.recipient_type == "CONTACT"
                assert resolved.display_name == "Suhas Naik"

        perm_res = pm._evaluate_risk("whatsapp_send", {
            "contact": resolved.display_name,
            "contact_name": resolved.display_name,
            "message": "good night",
            "is_group": resolved.is_group,
            "recipient_type": resolved.recipient_type,
        })
        assert perm_res.risk == RiskLevel.SAFE

    def test_no_progressive_refinement_when_matching_group_present(self):
        """
        Requirement 8: Do not use progressive refinement when current search already contains
        a selectable matching GROUP result.
        """
        raw_results = [
            WhatsAppSearchResult(
                result_type=WhatsAppResultType.GROUP,
                display_name="GAAND CHAT... 📉",
                extracted_contact_name="GAAND CHAT... 📉",
                source_section="Chats",
                selectable=True,
                ui_element=MagicMock(),
            )
        ]

        automation = WhatsAppAutomation()
        mock_root = MagicMock()
        with patch.object(automation, "_discover_candidates_mock", return_value=aggregate_search_results_into_identities(raw_results)):
            session = WhatsAppContactResolutionSession(
                automation=automation,
                hwnd_or_root=mock_root,
                is_mock=True,
                debounce_sec=0.01,
                target_type="ANY"
            )
            state, res, cand_map = session.execute_search_session("gaand chat")

            assert state == ContactResolutionSessionState.RESOLVED
            assert res is not None
            assert res.status == ResolutionStatus.EXACT
            assert res.selected_contact.display_name == "GAAND CHAT... 📉"
            # poll_count should be 1 (early stopping on exact match, no progressive refinement)
            assert session.poll_count == 1

    def test_prefix_truncation_resolution_and_integrity(self):
        """
        Requirement 5: Support normalized exact/prefix matching so WhatsApp display truncation/emoji
        does not prevent resolution or fail integrity checks.
        """
        from capabilities.whatsapp.contact_resolver import check_recipient_integrity

        cand = ContactIdentity(
            display_name="GAAND CHAT...",
            normalized_name="gaand chat",
            is_group=True,
            recipient_type="GROUP",
        )
        resolver = WhatsAppRecipientResolver()
        resolution = resolver.resolve("gaand chat", [cand])

        assert resolution.status == ResolutionStatus.EXACT
        assert resolution.selected_contact is not None
        assert resolution.selected_contact.display_name == "GAAND CHAT..."

        # Verify integrity check passes despite truncation
        ok, reason = check_recipient_integrity(
            requested_name="gaand chat",
            requested_phone=None,
            actual_name="GAAND CHAT..."
        )
        assert ok is True

    def test_end_to_end_action_executor_group_confirmation(self, tmp_path, monkeypatch):
        """
        Canonical E2E group confirmation through Orchestrator -> DeterministicScheduler -> ExecutionAgent
        -> AgentHarness -> ToolCallingLayer -> ApprovalManager -> Fake Adapter -> VerifierAgent.
        """
        from contracts.agents.orchestration import OrchestrationRequest
        from interaction.pending.confirmation_manager import reset_confirmation_manager
        from orchestration.orchestrator import reset_orchestrator
        from persistence.task_state_store import TaskStateStore
        from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
        from security.approval_manager import reset_approval_manager
        from security.capability import reset_capability_signer

        mock_resolved = ResolvedWhatsAppRecipient(
            name="GAAND CHAT... 📉",
            display_name="GAAND CHAT... 📉",
            recipient_type="GROUP",
            is_group=True,
            status="RESOLVED",
        )
        fake_adapter = MagicMock()
        fake_adapter.resolve_recipient.return_value = mock_resolved
        fake_adapter.send_message.return_value = (
            True,
            "Message sent to GAAND CHAT... 📉",
            {"verified": True, "verification_status": "VERIFIED"},
        )

        env = _build_canonical_whatsapp_harness(tmp_path, fake_adapter, monkeypatch, proc_id="proc-e2e-group")
        try:
            orch = env["orch"]
            store = env["store"]
            am = env["am"]
            group_params = {
                "contact_name": "GAAND CHAT... 📉",
                "message": "this is test message to group. checking safety policy",
                "is_group": True,
                "recipient_type": "GROUP",
            }
            orch.plan_task_graph = lambda goal, session_id="sess_e2e_grp", request_id=None: env["plan_fn"](goal, session_id, request_id, group_params)
            orch.submit_task(OrchestrationRequest(task_id="task_e2e_group", goal="Message group", session_id="sess_e2e_grp"))

            waiting = _wait_wa(lambda: (t := store.get_canonical_task("task_e2e_group")) and t.status == "WAITING_FOR_USER" and t)
            assert waiting and waiting.status == "WAITING_FOR_USER"
            assert fake_adapter.send_message.call_count == 0

            pending = am.list_pending_approvals(session_id="sess_e2e_grp")
            assert len(pending) == 1
            assert pending[0]["status"] == "PENDING"
            assert pending[0]["canonical_resource_id"] == "GAAND CHAT... 📉"

            # Explicitly approving resumes once and finishes verified
            resumed = orch.resolve_approval(decision="APPROVED", approval_id=pending[0]["approval_id"], session_id="sess_e2e_grp")
            assert resumed["success"] is True and resumed["status"] == "APPROVED"

            completed = _wait_wa(lambda: (t := store.get_canonical_task("task_e2e_group")) and t.status == "COMPLETED" and t)
            assert completed and completed.status == "COMPLETED"
            assert fake_adapter.send_message.call_count == 1
            assert am.get_approval(pending[0]["approval_id"])["status"] == "CONSUMED"
        finally:
            env["scheduler"].shutdown(wait=False)
            reset_orchestrator()
            reset_approval_manager(None)
            reset_confirmation_manager(None)
            reset_capability_signer(None)
            TaskStateStore.set_instance(None)

