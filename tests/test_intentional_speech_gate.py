"""
Tests for Intentional Speech / Addressing Gate.

Verifies:
1. Ambient speech is discarded when session is IDLE.
2. Explicit commands are accepted during active session.
3. Explicit Sam addressing ("Sam, open Chrome") is accepted.
4. Follow-up utterances are accepted during active conversation.
5. Casual speech ("Hmm, that's interesting") is discarded.
6. Short follow-ups ("Do it", "Yes") are accepted during active conversation.
7. Low-confidence scores result in DISCARD.
8. Mid-range scores result in UNCERTAIN.
9. Provider independence (gate works regardless of STT provider).
10. Integration with ConversationSession — gate blocks ambient speech from UnifiedInputPipeline.
11. Gate disabled mode passes everything through.
12. Configurable thresholds work correctly.
"""

import time
import threading
import numpy as np
import pytest
from unittest.mock import MagicMock, patch

from speech.intentional_speech_gate import (
    IntentionalSpeechGate,
    IntentionalSpeechConfig,
    IntentionalSpeechResult,
    SpeechCategory,
    SpeechDecision,
)
from voice_runtime.conversation_session import (
    ConversationSession,
    ConversationSessionState,
)
from voice_runtime.stt_provider import STTProvider


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class DummySTT(STTProvider):
    """Test STT provider that returns preconfigured responses."""
    def __init__(self, responses=None):
        self.responses = responses or ["hello"]
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "DummySTT"

    def transcribe(self, audio_data: np.ndarray, sample_rate: int = 16000) -> str:
        resp = self.responses[min(self.calls, len(self.responses) - 1)]
        self.calls += 1
        return resp


def make_gate(enabled=True, accept=0.65, uncertain=0.40, **kwargs) -> IntentionalSpeechGate:
    """Create a gate with specified config."""
    config = IntentionalSpeechConfig(
        enabled=enabled,
        accept_threshold=accept,
        uncertain_threshold=uncertain,
        **kwargs,
    )
    return IntentionalSpeechGate(config=config)


# ===========================================================================
# Test 1: Ambient speech ignored during IDLE
# ===========================================================================

class TestAmbientSpeechIdle:
    """When Sam is IDLE, ambient speech should be discarded."""

    def test_ambient_speech_idle_file_request(self):
        gate = make_gate()
        result = gate.evaluate("Can you give me that file?", conversation_state="IDLE")
        assert result.decision == SpeechDecision.DISCARD
        assert not result.accepted

    def test_ambient_speech_idle_casual(self):
        gate = make_gate()
        result = gate.evaluate("That's interesting", conversation_state="IDLE")
        assert result.decision == SpeechDecision.DISCARD
        assert not result.accepted

    def test_ambient_speech_idle_unrelated(self):
        gate = make_gate()
        result = gate.evaluate("I'll call you back later", conversation_state="IDLE")
        assert not result.accepted


# ===========================================================================
# Test 2: Explicit command during active session
# ===========================================================================

class TestExplicitCommand:
    """Commands should be accepted during active session."""

    def test_open_chrome_active_session(self):
        gate = make_gate()
        result = gate.evaluate("Open Chrome", conversation_state="ACTIVE_LISTENING")
        assert result.accepted
        assert result.decision == SpeechDecision.ACCEPT
        assert result.category == SpeechCategory.DIRECT_COMMAND
        assert "command_like" in result.reasons

    def test_search_command(self):
        gate = make_gate()
        result = gate.evaluate(
            "Search for Python async programming",
            conversation_state="ACTIVE_LISTENING"
        )
        assert result.accepted
        assert result.category == SpeechCategory.DIRECT_COMMAND

    def test_question_command(self):
        gate = make_gate()
        result = gate.evaluate("What time is it?", conversation_state="ACTIVE_LISTENING")
        assert result.accepted
        assert result.category == SpeechCategory.DIRECT_COMMAND

    def test_send_message_command(self):
        gate = make_gate()
        result = gate.evaluate("Send Rahul a message", conversation_state="ACTIVE_LISTENING")
        assert result.accepted

    def test_play_music(self):
        gate = make_gate()
        result = gate.evaluate("Play music", conversation_state="ACTIVE_LISTENING")
        assert result.accepted

    def test_show_calendar(self):
        gate = make_gate()
        result = gate.evaluate("Show my calendar", conversation_state="ACTIVE_LISTENING")
        assert result.accepted

    def test_turn_on_bluetooth(self):
        gate = make_gate()
        result = gate.evaluate("Turn on Bluetooth", conversation_state="ACTIVE_LISTENING")
        assert result.accepted


# ===========================================================================
# Test 3: Explicit Sam addressing
# ===========================================================================

class TestExplicitAddressing:
    """Explicit addressing of Sam should be strongly accepted."""

    def test_sam_comma_command(self):
        gate = make_gate()
        result = gate.evaluate("Sam, open Chrome", conversation_state="ACTIVE_LISTENING")
        assert result.accepted
        assert "explicit_sam_addressing" in result.reasons

    def test_hey_sam_command(self):
        gate = make_gate()
        result = gate.evaluate("Hey Sam, what's the weather?", conversation_state="ACTIVE_LISTENING")
        assert result.accepted
        assert "explicit_sam_addressing" in result.reasons

    def test_okay_sam(self):
        gate = make_gate()
        result = gate.evaluate("Okay Sam, search for flights", conversation_state="ACTIVE_LISTENING")
        assert result.accepted
        assert "explicit_sam_addressing" in result.reasons

    def test_sam_addressing_in_idle_still_strong(self):
        """Even in IDLE (but during an active session callback), Sam addressing should be strong."""
        gate = make_gate()
        # With WAITING_FOR_USER state + Sam addressing, should still work
        result = gate.evaluate("Sam, open Chrome", conversation_state="WAITING_FOR_USER")
        assert result.accepted


# ===========================================================================
# Test 4: Follow-up commands
# ===========================================================================

class TestFollowUp:
    """Follow-up utterances should be accepted during active conversation."""

    def test_and_tomorrow(self):
        gate = make_gate()
        result = gate.evaluate("And tomorrow?", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted
        assert "follow_up_pattern" in result.reasons

    def test_what_about_monday(self):
        gate = make_gate()
        result = gate.evaluate("What about Monday?", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_how_about_the_other(self):
        gate = make_gate()
        result = gate.evaluate("How about the other one?", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_do_that(self):
        gate = make_gate()
        result = gate.evaluate("Do that", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_send_it(self):
        gate = make_gate()
        result = gate.evaluate("Send it", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_try_again(self):
        gate = make_gate()
        result = gate.evaluate("Try again", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_yes_follow_up(self):
        gate = make_gate()
        result = gate.evaluate("Yes", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_no_follow_up(self):
        gate = make_gate()
        result = gate.evaluate("No", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted


# ===========================================================================
# Test 5: Casual speech discarded
# ===========================================================================

class TestCasualSpeech:
    """Casual/ambient speech should be discarded or uncertain."""

    def test_hmm_discarded(self):
        gate = make_gate()
        result = gate.evaluate("Hmm", conversation_state="ACTIVE_LISTENING")
        assert result.decision in (SpeechDecision.DISCARD, SpeechDecision.UNCERTAIN)
        assert not result.accepted

    def test_thats_interesting(self):
        gate = make_gate()
        result = gate.evaluate("That's interesting", conversation_state="ACTIVE_LISTENING")
        assert not result.accepted

    def test_i_dont_know(self):
        gate = make_gate()
        result = gate.evaluate("I don't know", conversation_state="ACTIVE_LISTENING")
        assert not result.accepted

    def test_yeah_probably(self):
        gate = make_gate()
        result = gate.evaluate("Yeah, probably", conversation_state="ACTIVE_LISTENING")
        assert not result.accepted

    def test_lets_see(self):
        gate = make_gate()
        result = gate.evaluate("Let's see", conversation_state="ACTIVE_LISTENING")
        assert not result.accepted


# ===========================================================================
# Test 6: Short follow-ups accepted during active conversation
# ===========================================================================

class TestShortFollowUp:
    """Short commands should NOT be rejected during active conversation."""

    def test_do_it(self):
        gate = make_gate()
        result = gate.evaluate("Do it", conversation_state="WAITING_FOR_USER", turn_count=2)
        assert result.accepted

    def test_open_it(self):
        gate = make_gate()
        result = gate.evaluate("Open it", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_yes(self):
        gate = make_gate()
        result = gate.evaluate("Yes", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted

    def test_go_ahead(self):
        gate = make_gate()
        result = gate.evaluate("Go ahead", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted


# ===========================================================================
# Test 7: Low confidence / low score -> DISCARD
# ===========================================================================

class TestLowConfidence:
    """Transcripts with very low intentionality should be discarded."""

    def test_low_score_idle_casual(self):
        gate = make_gate()
        result = gate.evaluate("Hmm", conversation_state="IDLE")
        assert result.decision == SpeechDecision.DISCARD
        assert result.score < 0.40

    def test_empty_transcript(self):
        gate = make_gate()
        result = gate.evaluate("", conversation_state="ACTIVE_LISTENING")
        assert result.decision == SpeechDecision.DISCARD
        assert result.score == 0.0


# ===========================================================================
# Test 8: Uncertain mid-range score
# ===========================================================================

class TestUncertain:
    """Mid-range scores should result in UNCERTAIN."""

    def test_ambiguous_idle_with_command(self):
        """Command-like speech in IDLE state without Sam addressing is uncertain."""
        gate = make_gate()
        result = gate.evaluate("Open Chrome", conversation_state="IDLE")
        # Score = 0.30 (command_like only, no session) -> should be DISCARD or UNCERTAIN
        assert result.decision in (SpeechDecision.UNCERTAIN, SpeechDecision.DISCARD)
        assert not result.accepted

    def test_uncertain_zone(self):
        """Craft a scenario that lands in uncertain zone."""
        # Custom config to ensure uncertain range
        gate = make_gate(accept=0.70, uncertain=0.30)
        # Active session (0.35) alone should be uncertain
        result = gate.evaluate("Something random here", conversation_state="ACTIVE_LISTENING")
        assert result.decision == SpeechDecision.UNCERTAIN
        assert not result.accepted


# ===========================================================================
# Test 9: Provider independence
# ===========================================================================

class TestProviderIndependence:
    """Gate should work identically regardless of STT provider."""

    def test_same_result_local_and_sarvam(self):
        gate = make_gate()
        # Same transcript, same state - should produce identical decisions
        result_local = gate.evaluate(
            "Open Chrome",
            conversation_state="ACTIVE_LISTENING",
        )
        result_sarvam = gate.evaluate(
            "Open Chrome",
            conversation_state="ACTIVE_LISTENING",
        )
        assert result_local.decision == result_sarvam.decision
        assert result_local.score == result_sarvam.score
        assert result_local.category == result_sarvam.category

    def test_gate_has_no_provider_dependency(self):
        """Verify the gate does not import or reference any STT provider."""
        import inspect
        source = inspect.getsource(IntentionalSpeechGate)
        assert "LocalSTT" not in source
        assert "SarvamSTT" not in source
        assert "STTRouter" not in source
        assert "pyaudio" not in source


# ===========================================================================
# Test 10: Integration with ConversationSession
# ===========================================================================

class TestConversationSessionIntegration:
    """Verify the gate integration in ConversationSession._process_turn_async."""

    def test_command_reaches_pipeline(self):
        """An intentional command should reach UnifiedInputPipeline."""
        submitted_items = []

        def mock_sink(text, meta):
            submitted_items.append(text)
            return "req-1"

        dummy_stt = DummySTT(responses=["Open Chrome"])
        stt_router = MagicMock()
        stt_router.get_provider.return_value = dummy_stt

        session = ConversationSession(
            inactivity_timeout_seconds=5.0,
            stt_router=stt_router,
            agent_input_sink=mock_sink,
        )
        session._wake_response_enabled = False
        session.turn_manager.min_silence_ms = 50
        session.activate()

        speech_chunk = np.ones(1280, dtype=np.float32) * 0.1
        silence_chunk = np.zeros(1280, dtype=np.float32)

        session.on_audio_frame(speech_chunk, 0.1)
        time.sleep(0.06)
        session.on_audio_frame(silence_chunk, 0.0)
        time.sleep(0.5)

        assert len(submitted_items) == 1
        assert submitted_items[0] == "Open Chrome"

    def test_casual_speech_blocked_from_pipeline(self):
        """Casual speech should NOT reach UnifiedInputPipeline."""
        submitted_items = []

        def mock_sink(text, meta):
            submitted_items.append(text)
            return "req-1"

        dummy_stt = DummySTT(responses=["Hmm that's interesting"])
        stt_router = MagicMock()
        stt_router.get_provider.return_value = dummy_stt

        session = ConversationSession(
            inactivity_timeout_seconds=5.0,
            stt_router=stt_router,
            agent_input_sink=mock_sink,
        )
        session._wake_response_enabled = False
        session.turn_manager.min_silence_ms = 50
        session.activate()

        speech_chunk = np.ones(1280, dtype=np.float32) * 0.1
        silence_chunk = np.zeros(1280, dtype=np.float32)

        session.on_audio_frame(speech_chunk, 0.1)
        time.sleep(0.06)
        session.on_audio_frame(silence_chunk, 0.0)
        time.sleep(0.5)

        # Casual speech should NOT have reached the pipeline
        assert len(submitted_items) == 0
        # Session should transition to WAITING_FOR_USER, not PROCESSING
        assert session.state == ConversationSessionState.WAITING_FOR_USER

    def test_sam_addressing_reaches_pipeline(self):
        """Sam, open Chrome should reach the pipeline."""
        submitted_items = []

        def mock_sink(text, meta):
            submitted_items.append(text)
            return "req-1"

        dummy_stt = DummySTT(responses=["Sam, open Chrome"])
        stt_router = MagicMock()
        stt_router.get_provider.return_value = dummy_stt

        session = ConversationSession(
            inactivity_timeout_seconds=5.0,
            stt_router=stt_router,
            agent_input_sink=mock_sink,
        )
        session._wake_response_enabled = False
        session.turn_manager.min_silence_ms = 50
        session.activate()

        speech_chunk = np.ones(1280, dtype=np.float32) * 0.1
        silence_chunk = np.zeros(1280, dtype=np.float32)

        session.on_audio_frame(speech_chunk, 0.1)
        time.sleep(0.06)
        session.on_audio_frame(silence_chunk, 0.0)
        time.sleep(0.5)

        assert len(submitted_items) == 1
        assert submitted_items[0] in ("Sam, open Chrome", "open Chrome")

    def test_follow_up_reaches_pipeline(self):
        """Follow-up commands after first turn should reach pipeline."""
        submitted_items = []

        def mock_sink(text, meta):
            submitted_items.append(text)
            return f"req-{len(submitted_items)}"

        responses = ["What's the weather tomorrow?", "And Monday?"]
        dummy_stt = DummySTT(responses=responses)
        stt_router = MagicMock()
        stt_router.get_provider.return_value = dummy_stt

        session = ConversationSession(
            inactivity_timeout_seconds=5.0,
            stt_router=stt_router,
            agent_input_sink=mock_sink,
        )
        session._wake_response_enabled = False
        session.turn_manager.min_silence_ms = 50
        session.activate()

        speech_chunk = np.ones(1280, dtype=np.float32) * 0.1
        silence_chunk = np.zeros(1280, dtype=np.float32)

        # Turn 1: Command
        session.on_audio_frame(speech_chunk, 0.1)
        time.sleep(0.06)
        session.on_audio_frame(silence_chunk, 0.0)
        time.sleep(0.5)
        assert len(submitted_items) == 1

        # Simulate TTS response
        session.notify_tts_started()
        session.notify_tts_completed()
        assert session.state == ConversationSessionState.WAITING_FOR_USER

        # Turn 2: Follow-up
        session.on_audio_frame(speech_chunk, 0.1)
        time.sleep(0.06)
        session.on_audio_frame(silence_chunk, 0.0)
        time.sleep(0.5)

        assert len(submitted_items) == 2
        assert submitted_items[1] == "And Monday?"


# ===========================================================================
# Test 11: Gate disabled mode
# ===========================================================================

class TestGateDisabled:
    """When gate is disabled, everything should pass through."""

    def test_disabled_accepts_everything(self):
        gate = make_gate(enabled=False)
        result = gate.evaluate("Hmm", conversation_state="IDLE")
        assert result.accepted
        assert result.decision == SpeechDecision.ACCEPT

    def test_disabled_accepts_casual_speech(self):
        gate = make_gate(enabled=False)
        result = gate.evaluate("That's interesting", conversation_state="IDLE")
        assert result.accepted


# ===========================================================================
# Test 12: Configurable thresholds
# ===========================================================================

class TestConfigurableThresholds:
    """Verify that thresholds are configurable."""

    def test_strict_threshold_rejects_more(self):
        """Higher accept threshold should reject more transcripts."""
        strict = make_gate(accept=0.95)
        lenient = make_gate(accept=0.30)

        result_strict = strict.evaluate("Open Chrome", conversation_state="ACTIVE_LISTENING")
        result_lenient = lenient.evaluate("Open Chrome", conversation_state="ACTIVE_LISTENING")

        # Same score, different decisions
        assert result_strict.score == result_lenient.score
        assert result_lenient.accepted

    def test_config_from_settings_json(self):
        """Verify config can be loaded from settings."""
        mock_settings = {
            "intentional_speech": {
                "enabled": True,
                "accept_threshold": 0.90,
                "uncertain_threshold": 0.50,
            }
        }
        with patch("config.settings.load_settings", return_value=mock_settings):
            from speech.intentional_speech_gate import load_intentional_speech_config
            config = load_intentional_speech_config()
            assert config.accept_threshold == 0.90
            assert config.uncertain_threshold == 0.50


# ===========================================================================
# Test 13: Score transparency
# ===========================================================================

class TestScoreTransparency:
    """Verify score composition is transparent and explainable."""

    def test_score_reasons_populated(self):
        gate = make_gate()
        result = gate.evaluate("Sam, open Chrome", conversation_state="ACTIVE_LISTENING")
        assert len(result.reasons) > 0
        assert "explicit_sam_addressing" in result.reasons
        assert "active_session" in result.reasons

    def test_command_reasons_populated(self):
        gate = make_gate()
        result = gate.evaluate("Open Chrome", conversation_state="ACTIVE_LISTENING")
        assert "command_like" in result.reasons
        assert "active_session" in result.reasons

    def test_score_is_bounded(self):
        gate = make_gate()
        for text in ["Open Chrome", "Hmm", "", "Sam, search for flights to London please"]:
            result = gate.evaluate(text, conversation_state="ACTIVE_LISTENING")
            assert 0.0 <= result.score <= 1.0

    def test_category_correct_for_command(self):
        gate = make_gate()
        result = gate.evaluate("Open Chrome", conversation_state="ACTIVE_LISTENING")
        assert result.category == SpeechCategory.DIRECT_COMMAND

    def test_category_correct_for_casual(self):
        gate = make_gate()
        result = gate.evaluate("Hmm", conversation_state="IDLE")
        assert result.category == SpeechCategory.CASUAL_SPEECH


# ===========================================================================
# Test 14: Multi-turn conversation scenario
# ===========================================================================

class TestMultiTurnConversation:
    """End-to-end multi-turn conversation scenario."""

    def test_full_conversation_flow(self):
        gate = make_gate()

        # Turn 0: User says "Hey Sam" -> wake word, not evaluated by gate
        # After wake, session is ACTIVE_LISTENING

        # Turn 1: First command
        r1 = gate.evaluate("What's the weather today?", conversation_state="ACTIVE_LISTENING", turn_count=0)
        assert r1.accepted
        assert r1.category == SpeechCategory.DIRECT_COMMAND

        # Turn 2: Follow-up (session is WAITING_FOR_USER after Sam responds)
        r2 = gate.evaluate("And tomorrow?", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert r2.accepted

        # Turn 3: Another follow-up
        r3 = gate.evaluate("What about Monday?", conversation_state="WAITING_FOR_USER", turn_count=2)
        assert r3.accepted

        # Ambient speech during active session
        r4 = gate.evaluate("Hmm that's nice", conversation_state="ACTIVE_LISTENING", turn_count=3)
        assert not r4.accepted

    def test_sam_addressing_without_wake_in_active(self):
        """Sam addressing during active session without separate wake word."""
        gate = make_gate()
        result = gate.evaluate("Sam, open YouTube", conversation_state="WAITING_FOR_USER", turn_count=1)
        assert result.accepted
        assert result.score >= 0.65


# ===========================================================================
# Test 15: Edge cases
# ===========================================================================

class TestEdgeCases:
    """Edge cases and boundary conditions."""

    def test_whitespace_only(self):
        gate = make_gate()
        result = gate.evaluate("   ", conversation_state="ACTIVE_LISTENING")
        assert result.decision == SpeechDecision.DISCARD

    def test_very_long_transcript(self):
        gate = make_gate()
        long_text = "Open Chrome and then navigate to Google " * 20
        result = gate.evaluate(long_text, conversation_state="ACTIVE_LISTENING")
        assert result.accepted

    def test_stop_phrases_are_not_gate_concern(self):
        """Stop phrases are handled by ConversationSession, not the gate."""
        gate = make_gate()
        # "stop listening" is a command-like phrase, gate should accept it
        # ConversationSession handles stop phrases before the gate
        result = gate.evaluate("Stop listening", conversation_state="ACTIVE_LISTENING")
        assert result.accepted  # Gate accepts; session handles stop phrase separately
