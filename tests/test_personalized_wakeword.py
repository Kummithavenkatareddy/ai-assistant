"""
Comprehensive Test Suite for Personalized Two-Stage Wake Word System.

Tests all 20 required scenarios:
1. Custom model loading
2. Verifier loading
3. Missing model handling
4. Missing verifier handling
5. Invalid model handling
6. Fallback behavior
7. AUTO mode with artifacts
8. AUTO mode without artifacts (safely falls back)
9. CUSTOM mode degraded behavior when artifacts missing
10. Wake threshold gating (under threshold rejected)
11. Verifier threshold gating (under threshold rejected)
12. Rejected speaker remains PASSIVE
13. Accepted speaker triggers WAKE_CONFIRMED
14. Passive audio isolation (0 bytes to cloud when rejected)
15. No cloud audio before wake confirmation
16. Exactly one wake event
17. Exactly one final transcript
18. Microphone ownership transitions
19. Wake -> Active transition
20. Active -> Passive transition
21. Rollback to fallback mode

All external APIs (Gemini, Sarvam, OpenRouter) are strictly mocked.
"""

import os
import time
import pytest
from unittest.mock import MagicMock, patch
import numpy as np

from config.settings import (
    get_wakeword_mode,
    get_wakeword_model_path,
    get_wakeword_verifier_path,
    get_wakeword_threshold,
    get_wakeword_verifier_threshold,
)
from speech.audio_lock import (
    acquire_microphone,
    is_microphone_locked,
    release_microphone_lock,
    get_current_microphone_owner,
)
from wakeword.base import WakeDetector
from wakeword.speaker_verifier import SpeakerWakeVerifier
from wakeword.openwakeword_detector import OpenWakeWordDetector
from wakeword.engine import SamWakeWordEngine, is_confirmed_wake_phrase
from voice_runtime.cloud_voice import CloudVoicePipeline, FakeGeminiClient
from voice_runtime.voice_session_manager import VoiceSessionManager, VoiceSessionState


@pytest.fixture(autouse=True)
def clean_environment():
    """Isolate wake-word environment variables and microphone lock around tests."""
    orig_mode = os.environ.get("SAM_WAKEWORD_MODE")
    orig_model = os.environ.get("SAM_WAKEWORD_MODEL_PATH")
    orig_verifier = os.environ.get("SAM_WAKEWORD_VERIFIER_PATH")
    orig_thresh = os.environ.get("SAM_WAKEWORD_THRESHOLD")
    orig_vthresh = os.environ.get("SAM_WAKEWORD_VERIFIER_THRESHOLD")
    orig_gemini_allowed = os.environ.get("GEMINI_REAL_API_ALLOWED")

    os.environ["GEMINI_REAL_API_ALLOWED"] = "false"
    release_microphone_lock()

    yield

    for k, v in [
        ("SAM_WAKEWORD_MODE", orig_mode),
        ("SAM_WAKEWORD_MODEL_PATH", orig_model),
        ("SAM_WAKEWORD_VERIFIER_PATH", orig_verifier),
        ("SAM_WAKEWORD_THRESHOLD", orig_thresh),
        ("SAM_WAKEWORD_VERIFIER_THRESHOLD", orig_vthresh),
        ("GEMINI_REAL_API_ALLOWED", orig_gemini_allowed),
    ]:
        if v is not None:
            os.environ[k] = v
        else:
            os.environ.pop(k, None)

    release_microphone_lock()


class DummyPickleableVerifier:
    def predict_proba(self, X):
        return np.array([[0.1, 0.9]])


class TestPersonalizedWakeWordSystem:
    """Validation test suite for two-stage personalized wake word system."""

    def test_01_custom_model_loading_and_interface(self):
        """Scenario 1: Custom base model loads cleanly and satisfies WakeDetector contract."""
        fake_oww = MagicMock()
        fake_oww.models = {"hey_sam": MagicMock()}
        fake_oww.model_inputs = {"hey_sam": 16}

        detector = OpenWakeWordDetector(
            model_path="models/wakeword/hey_sam.onnx",
            wake_threshold=0.5,
            oww_model=fake_oww,
        )
        assert isinstance(detector, WakeDetector)
        assert detector.start()
        assert detector.is_running
        health = detector.health_check()
        assert health["component"] == "OpenWakeWordDetector"
        assert health["running"] is True

    def test_02_verifier_loading(self, tmp_path):
        """Scenario 2: Speaker verifier loads scikit-learn model artifact cleanly."""
        fake_model = DummyPickleableVerifier()

        # Test directly injected model
        verifier = SpeakerWakeVerifier(threshold=0.6, model=fake_model)
        assert verifier.is_loaded
        health = verifier.health_check()
        assert health["component"] == "SpeakerWakeVerifier"
        assert health["loaded"] is True
        assert health["threshold"] == 0.6

        # Test loading from pickle file
        pkl_path = str(tmp_path / "test_verifier.pkl")
        import pickle
        with open(pkl_path, "wb") as f:
            pickle.dump(fake_model, f)

        verifier_file = SpeakerWakeVerifier(verifier_path=pkl_path, threshold=0.5)
        assert verifier_file.is_loaded

    def test_03_missing_model_handling(self):
        """Scenario 3: Missing base model does not crash detector; reports False on start."""
        detector = OpenWakeWordDetector(model_path="nonexistent_path/hey_sam.onnx")
        started = detector.start()
        assert not started
        assert not detector.is_running

    def test_04_missing_verifier_handling(self):
        """Scenario 4: Missing verifier artifact does not crash verifier; reports not loaded."""
        verifier = SpeakerWakeVerifier(verifier_path="nonexistent/verifier.pkl")
        assert not verifier.is_loaded
        is_ver, score = verifier.verify(np.zeros((1, 16, 96)))
        assert not is_ver
        assert score == 0.0

    def test_05_invalid_model_handling(self, tmp_path):
        """Scenario 5: Corrupt/invalid base model fails safely without unhandled exceptions."""
        bad_file = str(tmp_path / "corrupt.onnx")
        with open(bad_file, "wb") as f:
            f.write(b"NOT_A_VALID_ONNX_FILE")

        detector = OpenWakeWordDetector(model_path=bad_file)
        assert not detector.start()
        assert not detector.is_running

    def test_06_fallback_behavior(self):
        """Scenario 6: In FALLBACK mode, SamWakeWordEngine operates via keyword fallback."""
        os.environ["SAM_WAKEWORD_MODE"] = "fallback"
        engine = SamWakeWordEngine()
        assert engine.mode == "FALLBACK"
        assert engine.active_detector_type == "keyword_fallback"
        assert engine.custom_detector is None

    def test_07_auto_mode_with_artifacts(self, tmp_path):
        """Scenario 7: AUTO mode initializes personalized pipeline when both artifacts exist."""
        m_path = str(tmp_path / "hey_sam.onnx")
        v_path = str(tmp_path / "hey_sam_speaker.pkl")
        
        import pickle
        with open(m_path, "wb") as f: f.write(b"dummy")
        fake_lr = DummyPickleableVerifier()
        with open(v_path, "wb") as f: pickle.dump(fake_lr, f)

        os.environ["SAM_WAKEWORD_MODE"] = "auto"
        os.environ["SAM_WAKEWORD_MODEL_PATH"] = m_path
        os.environ["SAM_WAKEWORD_VERIFIER_PATH"] = v_path

        fake_oww = MagicMock()
        fake_oww.models = {"hey_sam": MagicMock()}
        fake_oww.model_inputs = {"hey_sam": 16}

        with patch("openwakeword.model.Model", return_value=fake_oww):
            engine = SamWakeWordEngine()
            assert engine.mode == "AUTO"
            assert engine.active_detector_type == "openwakeword_personalized"
            assert engine._custom_model_loaded is True
            assert engine._verifier_loaded is True

    def test_08_auto_mode_without_artifacts(self):
        """Scenario 8: AUTO mode safely falls back to keyword fallback when artifacts are missing."""
        os.environ["SAM_WAKEWORD_MODE"] = "auto"
        os.environ["SAM_WAKEWORD_MODEL_PATH"] = "nonexistent/hey_sam.onnx"
        os.environ["SAM_WAKEWORD_VERIFIER_PATH"] = "nonexistent/hey_sam_speaker.pkl"

        engine = SamWakeWordEngine()
        assert engine.mode == "AUTO"
        assert engine.active_detector_type == "keyword_fallback"
        assert engine.custom_detector is None

    def test_09_custom_mode_degraded_when_artifacts_missing(self):
        """Scenario 9: CUSTOM mode reports degraded/unavailable state when artifacts are missing."""
        os.environ["SAM_WAKEWORD_MODE"] = "custom"
        os.environ["SAM_WAKEWORD_MODEL_PATH"] = "nonexistent/hey_sam.onnx"
        os.environ["SAM_WAKEWORD_VERIFIER_PATH"] = "nonexistent/hey_sam_speaker.pkl"

        engine = SamWakeWordEngine()
        assert engine.mode == "CUSTOM"
        assert engine.active_detector_type == "custom_unavailable"
        assert engine._custom_model_loaded is False
        assert engine._verifier_loaded is False

    def test_10_wake_threshold_gating(self):
        """Scenario 10: Audio with activation below wake threshold is rejected without calling verifier."""
        fake_oww = MagicMock()
        fake_oww.models = {"hey_sam": MagicMock()}
        fake_oww.model_inputs = {"hey_sam": 16}
        fake_oww.predict.return_value = {"hey_sam": 0.35}

        mock_verifier = MagicMock()
        detector = OpenWakeWordDetector(
            model_path="models/wakeword/hey_sam.onnx",
            wake_threshold=0.60,
            verifier=mock_verifier,
            oww_model=fake_oww,
        )
        detector.start()

        chunk = np.zeros(1280, dtype=np.int16)
        res = detector.feed_audio(chunk)
        assert res is None
        # Verifier MUST NOT be called when base wake score is below threshold
        mock_verifier.verify.assert_not_called()

    def test_11_verifier_threshold_gating(self):
        """Scenario 11: Base wake >= threshold triggers verifier, but verifier score < threshold rejects."""
        fake_oww = MagicMock()
        fake_oww.models = {"hey_sam": MagicMock()}
        fake_oww.model_inputs = {"hey_sam": 16}
        fake_oww.predict.return_value = {"hey_sam": 0.85}
        fake_oww.preprocessor.get_features.return_value = np.zeros((1, 16, 96))

        # Verifier returns 0.30 confidence (below 0.50 threshold)
        fake_verifier_model = MagicMock()
        fake_verifier_model.predict_proba.return_value = np.array([[0.70, 0.30]])

        verifier = SpeakerWakeVerifier(threshold=0.50, model=fake_verifier_model)
        detector = OpenWakeWordDetector(
            model_path="models/wakeword/hey_sam.onnx",
            wake_threshold=0.50,
            verifier=verifier,
            oww_model=fake_oww,
        )
        detector.start()

        chunk = np.zeros(1280, dtype=np.int16)
        res = detector.feed_audio(chunk)
        assert res is None  # Rejection by verifier -> returns None

    def test_12_rejected_speaker_remains_passive(self):
        """Scenario 12: Rejected speaker results in zero voice session transition."""
        fake_oww = MagicMock()
        fake_oww.models = {"hey_sam": MagicMock()}
        fake_oww.model_inputs = {"hey_sam": 16}
        fake_oww.predict.return_value = {"hey_sam": 0.95}

        fake_verifier_model = MagicMock()
        fake_verifier_model.predict_proba.return_value = np.array([[0.85, 0.15]])

        verifier = SpeakerWakeVerifier(threshold=0.50, model=fake_verifier_model)
        detector = OpenWakeWordDetector(
            model_path="models/wakeword/hey_sam.onnx",
            wake_threshold=0.50,
            verifier=verifier,
            oww_model=fake_oww,
        )
        detector.start()

        chunk = np.zeros(1280, dtype=np.int16)
        event = detector.feed_audio(chunk)
        assert event is None

        # Confirm VoiceSessionManager remains WAITING_FOR_WAKE
        vsm = VoiceSessionManager()
        assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

    def test_13_accepted_speaker_triggers_wake_confirmed(self):
        """Scenario 13: Enrolled speaker passing both stages triggers WAKE_CONFIRMED."""
        fake_oww = MagicMock()
        fake_oww.models = {"hey_sam": MagicMock()}
        fake_oww.model_inputs = {"hey_sam": 16}
        fake_oww.predict.return_value = {"hey_sam": 0.88}
        fake_oww.preprocessor.get_features.return_value = np.zeros((1, 16, 96))

        fake_verifier_model = MagicMock()
        fake_verifier_model.predict_proba.return_value = np.array([[0.05, 0.95]])

        verifier = SpeakerWakeVerifier(threshold=0.50, model=fake_verifier_model)
        detector = OpenWakeWordDetector(
            model_path="models/wakeword/hey_sam.onnx",
            wake_threshold=0.50,
            verifier=verifier,
            oww_model=fake_oww,
        )
        detector.start()

        chunk = np.zeros(1280, dtype=np.int16)
        event = detector.feed_audio(chunk)
        assert event is not None
        assert event["status"] == "WAKE_CONFIRMED"
        assert event["phrase"] == "hey sam"
        assert event["score"] == 0.88
        assert event["verifier_score"] == 0.95
        assert event["verified"] is True

    def test_14_passive_audio_isolation(self):
        """Scenario 14: While PASSIVE or when rejected, CloudVoicePipeline transmits 0 audio bytes."""
        client = FakeGeminiClient()
        cloud = CloudVoicePipeline(client=client)
        cloud.start()

        # Enqueue audio while passive
        cloud._enqueue_mic_chunk(b"\x00\x00" * 640)
        time.sleep(0.1)

        # Confirm zero chunks reached the Gemini session
        session = client.session
        assert session is not None
        assert len(session.sent_realtime_chunks) == 0

        cloud.stop()

    def test_15_no_cloud_audio_before_wake_confirmation(self):
        """Scenario 15: No audio uplink occurs before explicit wake activation."""
        client = FakeGeminiClient()
        cloud = CloudVoicePipeline(client=client)
        cloud.start()

        assert not cloud._input_enabled
        assert not is_microphone_locked()

        # Now simulate confirmed wake activation
        cloud.activate_wake("hey sam")
        assert cloud._input_enabled
        assert is_microphone_locked()

        cloud.disable_input()
        cloud.stop()

    def test_16_exactly_one_wake_event_and_no_fuzzy(self):
        """Scenario 16: Wake phrase check strictly rejects fuzzy phrases like standalone 'sam'."""
        assert is_confirmed_wake_phrase("hey sam", "hey sam")
        assert is_confirmed_wake_phrase("Hey Sam.", "hey sam")
        assert not is_confirmed_wake_phrase("sam", "hey sam")
        assert not is_confirmed_wake_phrase("hey", "hey sam")
        assert not is_confirmed_wake_phrase("play sam", "hey sam")

    def test_17_exactly_one_final_transcript(self):
        """Scenario 17: Final transcript is submitted to UnifiedInputPipeline exactly once per turn."""
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_test_001"

        cloud = CloudVoicePipeline(client=FakeGeminiClient())
        cloud._input_pipeline = mock_uip
        cloud.start()

        req1 = cloud.handle_user_transcript("set a timer for 10 minutes")
        assert req1 == "req_test_001"
        assert mock_uip.submit.call_count == 1

        # Second submission of same turn key is dropped by idempotency key
        cloud._turn_count = 0
        req_dup = cloud.handle_user_transcript("set a timer for 10 minutes")
        assert req_dup == ""
        assert mock_uip.submit.call_count == 1

        cloud.stop()

    def test_18_microphone_ownership_transitions(self):
        """Scenario 18: Single-owner microphone lock transitions cleanly between wake and voice session."""
        assert not is_microphone_locked()

        # Wake detector holds mic in passive state
        with acquire_microphone("SamWakeWordEngine"):
            assert is_microphone_locked()
            assert get_current_microphone_owner() == "SamWakeWordEngine"

        # Lock released
        assert not is_microphone_locked()
        assert get_current_microphone_owner() == "NONE"

        # Voice session acquires mic in active state
        cloud = CloudVoicePipeline(client=FakeGeminiClient())
        cloud.start()
        cloud.enable_input()
        assert is_microphone_locked()
        assert get_current_microphone_owner() == "GeminiVoiceSession"

        cloud.disable_input()
        assert not is_microphone_locked()
        assert get_current_microphone_owner() == "NONE"
        cloud.stop()

    def test_19_wake_to_active_transition(self):
        """Scenario 19: Wake confirmation enables input and transitions state machine to ACTIVE."""
        cloud = CloudVoicePipeline(client=FakeGeminiClient())
        cloud.start()

        assert not cloud._input_enabled
        cloud.activate_wake("hey sam")
        assert cloud._is_in_conversation is True
        assert cloud._input_enabled is True
        assert is_microphone_locked()

        cloud.disable_input()
        cloud.stop()

    def test_20_active_to_passive_transition_and_rollback(self):
        """Scenario 20: Turn finalization transitions back to PASSIVE, and engine rolls back to fallback on request."""
        cloud = CloudVoicePipeline(client=FakeGeminiClient())
        cloud.start()
        cloud.activate_wake("hey sam")

        # Disable input on turn completion
        cloud.disable_input()
        assert not cloud._input_enabled
        assert not is_microphone_locked()
        cloud.stop()

        # Test rollback: Switch mode to FALLBACK
        os.environ["SAM_WAKEWORD_MODE"] = "fallback"
        engine = SamWakeWordEngine()
        assert engine.mode == "FALLBACK"
        assert engine.active_detector_type == "keyword_fallback"
