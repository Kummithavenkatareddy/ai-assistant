"""
Focused WhatsApp Desktop Automation Fix Tests.

Tests cover all bugs identified in the WhatsApp automation review:

1. Parser: "send WhatsApp message to harshith saying good night" → contact=harshith
2. Unique contact: Suhas Naik → one result → CONTACT → SAFE (no confirmation)
3. Ambiguous contact: Suhas → Suhas, Suhas Naik → AMBIGUOUS_CONTACT
4. Group: Project Team → GROUP → CONFIRMATION_REQUIRED
5. Search mechanism: WhatsApp contact-search does NOT invoke Ctrl+F
6. Chat verification: correct header → allowed, wrong header → rejected
7. Send verification: message appears in correct conversation
8. Task normalizer: complex-path parsing uses WhatsApp parser
9. Permission classification: unique CONTACT → SAFE, GROUP → CONFIRMATION_REQUIRED
"""

import re
import pytest
from unittest.mock import patch, MagicMock, PropertyMock

from orchestration.fast_path.whatsapp_parser import (
    parse_whatsapp_intent,
    normalize_whatsapp_contact,
    validate_whatsapp_contact,
    normalize_message_text,
)
from core.canonical_task import normalize_task, _infer_args_from_text
from security.permission_manager import PermissionManager, RiskLevel
from execution.drivers.whatsapp.driver import (
    WhatsAppAutomation,
    MockUIControl,
    WhatsAppExecutionResult,
    WhatsAppState,
)
from execution.drivers.whatsapp.contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
)
from execution.verification.whatsapp import verify_active_chat
from execution.adapters.whatsapp import WhatsAppSendMessageTool
from contracts.schemas import PermissionLevel


# ==============================================================================
# Section 1: Parser Fix Tests (Bug #2 — "harshith" parsing)
# ==============================================================================

class TestWhatsAppParserFix:
    """Verifies that the WhatsApp parser correctly extracts contact and message."""

    def test_send_whatsapp_message_to_harshith_saying_good_night(self):
        """The exact bug case: must extract contact=harshith, not 'whatsapp message to harshith'."""
        result = parse_whatsapp_intent("send WhatsApp message to harshith saying good night")
        assert result is not None
        assert result["action"] == "whatsapp_send"
        assert result["contact"] == "harshith"
        assert result["message"] == "good night"

    def test_send_message_to_rahul_saying_hello(self):
        result = parse_whatsapp_intent("send a WhatsApp message to Rahul saying hello")
        assert result is not None
        assert result["contact"].lower() == "rahul"
        assert result["message"] == "hello"

    def test_message_rahul_saying_hello(self):
        result = parse_whatsapp_intent("message Rahul saying hello")
        assert result is not None
        assert result["contact"].lower() == "rahul"
        assert result["message"] == "hello"

    def test_send_hello_to_rahul_on_whatsapp(self):
        result = parse_whatsapp_intent("send Rahul a WhatsApp message saying hello")
        assert result is not None
        assert result["contact"].lower() == "rahul"
        assert result["message"] == "hello"

    def test_send_message_to_suhas_naik_saying_good_night(self):
        result = parse_whatsapp_intent("send message to suhas naik saying good night")
        assert result is not None
        assert result["contact"].lower() == "suhas naik"
        assert result["message"] == "good night"

    def test_tell_harshith_good_night(self):
        result = parse_whatsapp_intent("tell harshith that good night")
        assert result is not None
        assert result["contact"].lower() == "harshith"
        assert result["message"] == "good night"


# ==============================================================================
# Section 2: Task Normalizer Fix Tests (Bug #2 — complex-path parsing)
# ==============================================================================

class TestTaskNormalizerWhatsAppFix:
    """Verifies that the canonical_task normalizer uses the WhatsApp parser."""

    def test_task_normalizer_harshith_extraction(self):
        """The exact runtime bug: task normalizer must produce contact=harshith."""
        args = _infer_args_from_text("send whatsapp message to harshith saying good night", "whatsapp_send")
        assert args.get("contact") is not None
        contact = args["contact"].lower()
        # Must NOT contain 'whatsapp message to'
        assert "whatsapp message" not in contact
        assert "harshith" in contact
        assert args.get("message") is not None
        assert "good night" in args["message"].lower()

    def test_task_normalizer_send_message_to_rahul(self):
        args = _infer_args_from_text("send message to rahul saying hello", "whatsapp_send")
        assert args.get("contact") is not None
        assert "rahul" in args["contact"].lower()
        assert "message" not in args["contact"].lower()

    def test_task_normalize_full_pipeline(self):
        """Test the full normalize_task pipeline with a string task."""
        canonical = normalize_task("send whatsapp message to harshith saying good night")
        assert canonical.action == "whatsapp_send"
        contact = canonical.arguments.get("contact", "").lower()
        assert "harshith" in contact
        assert "whatsapp message" not in contact


# ==============================================================================
# Section 3: Permission Classification Fix Tests (Bug #3)
# ==============================================================================

class TestPermissionClassification:
    """Verifies unique CONTACT → SAFE, GROUP → CONFIRMATION_REQUIRED."""

    def test_unique_contact_is_safe(self):
        """A unique individual contact should be SAFE — no confirmation needed."""
        pm = PermissionManager()
        result = pm._evaluate_risk("whatsapp_send", {
            "contact": "suhas naik",
            "message": "good night",
            "recipient_type": "CONTACT",
        })
        assert result.risk == RiskLevel.SAFE
        assert result.is_allowed is True

    def test_group_requires_confirmation(self):
        """Group messaging must require confirmation."""
        pm = PermissionManager()
        result = pm._evaluate_risk("whatsapp_send", {
            "contact": "Project Team",
            "message": "meeting at 5",
            "recipient_type": "GROUP",
            "is_group": True,
        })
        assert result.risk == RiskLevel.CONFIRMATION_REQUIRED

    def test_ambiguous_contact_requires_confirmation(self):
        """Ambiguous contacts must require confirmation/clarification."""
        pm = PermissionManager()
        result = pm._evaluate_risk("whatsapp_send", {
            "contact": "Suhas",
            "message": "hello",
            "contact_status": "AMBIGUOUS_CONTACT",
        })
        assert result.risk == RiskLevel.CONFIRMATION_REQUIRED

    def test_bulk_message_requires_confirmation(self):
        pm = PermissionManager()
        result = pm._evaluate_risk("whatsapp_send", {
            "contact": "everyone",
            "message": "hello",
            "is_bulk": True,
        })
        assert result.risk == RiskLevel.CONFIRMATION_REQUIRED

    def test_tool_permission_level_is_not_confirmation_required(self):
        """WhatsAppSendMessageTool should NOT have CONFIRMATION_REQUIRED permission_level."""
        tool = WhatsAppSendMessageTool()
        assert tool.permission_level != PermissionLevel.CONFIRMATION_REQUIRED
        assert tool.permission_level == PermissionLevel.SAFE_WRITE


# ==============================================================================
# Section 4: Search Mechanism Tests (Bug #1 — Ctrl+F)
# ==============================================================================

class TestSearchMechanism:
    """Asserts that WhatsApp contact-search does NOT invoke Ctrl+F."""

    def test_no_ctrl_f_in_search_method_source(self):
        """The _activate_and_type_search_live method must NOT contain hotkey('ctrl', 'f')."""
        import inspect
        source = inspect.getsource(WhatsAppAutomation._activate_and_type_search_live)
        # Must NOT have ctrl+f for contact search
        assert "hotkey('ctrl', 'f')" not in source
        assert 'hotkey("ctrl", "f")' not in source

    def test_no_ctrl_f_in_mock_send_path(self):
        """The _send_via_ui_automation method must NOT use ^f for mock search."""
        import inspect
        source = inspect.getsource(WhatsAppAutomation._send_via_ui_automation)
        assert '^f' not in source.replace("Ctrl+F", "")  # Allow docstring mentions but not code

    def test_search_method_docstring_mentions_no_ctrl_f(self):
        """The search method docstring should explicitly state it does not use Ctrl+F."""
        doc = WhatsAppAutomation._activate_and_type_search_live.__doc__
        assert doc is not None
        assert "Ctrl+F" in doc or "ctrl" in doc.lower()


# ==============================================================================
# Section 5: Chat Verification Tests
# ==============================================================================

class TestChatVerification:
    """Verifies that chat header checking is correct."""

    def test_correct_header_allowed(self):
        """Correct header matches expected recipient → allowed."""
        ok, reason = verify_active_chat("Suhas Naik", "Suhas Naik")
        assert ok is True

    def test_wrong_header_rejected(self):
        """Wrong header does not match → rejected."""
        ok, reason = verify_active_chat("Suhas Naik", "Rahul Kumar")
        assert ok is False

    def test_substring_match_allowed(self):
        """Substring match is allowed (e.g. 'Suhas' matches 'Suhas Naik')."""
        ok, reason = verify_active_chat("Suhas", "Suhas Naik")
        assert ok is True

    def test_empty_header_rejected(self):
        ok, reason = verify_active_chat("Suhas Naik", "")
        assert ok is False


# ==============================================================================
# Section 6: Contact Resolution Tests
# ==============================================================================

class TestContactResolution:
    """Tests for unique, ambiguous, and not-found contact scenarios."""

    def test_unique_contact_resolves_exactly(self):
        resolver = WhatsAppContactResolver()
        candidates = [
            ContactIdentity(display_name="Suhas Naik", phone_number="+919876543210",
                          phone_verified=True, phone_source="WHATSAPP_SEARCH"),
        ]
        res = resolver.resolve(requested_query="Suhas Naik", candidates=candidates)
        assert res.status == ResolutionStatus.EXACT
        assert res.selected_contact is not None
        assert res.selected_contact.display_name == "Suhas Naik"

    def test_ambiguous_contact_returns_ambiguous(self):
        resolver = WhatsAppContactResolver()
        candidates = [
            ContactIdentity(display_name="Suhas", phone_number="+919876543210",
                          phone_verified=True, phone_source="WHATSAPP_SEARCH"),
            ContactIdentity(display_name="Suhas Naik", phone_number="+919876543211",
                          phone_verified=True, phone_source="WHATSAPP_SEARCH"),
        ]
        res = resolver.resolve(requested_query="Suhas", candidates=candidates)
        assert res.status == ResolutionStatus.AMBIGUOUS

    def test_not_found_returns_not_found(self):
        resolver = WhatsAppContactResolver()
        candidates = [
            ContactIdentity(display_name="Rahul Kumar", phone_number="+919876543210",
                          phone_verified=True, phone_source="WHATSAPP_SEARCH"),
        ]
        res = resolver.resolve(requested_query="Zzzznoone", candidates=candidates)
        assert res.status in (ResolutionStatus.NOT_FOUND, ResolutionStatus.AMBIGUOUS)


# ==============================================================================
# Section 7: Send Verification Tests (Mock UI Tree)
# ==============================================================================

class TestSendVerification:
    """Tests the full mock send workflow including verification."""

    def _build_mock_tree(self, contact_name: str, message_text: str = ""):
        """Build a mock UI tree with search results, header, composer, and send button."""
        search_box = MockUIControl(
            name="Search or start a new chat",
            control_type="EditControl",
        )
        contact_item = MockUIControl(
            name=contact_name,
            control_type="ListItemControl",
            phone_number="+919876543210",
            phone_verified=True,
            phone_source="WHATSAPP_VERIFIED",
        )
        search_results = MockUIControl(
            name="search results",
            control_type="ListControl",
            children=[contact_item],
        )
        header = MockUIControl(
            name=contact_name,
            control_type="HeaderControl",
        )
        composer = MockUIControl(
            name="Type a message",
            control_type="EditControl",
        )
        sent_msg = MockUIControl(
            name=message_text or "hello",
            control_type="TextControl",
        )
        message_list = MockUIControl(
            name="message list",
            control_type="ListControl",
            children=[sent_msg],
        )
        send_button = MockUIControl(
            name="Send",
            control_type="ButtonControl",
        )
        root = MockUIControl(
            name="WhatsApp",
            control_type="WindowControl",
            children=[search_box, search_results, header, composer, message_list, send_button],
        )
        return root

    def test_successful_send_to_unique_contact(self):
        """Full mock workflow: unique contact → send → verified."""
        root = self._build_mock_tree("Suhas Naik", "good night")
        automation = WhatsAppAutomation(root_control=root)
        success, reason, data = automation.send_message(
            contact_name="Suhas Naik",
            message="good night",
            recipient_type="CONTACT",
        )
        assert success is True
        assert data.get("verified") is True or data.get("verification_status") in ("MESSAGE_SEND_VERIFIED", "UNAVAILABLE")

    def test_wrong_conversation_blocks_send(self):
        """Chat header mismatch must block the send."""
        # Build tree where header shows "Rahul" but we're sending to "Suhas"
        search_box = MockUIControl(name="Search or start a new chat", control_type="EditControl")
        contact_item = MockUIControl(name="Rahul", control_type="ListItemControl",
                                     phone_number="+919876543210", phone_verified=True, phone_source="WHATSAPP_VERIFIED")
        search_results = MockUIControl(name="search results", control_type="ListControl", children=[contact_item])
        header = MockUIControl(name="Rahul", control_type="HeaderControl")  # Wrong header!
        composer = MockUIControl(name="Type a message", control_type="EditControl")
        send_btn = MockUIControl(name="Send", control_type="ButtonControl")
        root = MockUIControl(name="WhatsApp", control_type="WindowControl",
                            children=[search_box, search_results, header, composer, send_btn])

        automation = WhatsAppAutomation(root_control=root)
        success, reason, data = automation.send_message(
            contact_name="Suhas Naik",
            message="hello",
            recipient_type="CONTACT",
        )
        # Should fail because header "Rahul" doesn't match "Suhas Naik"
        assert success is False
        assert "MISMATCH" in str(data.get("error", "")) or "NOT_FOUND" in str(data.get("error", ""))


# ==============================================================================
# Section 8: Natural Language Variation Tests
# ==============================================================================

class TestNaturalLanguageVariations:
    """Tests that common WhatsApp command variations parse correctly."""

    @pytest.mark.parametrize("utterance,expected_contact,expected_message", [
        ("send WhatsApp message to harshith saying good night", "harshith", "good night"),
        ("send a WhatsApp message to Rahul saying hello", "rahul", "hello"),
        ("send message to suhas naik saying good night", "suhas naik", "good night"),
        ("message Rahul saying hello", "rahul", "hello"),
        ("tell harshith that good night", "harshith", "good night"),
        ("whatsapp message to Rahul saying hello", "rahul", "hello"),
    ])
    def test_parse_variations(self, utterance, expected_contact, expected_message):
        result = parse_whatsapp_intent(utterance)
        assert result is not None, f"Failed to parse: {utterance}"
        assert result["contact"].lower() == expected_contact.lower()
        assert expected_message.lower() in result["message"].lower()


# ==============================================================================
# Section 9: Group vs Contact Classification
# ==============================================================================

class TestRecipientTypeClassification:
    """Tests that recipient_type is correctly classified in parsed results."""

    def test_contact_classification(self):
        result = parse_whatsapp_intent("send message to Rahul saying hello")
        assert result is not None
        assert result.get("recipient_type") == "CONTACT"

    def test_group_classification(self):
        result = parse_whatsapp_intent("send message to Project Team saying meeting at 5")
        assert result is not None
        assert result.get("recipient_type") == "GROUP"
        assert result.get("is_group") is True


# ==============================================================================
# Section 10: Sequential Navigation and Chat Switching Tests
# ==============================================================================

class TestSequentialChatNavigation:
    """
    Tests sequential chat navigation in the SAME WhatsAppAutomation session:
    1. Suhas Naik -> send
    2. Harshith -> send (switching from Suhas Naik to Harshith)
    3. Suhas Naik -> send (switching from Harshith back to Suhas Naik)
    4. Repeated same-chat send (skipping unnecessary navigation while verifying header)
    5. Navigation failure strictly blocking send
    """

    def _build_multi_contact_mock_tree(self):
        search_box = MockUIControl(
            name="Search or start a new chat",
            control_type="EditControl",
        )
        suhas_item = MockUIControl(
            name="Suhas Naik",
            control_type="ListItemControl",
            phone_number="+919876543210",
            phone_verified=True,
            phone_source="WHATSAPP_VERIFIED",
        )
        harshith_item = MockUIControl(
            name="Harshith",
            control_type="ListItemControl",
            phone_number="+919876543211",
            phone_verified=True,
            phone_source="WHATSAPP_VERIFIED",
        )
        search_results = MockUIControl(
            name="search results",
            control_type="ListControl",
            children=[suhas_item, harshith_item],
        )
        header = MockUIControl(
            name="",
            control_type="HeaderControl",
        )
        composer = MockUIControl(
            name="Type a message",
            control_type="EditControl",
        )
        sent_msg = MockUIControl(
            name="test message",
            control_type="TextControl",
        )
        message_list = MockUIControl(
            name="message list",
            control_type="ListControl",
            children=[sent_msg],
        )
        send_button = MockUIControl(
            name="Send",
            control_type="ButtonControl",
        )
        root = MockUIControl(
            name="WhatsApp",
            control_type="WindowControl",
            children=[search_box, search_results, header, composer, message_list, send_button],
        )
        return root, header, suhas_item, harshith_item

    def test_sequential_navigation_suhas_harshith_suhas(self):
        """
        Acceptance criteria:
        Suhas Naik -> send -> Harshith -> send -> Suhas Naik -> send
        without restarting WhatsApp or resetting the automation instance.
        """
        root, header, suhas_item, harshith_item = self._build_multi_contact_mock_tree()
        automation = WhatsAppAutomation(root_control=root)

        # --- Test 1: Send to Suhas Naik ---
        ok1, reason1, data1 = automation.send_message(
            contact_name="suhas naik",
            message="good night",
            recipient_type="CONTACT",
        )
        assert ok1 is True
        assert header.Name == "Suhas Naik"
        assert suhas_item.clicked is True
        assert data1.get("verified") is True

        # --- Test 2: Immediately switch to Harshith ---
        ok2, reason2, data2 = automation.send_message(
            contact_name="harshith",
            message="good night",
            recipient_type="CONTACT",
        )
        assert ok2 is True
        assert header.Name == "Harshith"
        assert harshith_item.clicked is True
        assert data2.get("verified") is True

        # --- Test 3: Immediately switch back to Suhas Naik ---
        ok3, reason3, data3 = automation.send_message(
            contact_name="suhas naik",
            message="another test",
            recipient_type="CONTACT",
        )
        assert ok3 is True
        assert header.Name == "Suhas Naik"
        assert data3.get("verified") is True

        # --- Test 4: Repeated same-chat send (Suhas Naik -> Suhas Naik) ---
        suhas_item.clicked = False
        ok4, reason4, data4 = automation.send_message(
            contact_name="suhas naik",
            message="test two",
            recipient_type="CONTACT",
        )
        assert ok4 is True
        assert header.Name == "Suhas Naik"
        # Unnecessary navigation was skipped because already in correct verified chat
        assert suhas_item.clicked is False
        assert data4.get("verified") is True

    def test_navigation_failure_blocks_send(self):
        """
        If resolved candidate navigation fails to update the active conversation header,
        send must be BLOCKED with CHAT_HEADER_MISMATCH.
        """
        root, header, suhas_item, harshith_item = self._build_multi_contact_mock_tree()
        # Header starts on Suhas Naik
        header.Name = "Suhas Naik"
        header.CurrentName = "Suhas Naik"
        header.CachedName = "Suhas Naik"

        automation = WhatsAppAutomation(root_control=root)

        # Patch _navigate_to_candidate_mock to simulate navigation failure (header stays Suhas Naik)
        with patch.object(
            automation,
            "_navigate_to_candidate_mock",
            return_value=(False, "Suhas Naik")
        ):
            ok, reason, data = automation.send_message(
                contact_name="harshith",
                message="hello",
                recipient_type="CONTACT",
            )
            assert ok is False
            assert data.get("error") == "CHAT_HEADER_MISMATCH"
            assert data.get("verification_status") == "CHAT_NOT_VERIFIED"
            assert "did not match requested recipient" in data.get("verification_reason", "")

    def test_live_navigation_methods_fallback_chain(self):
        """
        Verifies the live navigation method chain:
        UIA InvokePattern -> SelectionItemPattern -> LegacyIAccessible -> Geometry Click -> SetFocus+Enter
        """
        automation = WhatsAppAutomation()
        mock_hwnd = 12345

        # 1. Test InvokePattern success
        mock_el = MagicMock()
        mock_pat = MagicMock()
        mock_inv = MagicMock()
        mock_pat.QueryInterface.return_value = mock_inv
        mock_el.GetCurrentPattern.return_value = mock_pat

        target_identity = ContactIdentity(display_name="Harshith", normalized_name="harshith")

        with patch("execution.drivers.whatsapp.driver.focus_window_deterministic"), \
             patch.object(automation, "_get_active_chat_title_live", return_value="Harshith"):
            automation._uia_client = MagicMock()
            automation._uia_client.UIA_InvokePatternId = 10000
            ok, header = automation._navigate_to_candidate_live(
                hwnd=mock_hwnd,
                cand_target=mock_el,
                selected_identity=target_identity,
                contact_name="harshith"
            )
            assert ok is True
            assert header == "Harshith"
            mock_inv.Invoke.assert_called_once()

        # 2. Test SelectionItemPattern fallback when InvokePattern fails
        mock_el2 = MagicMock()
        mock_pat2 = MagicMock()
        mock_sel = MagicMock()
        mock_pat2.QueryInterface.return_value = mock_sel

        def get_pattern_side_effect(pat_id):
            if pat_id == automation._uia_client.UIA_InvokePatternId:
                return None  # InvokePattern unavailable
            if pat_id == automation._uia_client.UIA_SelectionItemPatternId:
                return mock_pat2
            return None

        mock_el2.GetCurrentPattern.side_effect = get_pattern_side_effect

        with patch("execution.drivers.whatsapp.driver.focus_window_deterministic"), \
             patch.object(automation, "_get_active_chat_title_live", return_value="Harshith"):
            automation._uia_client.UIA_SelectionItemPatternId = 10002
            ok2, header2 = automation._navigate_to_candidate_live(
                hwnd=mock_hwnd,
                cand_target=mock_el2,
                selected_identity=target_identity,
                contact_name="harshith"
            )
            assert ok2 is True
            assert header2 == "Harshith"
            mock_sel.Select.assert_called_once()
