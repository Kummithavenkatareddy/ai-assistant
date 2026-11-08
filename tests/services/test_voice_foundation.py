"""
Unit and integration tests for Voice Runtime Foundation Hardening (R1).
"""

import time
import pytest
from unittest.mock import MagicMock, patch
import numpy as np

from services.audio.audio_input_runtime import AudioInputRuntime
from services.audio.audio_input import AudioInput
from services.wakeword.engine import SamWakeWordEngine
from services.voice.conversation_session import (
    ConversationSession,
    ConversationSessionState,
    get_conversation_session,
)
from pipelines.voice.intentional_speech_gate import IntentionalSpeechGate, SpeechDecision
from contracts.execution_identity import ExecutionIdentity
from core.events import emit_event
from core.unified_input_pipeline import get_unified_pipeline
from core.task_scheduler import get_task_scheduler
from core.event_bus import get_event_bus


class TestAudioInputRuntimeExclusivity:
    """Verify single physical microphone owner in AudioInputRuntime."""

    def test_audio_input_delegates_to_runtime(self):
        """Verify AudioInput registers as consumer on AudioInputRuntime."""
        audio_in = AudioInput()
        with patch.object(audio_in, "initialize", return_value=MagicMock(name="Default Mic")):
            with patch("services.audio.audio_input_runtime.get_audio_input_runtime") as mock_get_air:
                mock_runtime = MagicMock()
                mock_runtime.is_streaming.return_value = True
                mock_get_air.return_value = mock_runtime

                dummy_cb = MagicMock()
                audio_in.start(frame_callback=dummy_cb)

                mock_runtime.add_consumer.assert_called_with("AudioInput", dummy_cb)
                assert audio_in.is_active() is True

                audio_in.stop()
                mock_runtime.remove_consumer.assert_called_with("AudioInput")
                assert audio_in.is_active() is False

    def test_wakeword_engine_consumes_from_runtime_when_running(self):
        """Verify SamWakeWordEngine consumes from AudioInputRuntime when streaming."""
        with patch("services.audio.audio_utils.AudioDeviceManager.get_input_device") as mock_dev:
            mock_dev.return_value = MagicMock(device_index=0, samplerate=16000, channels=1)
            engine = SamWakeWordEngine()

            with patch("services.audio.audio_input_runtime.get_audio_input_runtime") as mock_get_air:
                mock_runtime = MagicMock()
                mock_runtime.is_streaming.return_value = True
                
                # Mock consumer registration that receives a frame then wakes
                def add_cons(name, callback):
                    dummy_chunk = np.zeros(1280, dtype=np.float32)
                    callback(dummy_chunk, 0.5)

                mock_runtime.add_consumer.side_effect = add_cons
                mock_get_air.return_value = mock_runtime

                with patch.object(engine, "process_audio", return_value="hey sam"):
                    detected = engine.wait_for_wake_word()
                    assert detected == "hey sam"
                    mock_runtime.remove_consumer.assert_called_with("SamWakeWordEngineQueue")


class TestConversationSessionLifecycle:
    """Verify Session, Turn, Request identity and state machine."""

    def test_session_identity_and_turn_lifecycle(self):
        """Verify session ID, turn ID, and request ID follow ExecutionIdentity."""
        session = ConversationSession()
        assert session.session_id.startswith("sess_")
        assert session.state == ConversationSessionState.IDLE

        # Start session and activate on wake detection
        with patch("services.audio.audio_input_runtime.get_audio_input_runtime") as mock_get_air:
            mock_runtime = MagicMock()
            mock_get_air.return_value = mock_runtime
            session.start()
            assert session.state == ConversationSessionState.IDLE

            # Activate -> ACTIVATING -> ACTIVE_LISTENING
            with patch("services.voice.speak.speak"):
                session.activate()
            assert session.state == ConversationSessionState.ACTIVE_LISTENING

            # State transitions
            session._set_state(ConversationSessionState.PROCESSING)
            assert session.state == ConversationSessionState.PROCESSING

            # TTS started -> SPEAKING
            session._on_tts_started("TTS_STARTED", {})
            assert session.state == ConversationSessionState.SPEAKING

            # TTS completed -> WAITING_FOR_USER
            session._on_tts_completed("TTS_COMPLETED", {})
            assert session.state == ConversationSessionState.WAITING_FOR_USER

            session.stop()
            assert session.state == ConversationSessionState.IDLE

    def test_stale_task_completion_protection(self):
        """Verify stale task completions from previous requests are ignored."""
        session = ConversationSession()
        session._set_state(ConversationSessionState.PROCESSING)
        session._active_request_id = "req_current_123"

        with patch("services.tts_service.get_tts_service") as mock_tts:
            mock_inst = MagicMock()
            mock_inst.is_speaking_or_queued.return_value = False
            mock_tts.return_value = mock_inst

            # Stale task event with old request_id
            session._on_task_finished("TASK_COMPLETED", {"request_id": "req_old_999"})
            # Should NOT transition out of processing because request_id is mismatched
            assert session.state == ConversationSessionState.PROCESSING

            # Matching task event
            session._on_task_finished("TASK_COMPLETED", {"request_id": "req_current_123"})
            assert session.state == ConversationSessionState.WAITING_FOR_USER


class TestIntentionalSpeechGate:
    """Verify IntentionalSpeechGate correctly accepts/rejects input."""

    def test_gate_accepts_valid_command_in_session(self):
        gate = IntentionalSpeechGate()
        res = gate.evaluate(
            transcript="open spotify and play songs",
            conversation_state="ACTIVE_LISTENING",
            turn_count=1,
        )
        assert res.accepted is True
        assert res.decision == SpeechDecision.ACCEPT

    def test_gate_rejects_empty_or_low_quality(self):
        gate = IntentionalSpeechGate()
        res = gate.evaluate(
            transcript="",
            conversation_state="IDLE",
            turn_count=0,
        )
        assert res.accepted is False
        assert res.decision == SpeechDecision.DISCARD


class TestMicStateIndependence:
    """Verify mic OFF state is cleanly separated from task execution."""

    def test_text_command_executes_when_mic_is_off(self):
        pipeline = get_unified_pipeline()
        req_id = pipeline.submit(source="TEXT", text="open chrome")
        assert req_id is not None

        scheduler = get_task_scheduler()
        assert scheduler is not None


class TestAgentObservabilityAndUIBridge:
    """Verify agent state events are emitted and received by event bus subscribers."""

    def test_agent_state_event_emission_and_ui_controller(self):
        events_received = []

        def on_agent_state(ev, data):
            payload = data.get("data") if isinstance(data, dict) and "data" in data else data
            events_received.append((payload.get("role"), payload))

        bus = get_event_bus()
        bus.subscribe("AGENT_STATE", on_agent_state)

        emit_event("AGENT_STATE", {
            "role": "COORDINATOR",
            "status": "EVALUATING",
            "task": "open spotify",
            "request_id": "req_test_123",
        })

        assert len(events_received) == 1
        assert events_received[0][0] == "COORDINATOR"
        assert events_received[0][1]["status"] == "EVALUATING"
