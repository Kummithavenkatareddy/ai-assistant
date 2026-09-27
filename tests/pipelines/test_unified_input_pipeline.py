"""
Unit tests for core/unified_input_pipeline.py and pipelines/voice/intentional_speech_gate.py.
"""

from unittest.mock import MagicMock, patch
from core.unified_input_pipeline import get_unified_pipeline
from pipelines.voice.intentional_speech_gate import IntentionalSpeechGate


def test_intentional_speech_gate_empty_rejection():
    """Verify IntentionalSpeechGate rejects empty transcripts."""
    gate = IntentionalSpeechGate()
    assert gate.evaluate("").accepted is False
    assert gate.evaluate("   ").accepted is False


def test_intentional_speech_gate_valid_command():
    """Verify IntentionalSpeechGate accepts valid commands with explicit addressing or active session."""
    gate = IntentionalSpeechGate()
    # Explicit addressing accepts from IDLE
    res_address = gate.evaluate("Hey Sam, open spotify and play jazz", conversation_state="IDLE")
    assert res_address.accepted is True

    # Active conversation session accepts without prefix
    res_active = gate.evaluate("open spotify and play jazz", conversation_state="ACTIVE_LISTENING")
    assert res_active.accepted is True


def test_unified_input_pipeline_text_submit():
    """Verify UnifiedInputPipeline generates request_id and enqueues task."""
    pipeline = get_unified_pipeline()
    req_id = pipeline.submit(source="TEXT", text="hello sam")
    assert req_id is not None
    assert req_id.startswith("req_")
