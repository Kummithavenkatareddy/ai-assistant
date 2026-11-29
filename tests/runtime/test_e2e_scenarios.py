"""
End-to-end scenario validation tests for the canonical assistant architecture.
"""

from unittest.mock import patch

from orchestration.orchestrator import get_orchestrator
from interaction.input_pipeline import get_unified_pipeline


def test_e2e_deterministic_command_flow():
    """Verify end-to-end deterministic command acceptance and task recognition."""
    pipeline = get_unified_pipeline()
    req_id = pipeline.submit("TEXT", "open chrome")
    assert req_id.startswith("req_")

    orch = get_orchestrator()
    is_cmd, reason, _ = orch.is_new_command("open chrome")
    assert is_cmd is True
    assert reason


def test_e2e_conversational_chat_flow():
    """Verify end-to-end conversational message routing through UnifiedInputPipeline."""
    pipeline = get_unified_pipeline()
    with patch("providers.llm.gateway.generate_chat", return_value={"text": "Hello!"}) as mock_chat, \
         patch("interaction.voice.speak.speak"):
        req_id = pipeline.submit("TEXT", "hello sam")
        assert req_id is not None
        assert mock_chat.called
