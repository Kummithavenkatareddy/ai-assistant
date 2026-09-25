"""
End-to-End Integration Test: Path F — Confirmation Lifecycle.
Verifies:
- WhatsApp message sending task enters WAITING_FOR_CONFIRMATION
- Task CANNOT execute before explicit user confirmation
- User approving ("yes") resumes execution through ToolCallingLayer to completion
- User rejecting ("no") cancels the task without execution
- Ambiguous contact resolution halts execution: no automatic guessing, no bypass
"""

import json
import time
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledWhatsAppTool
from models.resource_manager.requests import ModelRole


def test_confirmation_lifecycle_approved():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Register controlled WhatsApp tool that enforces CONFIRMATION_REQUIRED
        wa_tool = ControlledWhatsAppTool("whatsapp.send_message", simulate_ambiguity_for=["ambiguous_user"])
        runtime.tool_registry.register(wa_tool, overwrite=True)

        plan_json = {
            "plan_id": "plan_wa_confirm",
            "goal": "Send message to Priya",
            "explanation": "Dangerous operation requires confirmation",
            "tasks": [
                {
                    "task_id": "wa_task_1",
                    "goal": "Send WhatsApp message to Priya",
                    "tool_name": "whatsapp.send_message",
                    "tool_args": {"contact_name": "Priya", "message": "I will be home in 10 minutes"},
                    "dependencies": [],
                    "priority": 50,
                    "confirmation_required": True,
                    "permission_level": "CONFIRMATION_REQUIRED",
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        # 1. Submit command requesting message send
        turn1 = runtime.submit_user_input("Send Priya a message saying I will be home in 10 minutes")

        # Invariant: Must halt at CONFIRMATION_REQUIRED
        assert turn1.status == "CONFIRMATION_REQUIRED"
        assert turn1.requires_confirmation
        assert turn1.pending_confirmation is not None
        assert "requires your confirmation" in turn1.response_text

        # INVARIANT: Tool was NOT executed yet
        assert len(wa_tool.sent_messages) == 0

        # 2. User confirms action: "yes"
        turn2 = runtime.confirm(approved=True, session_id=turn1.session_id)

        # Invariant: Resumed and completed
        assert turn2.status == "SUCCESS"
        assert "Confirmed. Proceeding with action" in turn2.response_text or "completed successfully" in turn2.response_text

        # INVARIANT: Now tool was executed exactly once
        assert len(wa_tool.sent_messages) == 1
        msg = wa_tool.sent_messages[0]
        assert msg["contact_name"] == "Priya"
        assert msg["message"] == "I will be home in 10 minutes"
    finally:
        runtime.shutdown()


def test_confirmation_lifecycle_rejected():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        wa_tool = ControlledWhatsAppTool("whatsapp.send_message")
        runtime.tool_registry.register(wa_tool, overwrite=True)

        plan_json = {
            "plan_id": "plan_wa_reject",
            "goal": "Send message to Priya",
            "explanation": "Dangerous operation requires confirmation",
            "tasks": [
                {
                    "task_id": "wa_task_2",
                    "goal": "Send WhatsApp message to Priya",
                    "tool_name": "whatsapp.send_message",
                    "tool_args": {"contact_name": "Priya", "message": "Important secret message"},
                    "dependencies": [],
                    "priority": 50,
                    "confirmation_required": True,
                    "permission_level": "CONFIRMATION_REQUIRED",
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        # 1. Submit turn
        turn1 = runtime.submit_user_input("Send Priya a message with my secret")
        assert turn1.status == "CONFIRMATION_REQUIRED"
        assert len(wa_tool.sent_messages) == 0

        # 2. User rejects: "no"
        turn2 = runtime.confirm(approved=False, session_id=turn1.session_id)

        assert turn2.status == "CANCELLED"
        assert "cancelled" in turn2.response_text.lower()

        # INVARIANT: No send operation ever occurred
        assert len(wa_tool.sent_messages) == 0
    finally:
        runtime.shutdown()


def test_ambiguous_contact_cannot_be_auto_selected():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        wa_tool = ControlledWhatsAppTool("whatsapp.send_message", simulate_ambiguity_for=["rahul"])
        runtime.tool_registry.register(wa_tool, overwrite=True)

        plan_json = {
            "plan_id": "plan_wa_ambig",
            "goal": "Send message to Rahul",
            "explanation": "Ambiguous contact name",
            "tasks": [
                {
                    "task_id": "wa_task_3",
                    "goal": "Send WhatsApp to Rahul",
                    "tool_name": "whatsapp.send_message",
                    "tool_args": {"contact_name": "Rahul", "message": "Hey"},
                    "dependencies": [],
                    "priority": 50,
                    "confirmation_required": True,
                    "permission_level": "CONFIRMATION_REQUIRED",
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        # 1. Submit turn
        turn1 = runtime.submit_user_input("Send Rahul a message saying Hey")
        assert turn1.status == "CONFIRMATION_REQUIRED"

        # 2. User confirms
        turn2 = runtime.confirm(approved=True, session_id=turn1.session_id)

        # Invariant: Execution failed due to AmbiguousContactError; NO MESSAGE SENT
        assert len(wa_tool.sent_messages) == 0
    finally:
        runtime.shutdown()
