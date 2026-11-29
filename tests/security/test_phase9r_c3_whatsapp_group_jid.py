"""
Phase 9R-C3 WhatsApp group_jid trust boundary tests.

Verifies that:
- Caller-supplied group_jid string in parameters triggers CONFIRMATION_REQUIRED.
- Resolved identity with group_jid / is_group=True triggers CONFIRMATION_REQUIRED
  in PermissionManager._evaluate_risk and WhatsAppSendMessageTool.evaluate_dynamic_risk.
- The hardened evaluate_dynamic_risk reads from the canonically resolved object
  (_resolved_identity / pre_resolved_identity), not just raw caller params.

All tests run offline (TESTING=1, no live WhatsApp/network/hardware).
"""

import os
import pytest

os.environ.setdefault("TESTING", "1")


class _FakeIdentity:
    """Minimal duck-type resolved identity matching ResolvedWhatsAppRecipient attributes."""

    def __init__(
        self,
        group_jid: str = "",
        is_group: bool = False,
        phone: str = "+10000000000",
        display_name: str = "Alice",
        status: str = "RESOLVED",
        source: str = "contacts_db",
    ) -> None:
        self.phone = phone
        self.display_name = display_name
        self.name = display_name
        self.group_jid = group_jid or None
        self.is_group = is_group
        self.status = status
        self.source = source
        self.recipient_type = "GROUP" if is_group else "INDIVIDUAL"


def test_permission_manager_caller_group_jid_triggers_confirmation():
    """PermissionManager must flag caller-supplied group_jid even if is_group is False."""
    from security.permission_manager import PermissionManager, RiskLevel

    pm = PermissionManager()
    result = pm._evaluate_risk(
        "whatsapp_send",
        {"group_jid": "group-123@g.us", "contact": "Alice", "is_group": False},
    )
    risk_level = result.risk if hasattr(result, "risk") else result
    assert risk_level == RiskLevel.CONFIRMATION_REQUIRED, (
        f"Expected CONFIRMATION_REQUIRED for group_jid param, got {risk_level}"
    )


def test_permission_manager_resolved_group_jid_overrides_is_group_false():
    """PermissionManager must flag resolved_identity.group_jid even when caller omits it."""
    from security.permission_manager import PermissionManager, RiskLevel

    pm = PermissionManager()
    resolved = _FakeIdentity(group_jid="group-resolved@g.us", is_group=False, display_name="Alice")
    result = pm._evaluate_risk(
        "whatsapp_send",
        {"contact": "Alice", "_resolved_identity": resolved},
    )
    risk_level = result.risk if hasattr(result, "risk") else result
    assert risk_level == RiskLevel.CONFIRMATION_REQUIRED, (
        f"Expected CONFIRMATION_REQUIRED for resolved group_jid, got {risk_level}"
    )


def test_permission_manager_individual_contact_no_group_jid():
    """PermissionManager must allow verified individual contact without DANGEROUS escalation."""
    from security.permission_manager import PermissionManager, RiskLevel

    pm = PermissionManager()
    resolved = _FakeIdentity(group_jid="", is_group=False, display_name="Alice")
    result = pm._evaluate_risk(
        "whatsapp_send",
        {"contact": "Alice", "message": "hello", "_resolved_identity": resolved},
    )
    risk_level = result.risk if hasattr(result, "risk") else result
    assert risk_level == RiskLevel.SAFE, (
        f"Verified individual contact without group_jid should be SAFE, got {risk_level}"
    )


def test_whatsapp_evaluate_dynamic_risk_resolved_group_object():
    """evaluate_dynamic_risk must flag is_group=True or group_jid on resolved identity."""
    from contracts.schemas import PermissionLevel
    from capabilities.whatsapp.tools import WhatsAppSendMessageTool

    tool = WhatsAppSendMessageTool()
    resolved_by_jid = _FakeIdentity(group_jid="grp-abc@g.us", is_group=False, display_name="Alice")
    resolved_by_flag = _FakeIdentity(group_jid="", is_group=True, display_name="Alice")

    assert tool.evaluate_dynamic_risk(
        {"contact": "Alice", "message": "hi", "_resolved_identity": resolved_by_jid}
    ) == PermissionLevel.CONFIRMATION_REQUIRED
    assert tool.evaluate_dynamic_risk(
        {"contact": "Alice", "message": "hi", "pre_resolved_identity": resolved_by_flag}
    ) == PermissionLevel.CONFIRMATION_REQUIRED


def test_whatsapp_evaluate_dynamic_risk_caller_group_jid_param():
    """evaluate_dynamic_risk must flag caller-supplied group_jid param."""
    from contracts.schemas import PermissionLevel
    from capabilities.whatsapp.tools import WhatsAppSendMessageTool

    tool = WhatsAppSendMessageTool()
    assert tool.evaluate_dynamic_risk(
        {"group_jid": "grp-xyz@g.us", "contact": "Alice", "message": "msg"}
    ) == PermissionLevel.CONFIRMATION_REQUIRED
