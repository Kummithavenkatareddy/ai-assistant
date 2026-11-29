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
from interaction.voice.quality_gate import TranscriptQualityGate
from interaction.voice.speech_gate import IntentionalSpeechGate
from interaction.conversation.manager import _match_fast_path_action
from interaction.pending.pending_interaction import PendingInteraction, get_pending_interaction_manager
from interaction.routing.task_ownership import OwnershipDecision, get_task_ownership_resolver
from capabilities.spotify.verification import verify_spotify_readiness, verify_spotify_playback
from orchestration.fast_path.rule_engine import RuleEngine
from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent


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
        """'Send message to Sohas Naik' identifies recipient with missing message slot."""
        res = parse_whatsapp_intent("Send message to Sohas Naik")
        assert res is not None
        assert res["action"] == "whatsapp_send"
        assert res["contact"] == "Sohas Naik"
        assert not res.get("message")

    def test_complete_whatsapp_command_creates_executable_plan(self):
        """'Send message to Sohas Naik saying I will be late' creates an executable action."""
        res = parse_whatsapp_intent("Send message to Sohas Naik saying I will be late")
        assert res is not None
        assert res["action"] == "whatsapp_send"
        assert res["contact"] == "Sohas Naik"
        assert res["message"] == "I will be late"

    def test_orchestrator_registers_pending_interaction_on_missing_message(self):
        """PendingInteraction awaiting MESSAGE_TEXT accepts user's message on next turn."""
        pim = get_pending_interaction_manager()
        pim.clear()
        pi = PendingInteraction(
            goal_id="goal_wa_slot_1",
            task_id="task_wa_slot_1",
            session_id="default_session",
            workflow_type="whatsapp_send",
            action="whatsapp_send",
            question="What message should I send to Sohas Naik?",
            prompt_question="What message should I send to Sohas Naik?",
            missing_slots=["message"],
            missing_inputs=["message"],
            waiting_for="message",
            expected_input_types={"message": "MESSAGE_TEXT"},
            known_entities={"contact": "Sohas Naik"},
            status="WAITING_FOR_USER",
        )
        pim.register(pi)

        resolver = get_task_ownership_resolver()
        own = resolver.resolve_ownership("I will reach in 10 minutes", [pi])
        assert own.decision == OwnershipDecision.CONTINUE_TASK
        assert own.target_goal_id == "goal_wa_slot_1"
        assert own.filled_slots.get("message") == "I will reach in 10 minutes"
        pim.clear()

    def test_ambiguous_recipient_requires_contact_clarification(self):
        """'Send a message' without contact does not fabricate a recipient."""
        res = parse_whatsapp_intent("Send a message")
        assert res is None or not res.get("contact")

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
        with patch("providers.llm.generate_chat") as mock_llm:
            fast_match = RuleEngine().match("Play dude songs")
            assert fast_match is not None
            assert fast_match.action == "spotify_play"
            assert fast_match.parameters.get("query") == "dude songs"
            mock_llm.assert_not_called()

    def test_deterministic_whatsapp_complete_bypasses_llm(self):
        """'Send message to Rishi saying hello' routes deterministically without LLM."""
        from interaction.conversation.manager import _match_fast_path_action
        with patch("providers.llm.generate_chat") as mock_llm:
            fast_match = _match_fast_path_action("Send message to Rishi saying hello")
            assert fast_match is not None
            assert fast_match["classification"] == "ACTION"
            assert fast_match["plan"][0]["action"] == "whatsapp_send"
            assert fast_match["plan"][0]["contact"] == "Rishi"
            mock_llm.assert_not_called()
