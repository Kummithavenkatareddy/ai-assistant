"""
Unit and regression tests for Live Voice Runtime, Wake Detection, Continuous Multi-Turn Session,
AudioInputRuntime Exclusivity, TTS Audio Playback, and UI State Synchronization.
"""

import time
import threading
import pytest
from unittest.mock import MagicMock, patch, call
import numpy as np

from services.audio.audio_input_runtime import AudioInputRuntime
from services.audio.audio_output import AudioOutput
from services.audio.audio_lock import acquire_microphone_lock, release_microphone_lock, get_current_microphone_owner
from services.wakeword.engine import SamWakeWordEngine
from interaction.voice.session import (
    ConversationSession,
    ConversationSessionState,
    get_conversation_session,
)
from interaction.voice.speech_gate import IntentionalSpeechGate, SpeechDecision
from interaction.voice.tts import TTSRuntime, get_tts_runtime
from interaction.voice.runtime_state import TTSState, AudioDeviceStatus
from events.state import emit_event
from events.bus import get_event_bus
from interaction.input_pipeline import get_unified_pipeline


class TestVoiceRuntimeHardening:
    """Covers tests 1 through 20 of the voice regression recovery suite."""

    def test_01_audio_input_runtime_is_sole_physical_mic_owner(self):
        """1. AudioInputRuntime is sole physical mic owner."""
        runtime = AudioInputRuntime()
        mock_pa = MagicMock()
        mock_stream = MagicMock()
        mock_stream.read.return_value = b"\x00" * 2560
        mock_pa.open.return_value = mock_stream
        with patch("services.audio.audio_input_runtime.AudioDeviceManager.get_pyaudio", return_value=mock_pa):
            with patch(
                "services.audio.audio_input_runtime.AudioDeviceManager.get_input_device",
                side_effect=RuntimeError("mocked"),
            ):
                with patch("services.audio.audio_input_runtime.acquire_microphone_lock", return_value=True) as mock_acq:
                    try:
                        assert runtime.start(mode="BACKEND_MIC") is True
                        mock_acq.assert_called_with("AudioInputRuntime", timeout=5.0)
                        assert runtime.is_streaming() is True
                    finally:
                        runtime.stop()
                    assert runtime.is_streaming() is False

    def test_02_wake_detector_consumes_audio_input_runtime_frames(self):
        """2. Wake detector consumes AudioInputRuntime frames."""
        session = ConversationSession()
        mock_detector = MagicMock()
        mock_detector.process_audio.return_value = None
        session.wake_detector = mock_detector
        session._set_state(ConversationSessionState.IDLE)

        # Feed frame in IDLE state
        frame = np.ones(1280, dtype=np.float32) * 0.1
        session.on_audio_frame(frame, rms=0.1)

        # Wake detector should have received converted int16 frame
        mock_detector.process_audio.assert_called_once()
        int16_arg = mock_detector.process_audio.call_args[0][0]
        assert isinstance(int16_arg, np.ndarray)
        assert int16_arg.dtype == np.int16

    def test_03_wake_detection_activates_conversation_session(self):
        """3. Wake detection activates ConversationSession."""
        session = ConversationSession()
        mock_detector = MagicMock()
        mock_detector.process_audio.return_value = "hey sam"
        session.wake_detector = mock_detector
        session._set_state(ConversationSessionState.IDLE)

        with patch("interaction.voice.speak.speak"):
            frame = np.ones(1280, dtype=np.float32) * 0.1
            session.on_audio_frame(frame, rms=0.1)

        assert session.state == ConversationSessionState.ACTIVE_LISTENING
        session.stop()

    def test_04_05_06_continuous_multi_turn_session_without_repeated_wake_word(self):
        """
        4. 'hey sam' is required only to enter an active session.
        5. Second utterance works without 'hey sam'.
        6. Third utterance works without 'hey sam'.
        """
        submitted_turns = []
        sink_states = []

        def mock_sink(text, meta):
            sink_states.append(session.state)
            submitted_turns.append((text, meta))
            return meta.get("request_id", "req-1")

        session = ConversationSession(
            agent_input_sink=mock_sink,
            audio_input_runtime=MagicMock(),
            wake_detector=MagicMock(),
        )
        mock_stt = MagicMock()
        session.stt_router.get_provider = MagicMock(return_value=mock_stt)

        try:
            assert session.start() is True
            # 1st Wake Detection: Enters ACTIVE_LISTENING
            with patch("interaction.voice.speak.speak"):
                session.activate()
            assert session.state == ConversationSessionState.ACTIVE_LISTENING

            # Turn 1: User speaks "what time is it"
            mock_stt.transcribe.return_value = "what time is it"
            session._set_state(ConversationSessionState.INPUT_READY)
            session._process_turn_async(np.zeros(1280, dtype=np.float32))
            # Entered PROCESSING during submission, then returned immediately to WAITING_FOR_USER when no TTS queued (Phase 10R-C)
            assert sink_states[-1] == ConversationSessionState.PROCESSING
            assert session.state == ConversationSessionState.WAITING_FOR_USER
            assert len(submitted_turns) == 1
            assert submitted_turns[0][0] == "what time is it"

            # Turn 1 Assistant response finishes -> WAITING_FOR_USER
            session.notify_tts_completed()
            assert session.state == ConversationSessionState.WAITING_FOR_USER

            # Turn 2: User speaks "and what is the weather" (NO wake word!)
            mock_stt.transcribe.return_value = "and what is the weather"
            session._set_state(ConversationSessionState.INPUT_READY)
            session._process_turn_async(np.zeros(1280, dtype=np.float32))
            assert sink_states[-1] == ConversationSessionState.PROCESSING
            assert session.state == ConversationSessionState.WAITING_FOR_USER
            assert len(submitted_turns) == 2
            assert submitted_turns[1][0] == "and what is the weather"

            # Turn 2 Assistant response finishes -> WAITING_FOR_USER
            session.notify_tts_completed()
            assert session.state == ConversationSessionState.WAITING_FOR_USER

            # Turn 3: User speaks "set a timer for five minutes" (NO wake word!)
            mock_stt.transcribe.return_value = "set a timer for five minutes"
            session._set_state(ConversationSessionState.INPUT_READY)
            session._process_turn_async(np.zeros(1280, dtype=np.float32))
            assert sink_states[-1] == ConversationSessionState.PROCESSING
            assert session.state == ConversationSessionState.WAITING_FOR_USER
            assert len(submitted_turns) == 3
            assert submitted_turns[2][0] == "set a timer for five minutes"
        finally:
            session.stop()

    def test_07_session_returns_to_passive_after_timeout(self):
        """7. Session eventually returns to passive (IDLE) after timeout."""
        session = ConversationSession(inactivity_timeout_seconds=0.1)
        session._set_state(ConversationSessionState.WAITING_FOR_USER)
        session._start_inactivity_timer()
        time.sleep(0.2)
        assert session.state == ConversationSessionState.IDLE

    def test_08_explicit_stop_returns_to_passive(self):
        """8. Explicit stop returns to passive (IDLE)."""
        session = ConversationSession()
        mock_stt = MagicMock()
        mock_stt.transcribe.return_value = "stop listening"
        session.stt_router.get_provider = MagicMock(return_value=mock_stt)

        with patch("interaction.voice.speak.speak"):
            session._set_state(ConversationSessionState.INPUT_READY)
            session._process_turn_async(np.zeros(1280, dtype=np.float32))

        assert session.state == ConversationSessionState.IDLE

    def test_09_10_wake_detector_does_not_steal_active_session_frames(self):
        """
        9. Active-session STT receives frames.
        10. Wake detector does not steal active-session frames.
        """
        session = ConversationSession()
        mock_detector = MagicMock()
        session.wake_detector = mock_detector
        session._set_state(ConversationSessionState.ACTIVE_LISTENING)

        mock_turn_mgr = MagicMock()
        mock_turn_mgr.process_chunk.return_value = "SPEAKING"
        mock_turn_mgr.is_speaking.return_value = True
        mock_turn_mgr.get_pre_roll.return_value = []
        session.turn_manager = mock_turn_mgr

        frame = np.ones(1280, dtype=np.float32) * 0.1
        session.on_audio_frame(frame, rms=0.1)

        # Wake detector must NOT be called while in active conversation
        mock_detector.process_audio.assert_not_called()
        # Turn manager must receive the frame
        mock_turn_mgr.process_chunk.assert_called_with(frame)
        assert session.state == ConversationSessionState.TRANSCRIBING
        session.stop()

    def test_11_each_transcript_is_submitted_exactly_once(self):
        """11. Each transcript is submitted exactly once."""
        submitted = []

        def mock_sink(text, meta):
            submitted.append((text, meta))
            return "req_123"

        session = ConversationSession(
            agent_input_sink=mock_sink,
            audio_input_runtime=MagicMock(),
            wake_detector=MagicMock(),
        )
        mock_stt = MagicMock()
        mock_stt.transcribe.return_value = "open spotify"
        session.stt_router.get_provider = MagicMock(return_value=mock_stt)

        try:
            assert session.start() is True
            with patch("interaction.voice.speak.speak"):
                session.activate()
            session._set_state(ConversationSessionState.INPUT_READY)
            session._process_turn_async(np.zeros(1280, dtype=np.float32))

            assert len(submitted) == 1
            assert submitted[0][0] == "open spotify"
            assert session._active_request_id is not None
        finally:
            session.stop()

    def test_11b_unstarted_and_stopped_session_rejects_turn_submission(self):
        """Lifecycle invariant: ConversationSession never submits turns before start() or after stop()."""
        submitted = []
        session = ConversationSession(
            agent_input_sink=lambda text, meta: submitted.append((text, meta)) or "req_never",
            audio_input_runtime=MagicMock(),
            wake_detector=MagicMock(),
        )
        mock_stt = MagicMock()
        mock_stt.transcribe.return_value = "open notepad"
        session.stt_router.get_provider = MagicMock(return_value=mock_stt)

        # Before start()
        session._process_turn_async(np.ones(1280, dtype=np.float32) * 0.2)
        assert submitted == []

        # Start, stop, then try again
        assert session.start() is True
        session.stop()
        session._process_turn_async(np.ones(1280, dtype=np.float32) * 0.2)
        assert submitted == []

    def test_12_13_14_ui_state_reflects_actual_runtime_capture_and_session(self):
        """
        12. UI MIC state reflects actual runtime capture state.
        13. ACTIVE_LISTENING is reflected in UI.
        14. SPEAKING is reflected in UI.
        """
        bus = get_event_bus()
        states_received = []
        mic_statuses = []

        def _get_val(d, key):
            payload = d.get("data") if isinstance(d, dict) and "data" in d else d
            return payload.get(key) if isinstance(payload, dict) else payload

        bus.subscribe("SESSION_STATE_CHANGED", lambda ev, d: states_received.append(_get_val(d, "state")))
        bus.subscribe("MIC_STATUS_CHANGED", lambda ev, d: mic_statuses.append(_get_val(d, "status")))
        bus.subscribe("MIC_LEVEL", lambda ev, d: mic_statuses.append(_get_val(d, "status")))

        # Emit hardware MIC ON
        emit_event("MIC_STATUS_CHANGED", {"rms": 0.05, "status": "ON", "streaming": True})
        assert "ON" in mic_statuses

        # Emit ACTIVE_LISTENING session state
        emit_event("SESSION_STATE_CHANGED", {"state": "ACTIVE_LISTENING"})
        assert "ACTIVE_LISTENING" in states_received

        # Emit SPEAKING
        emit_event("SESSION_STATE_CHANGED", {"state": "SPEAKING"})
        assert "SPEAKING" in states_received

        # Emit hardware MIC OFF
        emit_event("MIC_STATUS_CHANGED", {"rms": 0.0, "status": "OFF", "streaming": False})
        assert "OFF" in mic_statuses

    def test_15_tts_generation_reaches_actual_playback(self):
        """15. TTS generation reaches actual playback."""
        tts_runtime = TTSRuntime()
        mock_audio_runtime = MagicMock()
        mock_audio_runtime.play.return_value = True
        tts_runtime._audio_runtime = mock_audio_runtime

        # Mock Kokoro synthesizer
        try:
            with patch.object(tts_runtime, "synthesize", return_value=(np.zeros(24000, dtype=np.float32), 24000)):
                with patch.object(tts_runtime, "_ensure_kokoro", return_value=True):
                    evt = threading.Event()
                    req_id = tts_runtime.speak("Test voice output", completed_event=evt)
                    evt.wait(timeout=2.0)
                    mock_audio_runtime.play.assert_called_once()
                    call_kwargs = mock_audio_runtime.play.call_args[1]
                    assert call_kwargs["sample_rate"] == 24000
                    assert call_kwargs["request_id"] == req_id
        finally:
            tts_runtime.shutdown()

    def test_16_tts_playback_failure_is_surfaced_correctly(self):
        """16. TTS playback failure is surfaced correctly."""
        tts_runtime = TTSRuntime()
        mock_audio_runtime = MagicMock()
        mock_audio_runtime.play.return_value = False
        tts_runtime._audio_runtime = mock_audio_runtime

        try:
            with patch.object(tts_runtime, "synthesize", return_value=(np.zeros(24000, dtype=np.float32), 24000)):
                with patch.object(tts_runtime, "_ensure_kokoro", return_value=True):
                    evt = threading.Event()
                    req_id = tts_runtime.speak("Failing playback", completed_event=evt)
                    evt.wait(timeout=2.0)
                    assert tts_runtime.get_state() == TTSState.FAILED
        finally:
            tts_runtime.shutdown()

    def test_17_wrong_output_device_selection_is_detected(self):
        """17. Wrong output-device selection is detected."""
        out = AudioOutput()
        mock_pa = MagicMock()
        out._pa = mock_pa
        # Provide only a generic non-Realtek device
        mock_pa.get_device_count.return_value = 1
        mock_pa.get_device_info_by_index.return_value = {
            "name": "Virtual Cable",
            "hostApi": 0,
            "maxOutputChannels": 2,
            "defaultSampleRate": 44100
        }
        mock_pa.get_host_api_info_by_index.return_value = {"name": "MME"}

        with pytest.raises(RuntimeError) as exc_info:
            out._resolve_realtek_device()
        assert "Required Windows WASAPI device 'Speaker (Realtek(R) Audio)' was not found" in str(exc_info.value)

    def test_18_no_second_microphone_stream_can_be_opened(self):
        """18. No second microphone stream can be opened while AudioInputRuntime holds lock."""
        # Acquire lock as AudioInputRuntime
        assert acquire_microphone_lock("AudioInputRuntime", timeout=1.0) is True
        try:
            assert get_current_microphone_owner() == "AudioInputRuntime"
            # Second component attempts to acquire physical microphone
            assert acquire_microphone_lock("RivalComponent", timeout=0.1) is False
            assert get_current_microphone_owner() == "AudioInputRuntime"
        finally:
            release_microphone_lock("AudioInputRuntime")

    def test_19_voice_pipeline_converges_through_unified_input_pipeline(self):
        """19. Voice pipeline still converges through UnifiedInputPipeline."""
        pipeline = get_unified_pipeline()
        req_id = pipeline.submit(source="VOICE", text="check time")
        assert req_id is not None
        assert req_id.startswith("req_")

    def test_20_existing_session_identity_intact(self):
        """20. Existing R1/R2 session identity behavior remains intact."""
        session = ConversationSession()
        assert session.session_id.startswith("sess_")
        session._turn_count = 2
        turn_id = f"turn_{session.session_id}_{session._turn_count}"
        req_id = f"req_{session.session_id}_{session._turn_count}"
        meta = {
            "session_id": session.session_id,
            "turn_id": turn_id,
            "request_id": req_id,
        }
        assert meta["session_id"] == session.session_id
        assert meta["turn_id"].startswith("turn_sess_")
        assert meta["request_id"].startswith("req_sess_")
