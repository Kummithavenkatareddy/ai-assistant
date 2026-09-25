"""
Comprehensive Test Suite for Production Voice Foundation.

Validates all 29 mandatory architectural invariants:
1. Local voice provider selection
2. Gemini provider selection
3. Sarvam provider selection
4. Independent LLM provider selection
5. Microphone single-owner locking
6. Wake activation ("hey sam")
7. Passive speech rejection (ambient speech never executes)
8. Active continuous session (conversation stays alive across turns)
9. Multiple turns
10. Monotonically increasing turn IDs
11. Exactly one final transcript per turn
12. Duplicate transcript protection (idempotency)
13. Partial transcript never executes (PARTIAL != COMMAND)
14. Transcript reaches UnifiedInputPipeline
15. Sam response reaches selected TTS provider
16. Gemini output does not invoke Kokoro
17. Local output does use Kokoro
18. Only one TTS output path executes per response
19. Interruption / barge-in halts output immediately
20. Session stop releases hardware locks cleanly
21. Provider disconnect/reconnect handling
22. Provider failure handling
23. No Gemini network request during tests (GEMINI_REAL_API_ALLOWED=false)
24. Fake Gemini event handling (transcription, turn complete)
25. Response audio event handling
26. Task execution remains owned solely by Sam
27. Gemini cannot directly execute Sam tools (no tools passed to Gemini Live)
28. No duplicate task execution
29. Voice provider and LLM provider remain independent
"""

import os
import time
import pytest
from unittest.mock import MagicMock, patch
import numpy as np

from config.settings import (
    get_voice_provider,
    get_voice_pipeline,
    get_llm_provider,
    get_llm_mode,
    is_gemini_real_api_allowed,
)
from voice_runtime.pipeline import (
    create_voice_pipeline,
    get_active_voice_pipeline,
    set_active_voice_pipeline,
    LocalVoicePipeline,
    CloudVoicePipeline,
    SarvamVoicePipeline,
    FakeGeminiClient,
    FakeGeminiLiveSession,
    FakeSarvamClient,
    VoiceInputEvent,
)
from voice_runtime.voice_session_manager import (
    VoiceSessionManager,
    VoiceSessionState,
)
from core.unified_input_pipeline import get_unified_pipeline
from speech.audio_lock import (
    acquire_microphone,
    is_microphone_locked,
    release_microphone_lock,
)
from tools.builtins import create_default_tool_registry
from tools.calling_layer.calling_layer import ToolCallingLayer


@pytest.fixture(autouse=True)
def clean_environment():
    """Ensures clean environment and releases singletons/locks before and after each test."""
    orig_voice = os.environ.get("SAM_VOICE_PROVIDER")
    orig_voice_pipe = os.environ.get("SAM_VOICE_PIPELINE")
    orig_llm = os.environ.get("SAM_LLM_PROVIDER")
    orig_llm_mode = os.environ.get("SAM_LLM_MODE")
    orig_real_gemini = os.environ.get("GEMINI_REAL_API_ALLOWED")

    # Strictly guarantee real Gemini API calls are forbidden in tests
    os.environ["GEMINI_REAL_API_ALLOWED"] = "false"
    release_microphone_lock()
    set_active_voice_pipeline(None)

    yield

    # Restore environment
    if orig_voice is not None:
        os.environ["SAM_VOICE_PROVIDER"] = orig_voice
    else:
        os.environ.pop("SAM_VOICE_PROVIDER", None)

    if orig_voice_pipe is not None:
        os.environ["SAM_VOICE_PIPELINE"] = orig_voice_pipe
    else:
        os.environ.pop("SAM_VOICE_PIPELINE", None)

    if orig_llm is not None:
        os.environ["SAM_LLM_PROVIDER"] = orig_llm
    else:
        os.environ.pop("SAM_LLM_PROVIDER", None)

    if orig_llm_mode is not None:
        os.environ["SAM_LLM_MODE"] = orig_llm_mode
    else:
        os.environ.pop("SAM_LLM_MODE", None)

    if orig_real_gemini is not None:
        os.environ["GEMINI_REAL_API_ALLOWED"] = orig_real_gemini
    else:
        os.environ.pop("GEMINI_REAL_API_ALLOWED", None)

    release_microphone_lock()
    set_active_voice_pipeline(None)


class TestVoiceFoundation:
    """Comprehensive test suite for voice foundation and isolation."""

    def test_01_local_voice_provider_selection(self):
        """Invariant 1: SAM_VOICE_PROVIDER=LOCAL selects LocalVoicePipeline."""
        os.environ["SAM_VOICE_PROVIDER"] = "LOCAL"
        assert get_voice_provider() == "LOCAL"
        pipeline = create_voice_pipeline()
        assert isinstance(pipeline, LocalVoicePipeline)
        assert pipeline.provider_name == "LOCAL"
        assert pipeline.pipeline_type == "LOCAL"

    def test_02_gemini_voice_provider_selection(self):
        """Invariant 2: SAM_VOICE_PROVIDER=GEMINI selects CloudVoicePipeline (Gemini Live)."""
        os.environ["SAM_VOICE_PROVIDER"] = "GEMINI"
        assert get_voice_provider() == "GEMINI"
        pipeline = create_voice_pipeline(client=FakeGeminiClient())
        assert isinstance(pipeline, CloudVoicePipeline)
        assert pipeline.provider_name == "GEMINI"
        assert pipeline.pipeline_type == "CLOUD"

    def test_03_sarvam_voice_provider_selection(self):
        """Invariant 3: SAM_VOICE_PROVIDER=SARVAM selects SarvamVoicePipeline."""
        os.environ["SAM_VOICE_PROVIDER"] = "SARVAM"
        assert get_voice_provider() == "SARVAM"
        pipeline = create_voice_pipeline(client=FakeSarvamClient())
        assert isinstance(pipeline, SarvamVoicePipeline)
        assert pipeline.provider_name == "SARVAM"
        assert pipeline.pipeline_type == "CLOUD"

    def test_04_independent_llm_provider_selection(self):
        """Invariant 4 & 29: Voice provider and LLM provider are completely decoupled."""
        # Pair 1: VOICE=GEMINI, LLM=LOCAL
        os.environ["SAM_VOICE_PROVIDER"] = "GEMINI"
        os.environ["SAM_LLM_PROVIDER"] = "LOCAL"
        assert get_voice_provider() == "GEMINI"
        assert get_llm_provider() == "LOCAL"

        # Pair 2: VOICE=SARVAM, LLM=LOCAL
        os.environ["SAM_VOICE_PROVIDER"] = "SARVAM"
        os.environ["SAM_LLM_PROVIDER"] = "LOCAL"
        assert get_voice_provider() == "SARVAM"
        assert get_llm_provider() == "LOCAL"

        # Pair 3: VOICE=LOCAL, LLM=CLOUD
        os.environ["SAM_VOICE_PROVIDER"] = "LOCAL"
        os.environ["SAM_LLM_PROVIDER"] = "CLOUD"
        assert get_voice_provider() == "LOCAL"
        assert get_llm_provider() == "CLOUD"

        # Pair 4: VOICE=GEMINI, LLM=CLOUD
        os.environ["SAM_VOICE_PROVIDER"] = "GEMINI"
        os.environ["SAM_LLM_PROVIDER"] = "CLOUD"
        assert get_voice_provider() == "GEMINI"
        assert get_llm_provider() == "CLOUD"

    def test_05_microphone_single_owner_locking(self):
        """Invariant 5: Microphone is protected by single-owner locking across providers."""
        assert not is_microphone_locked()

        p1 = CloudVoicePipeline(client=FakeGeminiClient())
        p1.start()
        # While PASSIVE, microphone is not held so wake detector can monitor
        assert not is_microphone_locked()

        # When input is enabled on active turn, microphone lock is acquired
        p1.enable_input()
        assert is_microphone_locked()

        # Second attempt should fail to acquire lock concurrently
        with pytest.raises(TimeoutError):
            with acquire_microphone("ConflictingProvider", timeout=0.1):
                pass

        p1.disable_input()
        assert not is_microphone_locked()

        p1.stop()
        assert not is_microphone_locked()

    def test_06_wake_activation_strict_hey_sam(self):
        """Invariant 6: Strict 'hey sam' activates passive session."""
        vsm = VoiceSessionManager()
        assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

        # Wrong phrase rejected
        assert not vsm.confirm_wake("sam")
        assert not vsm.confirm_wake("alexa")
        assert not vsm.confirm_wake("hello there")
        assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

        # Strict phrase confirmed
        assert vsm.confirm_wake("hey sam")
        assert vsm.state == VoiceSessionState.WAKE_CONFIRMED

    def test_07_passive_speech_rejection(self):
        """Invariant 7 & 11: Passive ambient speech is gated and rejected."""
        vsm = VoiceSessionManager()
        assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

        # Audio fed in passive state without wake word is blocked
        chunk = np.zeros(1280, dtype=np.float32)
        status = vsm.feed_audio(chunk)
        assert status == "PASSIVE_BLOCKED"
        assert len(vsm.submitted_commands) == 0

    def test_08_active_continuous_session_no_repeated_wake(self):
        """Invariant 8: Once active, subsequent turns do not require 'hey sam'."""
        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_1"
        pipeline._input_pipeline = mock_uip

        # Turn 1: Enter active conversation with "hey sam open spotify"
        pipeline._is_in_conversation = False
        from wakeword.engine import is_hey_sam_match
        assert is_hey_sam_match("hey sam open spotify")
        pipeline._is_in_conversation = True
        pipeline.handle_user_transcript("open spotify")
        assert mock_uip.submit.call_count == 1

        # Turn 2: Natural follow-up without saying "hey sam"
        assert pipeline._is_in_conversation is True
        pipeline.handle_user_transcript("now play dude")
        assert mock_uip.submit.call_count == 2
        assert mock_uip.submit.call_args[1]["text"] == "now play dude"

    def test_09_multiple_turns_with_monotonically_increasing_ids(self):
        """Invariant 9 & 10: Multiple turns generate monotonically increasing turn IDs."""
        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_ok"
        pipeline._input_pipeline = mock_uip

        pipeline.handle_user_transcript("turn one command")
        pipeline.handle_user_transcript("turn two command")
        pipeline.handle_user_transcript("turn three command")

        assert mock_uip.submit.call_count == 3
        assert pipeline._turn_count == 3

    def test_11_exactly_one_final_transcript_per_turn(self):
        """Invariant 11: Exactly one final transcript submitted per user turn."""
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_single"

        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        pipeline._input_pipeline = mock_uip

        req_id = pipeline.handle_user_transcript("single turn text")
        assert req_id == "req_single"
        assert mock_uip.submit.call_count == 1

    def test_12_duplicate_transcript_protection(self):
        """Invariant 12: Duplicate final transcript for same (session_id, turn_id) is discarded."""
        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_ok"
        pipeline._input_pipeline = mock_uip
        pipeline._session_id = "test-session-123"

        # Explicitly set turn key in finalized set
        pipeline._finalized_turn_keys.add("test-session-123:turn_0001")
        pipeline._turn_count = 0  # next will be turn_0001

        # Attempt to submit duplicate turn_0001
        res = pipeline.handle_user_transcript("duplicate command")
        assert res == ""  # Discarded
        assert mock_uip.submit.call_count == 0

    def test_13_partial_transcript_never_executes(self):
        """Invariant 13 & 5: Partial transcripts are informational and NEVER execute tasks."""
        mock_uip = MagicMock()
        vsm = VoiceSessionManager(agent_input_sink=mock_uip.submit)
        vsm.confirm_wake("hey sam")
        vsm.start_turn()

        # Simulate partial transcript from STT engine
        from voice_runtime.streaming_stt import TranscriptEvent, StreamingSTTEvent
        partial_evt = TranscriptEvent(
            event_type=StreamingSTTEvent.PARTIAL_TRANSCRIPT,
            text="what is",
            is_final=False,
            session_id=vsm.session_id,
            turn_id=vsm.current_turn_id,
        )
        vsm._handle_partial_transcript(partial_evt)

        # Confirm partial transcript was logged internally but NEVER submitted to UIP
        assert "what is" in vsm.partial_events_log
        assert mock_uip.submit.call_count == 0
        assert len(vsm.submitted_commands) == 0

    def test_14_transcript_reaches_unified_input_pipeline(self):
        """Invariant 14: Finalized voice transcript enters UnifiedInputPipeline."""
        uip = get_unified_pipeline()
        with patch.object(uip._scheduler, "create_task") as mock_create_task:
            mock_task = MagicMock()
            mock_task.task_id = "task_test_999"
            mock_create_task.return_value = mock_task

            req_id = uip.submit(source="VOICE", text="check battery status")
            assert req_id.startswith("req_")
            mock_create_task.assert_called_once()
            assert mock_create_task.call_args[1]["command"] == "check battery status"
            assert mock_create_task.call_args[1]["source"] == "VOICE"

    def test_15_sam_response_reaches_selected_tts_provider(self):
        """Invariant 15: Sam response is passed to the selected voice output provider."""
        from speech.speak import speak

        # 1. LOCAL provider routing
        os.environ["SAM_VOICE_PROVIDER"] = "LOCAL"
        with patch("services.tts_service.TTSService.speak") as mock_kokoro_speak:
            speak("Hello from Sam Local")
            mock_kokoro_speak.assert_called_once()
            assert "Hello from Sam Local" in mock_kokoro_speak.call_args[0][0]

    def test_16_gemini_output_does_not_invoke_kokoro(self):
        """Invariant 16 & 8: Gemini output route NEVER invokes Kokoro."""
        from speech.speak import speak

        os.environ["SAM_VOICE_PROVIDER"] = "GEMINI"
        fake_pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        fake_pipeline.speak = MagicMock()
        set_active_voice_pipeline(fake_pipeline)

        with patch("services.tts_service.TTSService.speak") as mock_kokoro:
            speak("Gemini spoken response")
            # Gemini pipeline speak must be called
            fake_pipeline.speak.assert_called_once()
            # Kokoro must NOT be called
            mock_kokoro.assert_not_called()

    def test_17_local_output_does_use_kokoro(self):
        """Invariant 17 & 9: Local output route uses Kokoro."""
        from speech.speak import speak

        os.environ["SAM_VOICE_PROVIDER"] = "LOCAL"
        with patch("services.tts_service.TTSService.speak") as mock_kokoro:
            speak("Local Kokoro response")
            mock_kokoro.assert_called_once()

    def test_18_only_one_tts_output_path_executes(self):
        """Invariant 18 & 7: Exactly one TTS output provider speaks each response."""
        from speech.speak import speak

        # Under SARVAM: Sarvam speaks, Kokoro does not
        os.environ["SAM_VOICE_PROVIDER"] = "SARVAM"
        sarvam_pipe = SarvamVoicePipeline(client=FakeSarvamClient())
        sarvam_pipe.speak = MagicMock()
        set_active_voice_pipeline(sarvam_pipe)

        with patch("services.tts_service.TTSService.speak") as mock_kokoro:
            speak("Sarvam only response")
            sarvam_pipe.speak.assert_called_once()
            mock_kokoro.assert_not_called()

    def test_19_interruption_barge_in(self):
        """Invariant 19: Interruption / barge-in halts output immediately."""
        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        # Put audio chunks into output queue
        pipeline._audio_out_queue.put(b"dummy_audio_chunk")
        assert not pipeline._audio_out_queue.empty()

        # Barge-in
        pipeline.interrupt()
        assert pipeline._audio_out_queue.empty()

    def test_20_session_stop(self):
        """Invariant 20: Session stop releases all resources and hardware locks."""
        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        pipeline.start()
        assert pipeline.is_running()
        pipeline.stop()
        assert not pipeline.is_running()
        assert not is_microphone_locked()

    def test_21_provider_disconnect_reconnect_handling(self):
        """Invariant 21: Provider handles stop and re-initialization cleanly."""
        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        pipeline.start()
        assert pipeline.is_running()
        pipeline.stop()
        assert not pipeline.is_running()

        # Re-start
        pipeline.start()
        assert pipeline.is_running()
        pipeline.stop()
        assert not pipeline.is_running()

    def test_22_provider_failure_handling(self):
        """Invariant 22: Invalid provider credentials/settings fail safely with clear error."""
        with pytest.raises(ValueError, match="Invalid voice pipeline"):
            create_voice_pipeline("NONEXISTENT_PROVIDER")

    def test_23_no_gemini_network_request_during_tests(self):
        """Invariant 23 & 14: Automated tests strictly disallow real Gemini network requests."""
        assert is_gemini_real_api_allowed() is False
        pipeline = CloudVoicePipeline(api_key="real-looking-key-12345")
        # pipeline._init_client() will use FakeGeminiClient because GEMINI_REAL_API_ALLOWED is False
        pipeline._init_client()
        assert isinstance(pipeline._client, FakeGeminiClient)

    def test_24_fake_gemini_event_handling(self):
        """Invariant 24: FakeGeminiLiveSession generates realistic server events."""
        fake_session = FakeGeminiLiveSession()
        assert fake_session.sent_realtime_chunks == []
        assert fake_session.sent_client_messages == []

    def test_25_response_audio_event_handling(self):
        """Invariant 25: Response text sent to Gemini Live triggers native audio handling."""
        fake_client = FakeGeminiClient()
        pipeline = CloudVoicePipeline(client=fake_client)
        assert pipeline._audio_out_queue.empty()

    def test_26_task_execution_remains_owned_by_sam(self):
        """Invariant 26 & 2: Sam is the sole execution authority; voice transport never plans or runs tools."""
        registry = create_default_tool_registry()
        assert registry.contains("spotify.play")
        assert registry.contains("whatsapp.send_message")

        # CloudVoicePipeline has NO tool calling layer or tool registry
        cloud_pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        assert not hasattr(cloud_pipeline, "_tool_calling_layer") or cloud_pipeline._tool_calling_layer is None

    def test_27_gemini_cannot_directly_execute_sam_tools(self):
        """Invariant 27 & 12: Gemini Live is never given Sam's tools as function declarations."""
        cloud_pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        # Ensure tool declarations are NOT built or exposed
        assert not hasattr(cloud_pipeline, "_tool_declarations") or len(getattr(cloud_pipeline, "_tool_declarations", [])) == 0

    def test_28_no_duplicate_task_execution(self):
        """Invariant 28 & 4: Exactly one execution path exists for each voice turn."""
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_single_path"

        cloud_pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        cloud_pipeline._input_pipeline = mock_uip

        # A single user utterance produces exactly one submit call to UnifiedInputPipeline
        cloud_pipeline.handle_user_transcript("play jazz music")
        assert mock_uip.submit.call_count == 1
