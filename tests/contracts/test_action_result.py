"""
Unit tests for contracts/action_result.py.
"""

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus


def test_action_result_serialization():
    """Verify dictionary serialization and attribute access."""
    result = ActionResult(
        success=True,
        action="launch_app",
        message="Launched Notepad",
        data={"pid": 1234},
        duration_ms=45.2,
        verified=True,
        verification_status=VerificationStatus.VERIFIED
    )
    assert result.success is True
    assert result.action == "launch_app"
    assert result.duration_ms == 45.2
    assert result.verified is True
    assert result.data == {"pid": 1234}
    assert result["action"] == "launch_app"


def test_action_result_confirmation_pending():
    """Verify confirmation pending state representation."""
    res = ActionResult(
        success=False,
        action="whatsapp_send",
        message="Which John did you mean: John Doe or John Smith?",
        data={"options": ["John Doe", "John Smith"]},
        execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION
    )
    assert res.success is False
    assert res.execution_status == ExecutionStatus.WAITING_FOR_CONFIRMATION
    assert "Which John" in res.message
    assert res.data["options"] == ["John Doe", "John Smith"]


def test_action_result_verification_failure():
    """Verify verification failure representation."""
    res = ActionResult(
        success=False,
        action="click_button",
        message="Button was not visible on screen after click",
        verification_status=VerificationStatus.FAILED,
        execution_status=ExecutionStatus.FAILED
    )
    assert res.success is False
    assert res.execution_status == ExecutionStatus.FAILED
    assert res.verification_status == VerificationStatus.FAILED
