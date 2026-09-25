"""
Unit tests for Sam V2 ActionResult contract and backward compatibility.
"""

import pytest
from core.results.action_result import (
    ActionResult,
    ExecutionStatus,
    VerificationStatus,
)


def test_action_result_dict_backward_compatibility():
    """
    ActionResult must behave as a dict for legacy code expecting dict access.
    """
    res = ActionResult(
        success=True,
        action="open_browser",
        message="Browser launched successfully",
        data={"url": "https://google.com"},
    )

    # Subscript access
    assert res["success"] is True
    assert res["action"] == "open_browser"
    assert res["message"] == "Browser launched successfully"
    assert res["data"]["url"] == "https://google.com"

    # Attribute access
    assert res.success is True
    assert res.action == "open_browser"

    # In/keys
    assert "success" in res
    assert "message" in res


def test_action_result_execution_success():
    res = ActionResult.execution_success(
        action="whatsapp.send_message",
        message="Message sent to Alice",
        data={"message_id": "wa_123"},
        task_id="task_wa_01",
        tool_name="whatsapp.send_message",
    )
    assert res.success is True
    assert res.execution_status == ExecutionStatus.SUCCESS
    assert res.task_id == "task_wa_01"
    assert res.tool_name == "whatsapp.send_message"


def test_action_result_execution_failure():
    res = ActionResult.execution_failure(
        action="terminal.execute",
        message="Command not found",
        error_type="FileNotFoundError",
        task_id="task_term_01",
    )
    assert res.success is False
    assert res.execution_status == ExecutionStatus.FAILURE
    assert res.error_type == "FileNotFoundError"


def test_verification_unavailable_is_not_execution_failure():
    """
    CRITICAL CONTRACT:
    Verification unavailable MUST NOT automatically mean execution failure.
    """
    res = ActionResult.execution_success(
        action="press_key",
        message="Key pressed",
    )
    res.verification_status = VerificationStatus.UNAVAILABLE

    assert res.success is True
    assert res.execution_status == ExecutionStatus.SUCCESS
    assert res.verification_status == VerificationStatus.UNAVAILABLE
    assert not res.verified


def test_action_result_verification_failure():
    res = ActionResult.execution_success(
        action="whatsapp.send_message",
        message="Send button clicked",
    )
    res.mark_verification_failure("Outgoing message tick not visible after 5s")

    assert res.execution_status == ExecutionStatus.SUCCESS  # Execution was dispatched
    assert res.verification_status == VerificationStatus.FAILED
    assert res.verified is False
    assert "Outgoing message tick not visible" in res.verification_details.get("reason", "")
