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

from execution.drivers.whatsapp.contact_resolver import (
    WhatsAppSearchResult,
    WhatsAppResultType,
    ContactIdentity,
    ResolutionStatus,
    WhatsAppContactResolver,
    WhatsAppRecipientResolver,
    aggregate_search_results_into_identities,
    normalize_name,
)
from execution.drivers.whatsapp.driver import (
    WhatsAppAutomation,
    WhatsAppContactResolutionSession,
    ContactResolutionSessionState,
)
from execution.adapters.whatsapp import WhatsAppSendMessageTool
from security.permission_manager import PermissionManager, RiskLevel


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

    def test_a_send_message_to_group_requires_permission_confirmation(self):
        """
        Test A: send message to gaand chat saying test
        Expected:
        - GROUP resolved
        - PermissionManager -> CONFIRMATION_REQUIRED
        - No send before confirmation
        """
        pm = PermissionManager()

        # Step 1: Simulated search result for 'gaand chat' returning GROUP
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

        # Step 2: PermissionManager evaluation with group parameters
        perm_res = pm._evaluate_risk("whatsapp_send", {
            "contact": resolved.display_name,
            "contact_name": resolved.display_name,
            "message": "test message to group",
            "is_group": resolved.is_group,
            "recipient_type": resolved.recipient_type,
        })
        assert perm_res.risk == RiskLevel.CONFIRMATION_REQUIRED
        assert "requires user confirmation" in perm_res.reason

        # Step 3: WhatsAppSendMessageTool rejects execution without prior confirmation
        tool = WhatsAppSendMessageTool(automation=automation)
        with patch.object(automation, "resolve_recipient", return_value=resolved):
            res = tool.execute({
                "contact_name": "gaand chat",
                "message": "test message to group",
                "confirmed": False
            })
            assert res.success is False
            assert res.error_type == "CONFIRMATION_REQUIRED"
            assert res.execution_status == "WAITING_FOR_CONFIRMATION"
            assert "is a group chat — requires confirmation" in res.message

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
        from execution.drivers.whatsapp.contact_resolver import check_recipient_integrity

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

    def test_end_to_end_action_executor_group_confirmation(self):
        """
        Requirement 10: Group sends MUST reach PermissionManager as GROUP/is_group=True
        and require confirmation before sending.
        """
        from services.action_executor import ActionExecutor
        from execution.drivers.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
        from core.intent_result import IntentResult

        executor = ActionExecutor.__new__(ActionExecutor)
        executor.permissions = PermissionManager()
        executor.tts_enabled = False
        executor._speak = MagicMock()

        intent = IntentResult(
            action="whatsapp_send",
            parameters={"contact": "gaand chat", "message": "this is test message to group. checking safety policy"},
            confidence=1.0,
            target="gaand chat"
        )

        mock_resolved = ResolvedWhatsAppRecipient(
            name="GAAND CHAT... 📉",
            display_name="GAAND CHAT... 📉",
            recipient_type="GROUP",
            is_group=True,
            status="RESOLVED"
        )

        with patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_resolved):
            with patch("core.confirmation_manager.get_confirmation_manager") as mock_cm_fn:
                mock_cm = MagicMock()
                mock_cm.is_action_confirmed.return_value = False
                mock_cm_fn.return_value = mock_cm

                result = executor.execute(intent)

                # The action must require confirmation and NOT proceed to delivery
                assert result.status_string in ("waiting_user", "waiting_confirmation")
                assert result.success is False
                assert intent.parameters.get("is_group") is True
                assert intent.parameters.get("recipient_type") == "GROUP"
                assert intent.parameters.get("contact") == "GAAND CHAT... 📉"
                mock_cm.register_confirmation.assert_called_once()

