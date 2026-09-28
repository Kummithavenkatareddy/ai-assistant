"""
Dedicated verification test suite for Sam Runtime Hardening.
Validates:
1. STT: Hallucination filtering (subtitle artifacts), latency instrumentation, active session isolation.
2. WhatsApp: Missing message slot gating (WAITING_FOR_USER), seamless resumption, strict executor validation.
3. Spotify: Deterministic readiness stages, already-open focus, failure stage reporting.
4. LLM Bypass: Deterministic workflows never invoke LLM reasoning.
"""

import pytest
import time
import numpy as np
from unittest.mock import patch, MagicMock

from providers.stt.faster_whisper import FasterWhisperSTT, TranscriptionStatus, TranscriptionResult
from pipelines.voice.quality_gate import TranscriptQualityGate
from pipelines.voice.intentional_speech_gate import IntentionalSpeechGate
from core.fast_router import fast_classify_intent
from core.orchestrator import get_orchestrator, OrchestrationDecisionType, ExecutionRoute
from core.executive_agent import get_executive_agent, Goal, GoalStatus
from execution.verification.spotify import verify_spotify_readiness, verify_spotify_playback


# ===========================================================================
# 1. STT Hardening Tests
# ===========================================================================
class TestSTTHardening:
    @pytest.fixture(autouse=True)
    def setup_stt(self):
        self.stt = FasterWhisperSTT(model_size="large-v3", device="cpu", compute_type="int8")

    def test_genuine_short_command_accepted(self):
        """Genuine short command is accepted with HIGH/MEDIUM confidence."""
        with patch.object(self.stt, "_model") as mock_model:
            mock_seg = MagicMock()
            mock_seg.text = "open spotify"
            mock_seg.avg_logprob = -0.15
            mock_seg.no_speech_prob = 0.01
            mock_seg.compression_ratio = 1.0
            mock_seg.start = 0.0
            mock_seg.end = 1.2

            mock_info = MagicMock()
            mock_info.language = "en"
            mock_model.transcribe.return_value = ([mock_seg], mock_info)
            self.stt._is_loaded = True

            audio = np.ones(16000 * 2, dtype=np.float32) * 0.1
            res = self.stt.transcribe(audio)
            assert res.is_valid is True
            assert res.text == "open spotify"
            assert res.status == TranscriptionStatus.VALID_TRANSCRIPT
            assert res.latency_sec >= 0

    def test_silence_rejected(self):
        """Silence is rejected with NO_SPEECH status."""
        with patch.object(self.stt, "_model") as mock_model:
            mock_seg = MagicMock()
            mock_seg.text = ""
            mock_seg.avg_logprob = -1.5
            mock_seg.no_speech_prob = 0.95
            mock_seg.compression_ratio = 0.5
            mock_seg.start = 0.0
            mock_seg.end = 1.0

            mock_info = MagicMock()
            mock_info.language = "en"
            mock_model.transcribe.return_value = ([mock_seg], mock_info)
            self.stt._is_loaded = True

            audio = np.zeros(16000, dtype=np.float32)
            res = self.stt.transcribe(audio)
            assert res.is_valid is False
            assert res.status == TranscriptionStatus.NO_SPEECH

    def test_suspicious_subtitle_hallucination_rejected(self):
        """Subtitle artifacts like 'Thank you for watching.' are rejected as hallucinations."""
        with patch.object(self.stt, "_model") as mock_model:
            mock_seg = MagicMock()
            mock_seg.text = "Thank you for watching."
            mock_seg.avg_logprob = -0.8
            mock_seg.no_speech_prob = 0.52
            mock_seg.compression_ratio = 1.2
            mock_seg.start = 0.0
            mock_seg.end = 1.5

            mock_info = MagicMock()
            mock_info.language = "en"
            mock_model.transcribe.return_value = ([mock_seg], mock_info)
            self.stt._is_loaded = True

            audio = np.ones(16000, dtype=np.float32) * 0.02
            res = self.stt.transcribe(audio)
            assert res.is_valid is False
            assert res.status == TranscriptionStatus.HALLUCINATION_FILTERED

    def test_active_session_alone_does_not_force_acceptance(self):
        """Active session alone gives 0.40 weight, requiring real speech evidence to reach 0.65 threshold."""
        gate = IntentionalSpeechGate()
        # Session is active, but speech has low energy, no wake word, no command words
        decision = gate.evaluate(
            transcript="hmm yeah",
            conversation_state="ACTIVE_LISTENING",
            turn_count=1
        )
        assert decision.accepted is False
        assert decision.score < 0.65

# ===========================================================================
# 2. WhatsApp Missing Slot Hardening Tests
# ===========================================================================
class TestWhatsAppSlotHardening:
    def test_recipient_without_message_enters_clarification_needed(self):
        """'Send message to Sohas Naik' returns clarification_needed without creating an executable send."""
        res = fast_classify_intent("Send message to Sohas Naik")
        assert res["intent_type"] == "clarification_needed"
        assert res["missing_slots"] == ["message"]
        assert res["known_entities"]["contact"] == "Sohas Naik"
        assert "What message should I send to Sohas Naik?" in res["question"]
        assert len(res["plan"]) == 0

    def test_complete_whatsapp_command_creates_executable_plan(self):
        """'Send message to Sohas Naik saying I will be late' creates an executable action."""
        res = fast_classify_intent("Send message to Sohas Naik saying I will be late")
        assert res["intent_type"] == "whatsapp_send"
        assert len(res["plan"]) == 1
        assert res["plan"][0]["contact"] == "Sohas Naik"
        assert res["plan"][0]["message"] == "I will be late"

    def test_orchestrator_registers_pending_interaction_on_missing_message(self):
        """Orchestrator emits CLARIFICATION_REQUIRED and registers PendingInteraction."""
        orch = get_orchestrator()
        dec = orch.process_turn("Send message to Sohas Naik", source="VOICE")
        assert dec.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
        assert dec.intent_type == "clarification_needed"
        assert dec.deterministic_response == "What message should I send to Sohas Naik?"
        assert dec.target_goal_id is not None

        # Next user turn providing the message resumes the same goal
        dec2 = orch.process_turn("I will reach in 10 minutes", source="VOICE")
        assert dec2.decision_type == OrchestrationDecisionType.CONTINUE_TASK
        assert dec2.target_goal_id == dec.target_goal_id
        assert dec2.filled_slots.get("message") == "I will reach in 10 minutes"

    def test_ambiguous_recipient_requires_contact_clarification(self):
        """'Send a message' without contact requires contact clarification."""
        res = fast_classify_intent("Send a message")
        assert res["intent_type"] == "clarification_needed"
        assert "contact" in res["missing_slots"]

# ===========================================================================
# 3. Spotify Readiness Verification Hardening Tests
# ===========================================================================
class TestSpotifyReadinessHardening:
    def test_spotify_readiness_distinguishes_stages(self):
        """verify_spotify_readiness accurately reports failure stage when window is absent."""
        with patch("win32gui.EnumWindows") as mock_enum:
            mock_enum.side_effect = lambda cb, lparam: True
            with patch("psutil.process_iter", return_value=[]):
                is_ready, stage, hwnd = verify_spotify_readiness(timeout=0.5)
                assert is_ready is False
                assert stage == "FAILED_NOT_STARTED"

    def test_spotify_readiness_detects_hung_window(self):
        """Hung window (IsHungAppWindow=True) is not accepted as ready."""
        with patch("psutil.process_iter") as mock_ps, \
             patch("win32gui.EnumWindows") as mock_enum, \
             patch("win32gui.IsWindowVisible", return_value=True), \
             patch("win32gui.GetClassName", return_value="SpotifyMainWindow"), \
             patch("win32gui.GetWindowText", return_value="Spotify Premium"), \
             patch("win32process.GetWindowThreadProcessId", return_value=(0, 9999)), \
             patch("ctypes.windll.user32.IsHungAppWindow", return_value=1, create=True), \
             patch("win32gui.IsIconic", return_value=False):

            mock_proc = MagicMock()
            mock_proc.info = {'pid': 9999, 'name': 'spotify.exe'}
            mock_ps.return_value = [mock_proc]

            def enum_side_effect(cb, _):
                cb(10101, 0)
                return True
            mock_enum.side_effect = enum_side_effect

            is_ready, stage, hwnd = verify_spotify_readiness(timeout=0.5)
            assert is_ready is False
            assert "FAILED" in stage

    def test_spotify_readiness_accepts_responsive_window(self):
        """Responsive Spotify window with valid dimensions reaches READY."""
        with patch("psutil.process_iter") as mock_ps, \
             patch("win32gui.EnumWindows") as mock_enum, \
             patch("win32gui.IsWindowVisible", return_value=True), \
             patch("win32gui.GetClassName", return_value="SpotifyMainWindow"), \
             patch("win32gui.GetWindowText", return_value="The Beatles - Let It Be"), \
             patch("win32process.GetWindowThreadProcessId", return_value=(0, 9999)), \
             patch("ctypes.windll.user32.IsHungAppWindow", return_value=0, create=True), \
             patch("win32gui.IsIconic", return_value=False), \
             patch("win32gui.GetWindowRect", return_value=(100, 100, 900, 700)), \
             patch("win32gui.GetForegroundWindow", return_value=10101):

            mock_proc = MagicMock()
            mock_proc.info = {'pid': 9999, 'name': 'spotify.exe'}
            mock_ps.return_value = [mock_proc]

            def enum_side_effect(cb, _):
                cb(10101, 0)
                return True
            mock_enum.side_effect = enum_side_effect

            is_ready, stage, hwnd = verify_spotify_readiness(timeout=1.0)
            assert is_ready is True
            assert stage == "READY"
            assert hwnd == 10101


# ===========================================================================
# 4. Deterministic LLM Bypass Tests
# ===========================================================================
class TestLLMBypass:
    def test_deterministic_spotify_command_bypasses_llm(self):
        """'Play dude songs' routes deterministically without calling LLM."""
        from core.conversation_manager import _match_fast_path_action
        with patch("providers.llm.generate_chat") as mock_llm:
            fast_match = _match_fast_path_action("Play dude songs")
            assert fast_match is not None
            assert fast_match["classification"] == "ACTION"
            assert any(step.get("action") in ("open_app", "spotify_search", "spotify_play") for step in fast_match["plan"])
            mock_llm.assert_not_called()

    def test_deterministic_whatsapp_complete_bypasses_llm(self):
        """'Send message to Rishi saying hello' routes deterministically without LLM."""
        from core.conversation_manager import _match_fast_path_action
        with patch("providers.llm.generate_chat") as mock_llm:
            fast_match = _match_fast_path_action("Send message to Rishi saying hello")
            assert fast_match is not None
            assert fast_match["classification"] == "ACTION"
            assert fast_match["plan"][0]["action"] == "whatsapp_send"
            assert fast_match["plan"][0]["contact"] == "Rishi"
            mock_llm.assert_not_called()
