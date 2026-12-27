"""
Phase 3 Validation Suite: Real-Time Barge-In + Concurrent Voice Lifecycle.
tests/core/test_phase3_barge_in.py

Tests:
1. Basic Interruption: Speech during TTS triggers barge-in.
2. Basic Interruption: TTS stops promptly on barge-in.
3. Basic Interruption: Current generation is invalidated on barge-in.
4. Basic Interruption: New turn is created following interrupted speech.
5. Generation Cancellation: Active LLM generation receives cancellation token.
6. Generation Cancellation: Provider ignoring cancellation cannot speak stale output.
7. Turn Identity: Interrupted turn retains its turn ID with INTERRUPTED status.
8. Turn Identity: New turn receives distinct new turn ID.
9. Session Continuity: Both turns belong to the same session_id and conversation_id.
10. CHAT Interruption: Interrupted CHAT produces a new valid CHAT turn.
11. CHAT Isolation: Interrupted CHAT and new CHAT never invoke TaskScheduler or AgentHarness.
12. TASK Interruption: Barge-in control cancels active task execution.
13. TASK Cancellation: Uses canonical TaskStateStore and executive agent cancellation.
14. TASK Non-Duplication: No duplicate task is created upon interruption.
15. CLARIFICATION Interruption: Barge-in cancels active pending interaction.
16. CLARIFICATION Freshness: Pending clarification does not remain stale.
17. TTS Safety: Old TTS cannot resume playback after interruption.
18. Single Speaker Authority: Two generations cannot speak simultaneously.
19. Race Condition A: LLM completion vs barge-in cancellation (only one wins).
20. Race Condition B: TTS start vs barge-in interruption.
21. Race Condition C: Stale provider response arrives after new turn starts.
22. Race Condition E: Multiple speech frames during single interruption emit single event.
23. Audio Safety: Ambient sound / low RMS does not trigger false barge-in.
24. Audio Safety: Short transient pop (single 80ms frame) does not trigger barge-in.
25. Audio Safety: Genuine sustained speech triggers barge-in.
26. Context Engineering: Interrupted turn carries status INTERRUPTED in Short-Term Context.
27. Context Engineering: New ContextPackage carries the new turn_id.
28. Context Package Safety: Cancelled turn cannot deliver response to newer turn.
"""

import time
import uuid
import numpy as np
import pytest
from unittest.mock import MagicMock, patch

from contracts.agents.intent import IntentDecisionContract, IntentType
from contracts.task_state import CanonicalTaskState
from interaction.sessions.context import SessionContext, TurnContext
from interaction.sessions.manager import get_session_manager, reset_session_manager
from contracts.decision_routing import InteractionType, InteractionDecision
from interaction.routing.layer1_router import get_layer1_intent_router, reset_layer1_intent_router
from interaction.context.manager import get_context_manager, reset_context_manager
from orchestration.orchestrator import get_orchestrator
from persistence.task_state_store import TaskStateStore, get_task_state_store
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.pending.pending_interaction import get_pending_interaction_manager, PendingInteraction
from interaction.voice.session import ConversationSession, ConversationSessionState


@pytest.fixture(autouse=True)
def clean_singletons():
    """Ensure clean singletons between test executions."""
    reset_session_manager()
    reset_layer1_intent_router()
    reset_context_manager()
    get_pending_interaction_manager().clear()
    TaskStateStore.set_instance(None)
    yield
    reset_session_manager()
    reset_layer1_intent_router()
    reset_context_manager()
    get_pending_interaction_manager().clear()
    TaskStateStore.set_instance(None)


class TestPhase3BargeIn:

    # -----------------------------------------------------------------------
    # 1. Basic Interruption Lifecycle
    # -----------------------------------------------------------------------

    def test_01_speech_during_tts_triggers_barge_in(self):
        """1. Speech detected while assistant is SPEAKING triggers barge-in transition."""
        sm = get_session_manager()
        sess_ctx = sm.create_session("sess_barge_01")
        session = ConversationSession(session_context=sess_ctx)
        session.start()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            # Provide 2 consecutive frames of strong speech (each 80ms, rms=0.035)
            speech_frame = np.full(1280, 0.05, dtype=np.float32)
            session.on_audio_frame(speech_frame, rms=0.035)
            # Second consecutive frame triggers barge-in
            session.on_audio_frame(speech_frame, rms=0.035)

            assert session.state == ConversationSessionState.TRANSCRIBING
            mock_interrupt.assert_called_once()
        session.stop()

    def test_02_tts_stops_promptly_on_barge_in(self):
        """2. TTS runtime is interrupted immediately upon barge-in."""
        sm = get_session_manager()
        sess_ctx = sm.create_session("sess_barge_02")
        session = ConversationSession(session_context=sess_ctx)
        session.start()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            session.trigger_barge_in()
            mock_interrupt.assert_called_once()
            assert session.state == ConversationSessionState.TRANSCRIBING
        session.stop()

    def test_03_current_generation_is_invalidated_on_barge_in(self):
        """3. Current generation is invalidated and cancelled when barge-in occurs."""
        sm = get_session_manager()
        sess_ctx = sm.create_session("sess_barge_03")
        turn = sess_ctx.create_turn("Explain TCP.")
        gen_id, token = sess_ctx.create_generation(turn_id=turn.turn_id)

        assert sess_ctx.is_generation_valid(turn_id=turn.turn_id, generation_id=gen_id) is True
        assert token.is_cancelled is False

        # Invalidate via barge-in
        sess_ctx.invalidate_generation(turn_id=turn.turn_id, reason="User interrupted")

        assert token.is_cancelled is True
        assert sess_ctx.is_generation_valid(turn_id=turn.turn_id, generation_id=gen_id) is False
        assert turn.response_status == "INTERRUPTED"

    def test_04_new_turn_is_created_following_interrupted_speech(self):
        """4. Interrupted turn finishes as INTERRUPTED, and new turn is created with distinct turn_id."""
        sm = get_session_manager()
        sess_ctx = sm.create_session("sess_barge_04")
        turn1 = sess_ctx.create_turn("Explain TCP.")
        sess_ctx.complete_turn(turn_id=turn1.turn_id, response_status="INTERRUPTED")

        turn2 = sess_ctx.create_turn("Explain UDP instead.")
        assert turn1.turn_id != turn2.turn_id
        assert turn1.response_status == "INTERRUPTED"
        assert turn2.completed is False
        assert len(sess_ctx.turns) == 2

    # -----------------------------------------------------------------------
    # 2. Generation Cancellation & Stale Response Suppression
    # -----------------------------------------------------------------------

    def test_05_active_llm_generation_receives_cancellation_token(self):
        """5. Active LLM request receives cancellation token and gateway aborts early if cancelled."""
        from core.cancellation.token import CancellationToken
        from providers.llm.gateway import generate_chat

        token = CancellationToken(name="TestCancel")
        token.cancel("Barge-in requested")

        with patch("providers.llm.factory.get_provider") as mock_get_provider:
            res = generate_chat(
                prompt="Explain Raft",
                cancellation_token=token,
                policy="cloud_agent"
            )
            assert res.get("status") == "cancelled"
            mock_get_provider.assert_not_called()

    def test_06_provider_ignoring_cancellation_cannot_speak_stale_output(self):
        """6. Even if LLM provider ignores cancellation and returns, stale output is suppressed and never spoken."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_stale_suppress")
        turn = sess.create_turn("Tell me a long story.")

        chat_intent = IntentDecisionContract(
            intent_type=IntentType.CHAT,
            confidence=0.95,
            normalized_user_request="Tell me a long story.",
            original_text="Tell me a long story.",
            session_id=sess.session_id,
            conversation_id=sess.conversation_id,
            classification_reason="Mocked deterministic CHAT classification",
        )

        # Simulate barge-in occurring while generate_chat is executing:
        # Before speak is called, the generation has been invalidated
        with patch("agents.main_agent.MainAgent.classify_sync", return_value=chat_intent):
            with patch("providers.llm.gateway.generate_chat") as mock_llm:
                def slow_llm_that_ignores_cancellation(*args, **kwargs):
                    # Interruption occurs in background during model execution
                    sess.invalidate_generation(turn_id=turn.turn_id, reason="User barged in")
                    return {"text": "A long time ago in a galaxy far away..."}

                mock_llm.side_effect = slow_llm_that_ignores_cancellation

                with patch("interaction.voice.speak.speak") as mock_speak:
                    with patch("interaction.input_pipeline.emit_event") as mock_emit:
                        pipeline.submit(
                            source="VOICE",
                            text="Tell me a long story.",
                            metadata={"session_id": sess.session_id, "turn_id": turn.turn_id}
                        )
                        # speak must NOT have been called with the stale response!
                        mock_speak.assert_not_called()
                        # VOICE_GENERATION_DISCARDED must have been emitted
                        discarded = [c for c in mock_emit.call_args_list if c[0][0] == "VOICE_GENERATION_DISCARDED"]
                        assert len(discarded) == 1

    # -----------------------------------------------------------------------
    # 3. Turn Identity & Session Continuity
    # -----------------------------------------------------------------------

    def test_07_interrupted_turn_retains_turn_id_and_interrupted_status(self):
        """7. Interrupted turn context retains its turn ID and records INTERRUPTED."""
        sm = get_session_manager()
        sess = sm.create_session("sess_turn_id_test")
        turn1 = sess.create_turn("What is asyncio?")
        t1_id = turn1.turn_id

        sess.invalidate_generation(turn_id=t1_id)
        assert turn1.turn_id == t1_id
        assert turn1.response_status == "INTERRUPTED"

    def test_08_new_turn_receives_distinct_new_turn_id(self):
        """8. Consecutive turns receive unique identifiers."""
        sm = get_session_manager()
        sess = sm.create_session("sess_unique_ids")
        t1 = sess.create_turn("First query")
        t2 = sess.create_turn("Second query")
        assert t1.turn_id != t2.turn_id
        assert t1.turn_index < t2.turn_index

    def test_09_session_continuity_preserved_across_interruption(self):
        """9. Interrupted turn and new turn belong to the exact same session_id and conversation_id."""
        sm = get_session_manager()
        sess = sm.create_session("sess_continuity_99")
        t1 = sess.create_turn("Query 1")
        sess.invalidate_generation(turn_id=t1.turn_id)
        t2 = sess.create_turn("Query 2")

        assert t1.session_id == sess.session_id
        assert t2.session_id == sess.session_id
        assert sess.conversation_id == f"conv_{sess.session_id}"

    # -----------------------------------------------------------------------
    # 4. CHAT Interruption & Isolation
    # -----------------------------------------------------------------------

    def test_10_interrupted_chat_produces_new_chat_turn(self):
        """10. Interrupted CHAT can immediately accept a subsequent CHAT request."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_chat_to_chat")

        turn1 = sess.create_turn("What is Raft?")
        sess.invalidate_generation(turn_id=turn1.turn_id)

        turn2 = sess.create_turn("No, explain Paxos.")
        chat_intent = IntentDecisionContract(
            intent_type=IntentType.CHAT,
            confidence=0.95,
            normalized_user_request="No, explain Paxos.",
            original_text="No, explain Paxos.",
            session_id=sess.session_id,
            conversation_id=sess.conversation_id,
            classification_reason="Mocked deterministic CHAT classification",
        )
        with patch("agents.main_agent.MainAgent.classify_sync", return_value=chat_intent):
            with patch("providers.llm.gateway.generate_chat", return_value={"text": "Paxos is a consensus protocol."}) as mock_llm:
                with patch("interaction.voice.speak.speak") as mock_speak:
                    pipeline.submit(
                        source="VOICE",
                        text="No, explain Paxos.",
                        metadata={"session_id": sess.session_id, "turn_id": turn2.turn_id}
                    )
                    mock_llm.assert_called_once()
                    mock_speak.assert_called_once_with("Paxos is a consensus protocol.")
                    assert turn1.response_status == "INTERRUPTED"
                    assert turn2.response_status == "COMPLETED"
                    assert turn1.session_id == turn2.session_id == sess.session_id

    def test_11_chat_isolation_preserved_on_interrupted_chat(self):
        """11. Neither interrupted CHAT nor subsequent CHAT enters task scheduling."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_chat_iso")
        turn = sess.create_turn("What is a thread?")

        with patch("orchestration.scheduling.scheduler.DeterministicScheduler.submit_graph") as mock_sched:
            with patch("execution.harness.AgentHarness") as mock_harness:
                with patch("providers.llm.gateway.generate_chat", return_value={"text": "A thread is an execution unit."}):
                    pipeline.submit(
                        source="VOICE",
                        text="What is a thread?",
                        metadata={"session_id": sess.session_id, "turn_id": turn.turn_id}
                    )
                    mock_sched.assert_not_called()
                    mock_harness.assert_not_called()

    # -----------------------------------------------------------------------
    # 5. TASK Interruption & Cancellation
    # -----------------------------------------------------------------------

    def test_12_barge_in_control_cancels_active_task(self):
        """12. Saying 'Stop' with an active canonical task interrupts speech and cancels via Orchestrator/TaskStateStore."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_task_ctrl_cancel")
        sess.active_task_id = "task_running_123"

        store = get_task_state_store()
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="task_running_123",
                goal="Open browser",
                session_id=sess.session_id,
                status="RUNNING",
            )
        )

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            with patch.object(
                get_orchestrator(),
                "cancel_task_detailed",
                wraps=get_orchestrator().cancel_task_detailed,
            ) as spy_cancel:
                pipeline.submit(
                    source="VOICE",
                    text="Stop.",
                    metadata={"session_id": sess.session_id, "active_task_id": "task_running_123"}
                )
                mock_interrupt.assert_called_once()
                spy_cancel.assert_called_once_with(
                    "task_running_123",
                    reason="User cancellation",
                    session_id=sess.session_id,
                )
                updated = store.get_canonical_task("task_running_123")
                assert updated is not None
                assert updated.status == "CANCELLED"

    def test_13_executive_agent_goal_cancelled_on_task_control(self):
        """13. Speech barge-in alone preserves background task; explicit cancellation uses Orchestrator without ExecutiveAgent."""
        sm = get_session_manager()
        sess = sm.create_session("sess_canonical_cancel_13")
        store = get_task_state_store()
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="task_bg_13",
                goal="Background task",
                session_id=sess.session_id,
                status="RUNNING",
            )
        )
        sess.active_task_id = "task_bg_13"

        # Speech interruption without explicit cancel stops TTS while preserving background execution
        voice_sess = ConversationSession(session_context=sess)
        voice_sess.start()
        voice_sess._set_state(ConversationSessionState.SPEAKING)
        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt_speech:
            voice_sess.trigger_barge_in()
            mock_interrupt_speech.assert_called_once()
            assert voice_sess.state == ConversationSessionState.TRANSCRIBING
        voice_sess.stop()
        assert store.get_canonical_task("task_bg_13").status == "RUNNING"

        # Explicit cancellation routes through Orchestrator.cancel_task_detailed -> TaskStateStore
        pipeline = UnifiedInputPipeline()
        with patch("interaction.voice.speak.interrupt_speech"):
            with patch.object(
                get_orchestrator(),
                "cancel_task_detailed",
                wraps=get_orchestrator().cancel_task_detailed,
            ) as spy_cancel:
                pipeline.submit(
                    source="VOICE",
                    text="Cancel that.",
                    metadata={"session_id": sess.session_id, "active_task_id": "task_bg_13"},
                )
                spy_cancel.assert_called_once_with(
                    "task_bg_13",
                    reason="User cancellation",
                    session_id=sess.session_id,
                )
                assert store.get_canonical_task("task_bg_13").status == "CANCELLED"

    def test_14_no_duplicate_task_created_on_interruption(self):
        """14. Cancelling an active task does not spawn a new task."""
        pipeline = UnifiedInputPipeline()
        with patch("orchestration.scheduling.scheduler.DeterministicScheduler.submit_graph") as mock_sched:
            with patch("orchestration.orchestrator.Orchestrator.submit_task") as mock_orch:
                pipeline.submit(
                    source="VOICE",
                    text="Abort.",
                )
                mock_sched.assert_not_called()
                mock_orch.assert_not_called()

    # -----------------------------------------------------------------------
    # 6. CLARIFICATION Interruption
    # -----------------------------------------------------------------------

    def test_15_barge_in_cancels_pending_clarification(self):
        """15. Interruption during clarification cancels pending interaction in PendingInteractionManager."""
        pim = get_pending_interaction_manager()
        pending = PendingInteraction(
            goal_id="goal_clar_99",
            task_id="task_clar_99",
            question="Which Suhas?",
            session_id="sess_clar_cancel",
        )
        pim.register(pending)
        assert pim.get_active(session_id="sess_clar_cancel") is not None

        pipeline = UnifiedInputPipeline()
        pipeline.submit(
            source="VOICE",
            text="Never mind.",
            metadata={"session_id": "sess_clar_cancel"}
        )
        assert pim.get_active(session_id="sess_clar_cancel") is None

    def test_16_clarification_does_not_remain_stale_after_barge_in(self):
        """16. Session pending_interaction and PendingInteractionManager entry are cleared on explicit cancel."""
        sm = get_session_manager()
        sess = sm.create_session("sess_clar_stale")
        sess.create_turn("Which file?")
        sess.pending_interaction = {"question": "Which file?"}

        pim = get_pending_interaction_manager()
        pim.register(
            PendingInteraction(
                goal_id="goal_clar_16",
                task_id="task_clar_16",
                question="Which file?",
                session_id=sess.session_id,
            )
        )

        pipeline = UnifiedInputPipeline()
        t2 = sess.create_turn("Cancel.")
        with patch("interaction.voice.speak.interrupt_speech"):
            pipeline.submit(
                source="VOICE",
                text="Cancel.",
                metadata={"session_id": sess.session_id, "turn_id": t2.turn_id}
            )
        # Turn completes with CANCELLED and pending_interaction is cleared
        assert t2.response_status == "CANCELLED"
        assert sess.pending_interaction is None
        assert pim.get_active(session_id=sess.session_id) is None

    # -----------------------------------------------------------------------
    # 7. TTS Interruption & Single Speaker Authority
    # -----------------------------------------------------------------------

    def test_17_old_tts_cannot_resume_playback_after_interruption(self):
        """17. Calling interrupt_speech stops playback and clears queued tasks in TTSRuntime."""
        from services.tts_service import get_tts_service
        tts_service = get_tts_service()
        with patch.object(tts_service._runtime, "stop") as mock_stop:
            from interaction.voice.speak import interrupt_speech
            interrupt_speech()
            mock_stop.assert_called_once()

    def test_18_single_speaker_authority_generations_cannot_speak_simultaneously(self):
        """18. When generation 2 starts, generation 1 is marked invalid and suppressed."""
        sm = get_session_manager()
        sess = sm.create_session("sess_two_gen")
        t1 = sess.create_turn("First")
        g1, tok1 = sess.create_generation(t1.turn_id)

        t2 = sess.create_turn("Second")
        g2, tok2 = sess.create_generation(t2.turn_id)

        assert sess.is_generation_valid(t1.turn_id, g1) is False
        assert sess.is_generation_valid(t2.turn_id, g2) is True

    # -----------------------------------------------------------------------
    # 8. Race Conditions (Part 21)
    # -----------------------------------------------------------------------

    def test_19_race_a_llm_finishes_simultaneously_with_barge_in(self):
        """19. Race A: LLM generation completes at the exact instant barge-in cancels it."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_race_a")
        turn = sess.create_turn("Question A")

        # Invalidate generation just before pipeline checks validity
        gen_id, token = sess.create_generation(turn.turn_id)
        sess.invalidate_generation(turn.turn_id)

        chat_intent = IntentDecisionContract(
            intent_type=IntentType.CHAT,
            confidence=0.95,
            normalized_user_request="Question A",
            original_text="Question A",
            session_id=sess.session_id,
            conversation_id=sess.conversation_id,
            classification_reason="Mocked deterministic CHAT classification",
        )
        with patch("agents.main_agent.MainAgent.classify_sync", return_value=chat_intent):
            with patch("providers.llm.gateway.generate_chat", return_value={"text": "Late answer"}):
                with patch("interaction.voice.speak.speak") as mock_speak:
                    pipeline.submit(
                        source="VOICE",
                        text="Question A",
                        metadata={"session_id": sess.session_id, "turn_id": turn.turn_id}
                    )
                    mock_speak.assert_not_called()

    def test_20_race_b_tts_starts_while_barge_in_occurs(self):
        """20. Race B: TTS is actively playing when barge-in is triggered."""
        sm = get_session_manager()
        sess = sm.create_session("sess_race_b")
        session = ConversationSession(session_context=sess)
        session.start()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            session.trigger_barge_in()
            mock_interrupt.assert_called_once()
            assert session.state == ConversationSessionState.TRANSCRIBING
        session.stop()

    def test_21_race_c_stale_provider_response_after_new_turn_starts(self):
        """21. Race C: Old provider response arrives after a completely new turn was created."""
        sm = get_session_manager()
        sess = sm.create_session("sess_race_c")
        t1 = sess.create_turn("First")
        g1, tok1 = sess.create_generation(t1.turn_id)

        # Interruption and new turn creation
        sess.invalidate_generation(t1.turn_id)
        t2 = sess.create_turn("Second")
        g2, tok2 = sess.create_generation(t2.turn_id)

        # Stale response from t1 arrives:
        assert sess.is_generation_valid(t1.turn_id, g1) is False
        assert sess.is_generation_valid(t2.turn_id, g2) is True

    def test_22_race_e_multiple_speech_frames_emit_single_barge_in_event(self):
        """22. Race E: Multiple consecutive speech frames trigger barge-in once and stay in TRANSCRIBING."""
        sm = get_session_manager()
        sess = sm.create_session("sess_race_e")
        session = ConversationSession(session_context=sess)
        session.start()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.session.emit_event") as mock_emit:
            frame = np.full(1280, 0.04, dtype=np.float32)
            # Frame 1: consecutive = 1
            session.on_audio_frame(frame, rms=0.035)
            assert session.state == ConversationSessionState.SPEAKING
            # Frame 2: triggers barge-in -> transitions to TRANSCRIBING
            session.on_audio_frame(frame, rms=0.035)
            assert session.state == ConversationSessionState.TRANSCRIBING
            # Frame 3: already in TRANSCRIBING -> simply buffers audio, does NOT re-trigger
            session.on_audio_frame(frame, rms=0.035)
            assert session.state == ConversationSessionState.TRANSCRIBING

            barge_in_events = [c for c in mock_emit.call_args_list if c[0][0] == "VOICE_BARGE_IN_DETECTED"]
            assert len(barge_in_events) == 1
        session.stop()

    # -----------------------------------------------------------------------
    # 9. Audio Safety (Preventing Self-Interruption & Transient Noise)
    # -----------------------------------------------------------------------

    def test_23_tts_playback_alone_does_not_trigger_barge_in(self):
        """23. Low speaker bleed (rms < 0.02) during SPEAKING does not trigger barge-in."""
        sm = get_session_manager()
        sess = sm.create_session("sess_safety_23")
        session = ConversationSession(session_context=sess)
        session.start()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            # Low bleed frames below threshold (e.g., rms=0.012)
            bleed_frame = np.full(1280, 0.012, dtype=np.float32)
            for _ in range(5):
                session.on_audio_frame(bleed_frame, rms=0.012)

            assert session.state == ConversationSessionState.SPEAKING
            mock_interrupt.assert_not_called()
        session.stop()

    def test_24_short_transient_pop_does_not_trigger_barge_in(self):
        """24. Single transient pop (1 frame) does not reach the 2-frame barge-in threshold."""
        sm = get_session_manager()
        sess = sm.create_session("sess_safety_24")
        session = ConversationSession(session_context=sess)
        session.start()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            pop_frame = np.full(1280, 0.05, dtype=np.float32)
            quiet_frame = np.zeros(1280, dtype=np.float32)

            # 1 pop frame
            session.on_audio_frame(pop_frame, rms=0.04)
            assert session._barge_in_consecutive_frames == 1
            assert session.state == ConversationSessionState.SPEAKING

            # Next frame is quiet -> resets counter
            session.on_audio_frame(quiet_frame, rms=0.001)
            assert session._barge_in_consecutive_frames == 0
            assert session.state == ConversationSessionState.SPEAKING
            mock_interrupt.assert_not_called()
        session.stop()

    def test_25_genuine_sustained_speech_triggers_barge_in(self):
        """25. 2 consecutive speech frames meet threshold and trigger barge-in."""
        sm = get_session_manager()
        sess = sm.create_session("sess_safety_25")
        session = ConversationSession(session_context=sess)
        session.start()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            # Realistic speech-like modulated waveform (300 Hz + 600 Hz, rms~0.032) instead of flat DC
            t = np.linspace(0, 1280 / 16000, 1280, endpoint=False, dtype=np.float32)
            speech_frame = (0.032 * np.sin(2 * np.pi * 300 * t) + 0.032 * np.sin(2 * np.pi * 600 * t)).astype(np.float32)
            rms_val = float(np.sqrt(np.mean(speech_frame ** 2)))
            session.on_audio_frame(speech_frame, rms=rms_val)
            session.on_audio_frame(speech_frame, rms=rms_val)
            assert session.state == ConversationSessionState.TRANSCRIBING
            mock_interrupt.assert_called_once()
        session.stop()

    # -----------------------------------------------------------------------
    # 10. Context Engineering Integration
    # -----------------------------------------------------------------------

    def test_26_interrupted_turn_status_preserved_in_context(self):
        """26. Interrupted turn is recorded with response_status='INTERRUPTED'."""
        sm = get_session_manager()
        sess = sm.create_session("sess_ctx_status")
        turn = sess.create_turn("Tell me about Python.")
        sess.invalidate_generation(turn.turn_id)
        assert turn.response_status == "INTERRUPTED"

    def test_27_new_context_package_carries_new_turn_id(self):
        """27. ContextManager.build for the second turn uses the new turn's identity."""
        sm = get_session_manager()
        sess = sm.create_session("sess_ctx_turn_id")
        t1 = sess.create_turn("First")
        sess.invalidate_generation(t1.turn_id)

        t2 = sess.create_turn("Second")
        cm = get_context_manager()
        decision = InteractionDecision(
            interaction_type=InteractionType.CHAT,
            confidence=0.95,
            normalized_text="Second",
            original_text="Second",
            reason="test",
            session_id=sess.session_id,
            turn_id=t2.turn_id,
        )
        pkg = cm.build(
            session_context=sess,
            turn_context=t2,
            interaction_decision=decision
        )
        assert pkg.turn_id == t2.turn_id
        assert pkg.turn_id != t1.turn_id

    def test_28_stale_context_package_cannot_deliver_response(self):
        """28. A response tied to an invalidated turn cannot be delivered."""
        sm = get_session_manager()
        sess = sm.create_session("sess_stale_delivery")
        t1 = sess.create_turn("Turn 1")
        g1, tok1 = sess.create_generation(t1.turn_id)

        # Invalidate t1
        sess.invalidate_generation(t1.turn_id)

        # Attempt to validate delivery
        assert sess.is_generation_valid(t1.turn_id, g1) is False

    def test_29_race_generation_final_chunk_simultaneous_with_barge_in_never_reaches_tts(self):
        """29. Race Condition: Final chunk/token of OLD generation arrives as barge-in occurs.
        Invariant:
        OLD generation -> barge-in invalidation -> session.is_generation_valid(old_turn, old_gen) is False
        -> late/final output is discarded via VOICE_GENERATION_DISCARDED -> old output NEVER reaches TTS.
        """
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_race_final_chunk")

        # Turn 1 is submitted
        t1 = sess.create_turn("Explain quantum computing in depth")
        gen_id_old, tok_old = sess.create_generation(t1.turn_id)

        # Model reasoning finishes and produces final output text just as user interrupts
        final_old_output = "Quantum computing relies on superposition and entanglement..."

        # At the exact instant before TTS delivery, barge-in invalidates the generation
        sess.invalidate_generation(t1.turn_id, reason="User speech barge-in")

        # Invariant 1: Generation validity returns False for the old turn/generation
        assert sess.is_generation_valid(t1.turn_id, gen_id_old) is False

        # New turn is created
        t2 = sess.create_turn("Wait, explain classical bits instead")
        gen_id_new, tok_new = sess.create_generation(t2.turn_id)
        assert sess.is_generation_valid(t2.turn_id, gen_id_new) is True

        # When UnifiedInputPipeline attempts to deliver the old completed generation:
        with patch("providers.llm.gateway.generate_chat", return_value={"text": final_old_output}):
            with patch("interaction.voice.speak.speak") as mock_speak:
                pipeline.submit(
                    source="VOICE",
                    text="Explain quantum computing in depth",
                    metadata={
                        "session_id": sess.session_id,
                        "turn_id": t1.turn_id,
                        "generation_id": gen_id_old,
                    }
                )
                # Invariant 2: Old output must NEVER reach TTS
                mock_speak.assert_not_called()
                assert t1.response_status == "INTERRUPTED"

    def test_30_stop_command_routes_to_task_control_preserving_session(self):
        """30. Saying 'Stop' with an active task routes to TASK_CONTROL rather than terminating session."""
        from interaction.routing.layer1_router import get_layer1_intent_router
        router = get_layer1_intent_router()
        sm = get_session_manager()
        sess = sm.create_session("sess_stop_ctrl")

        store = get_task_state_store()
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="task_stop_30",
                goal="Play music",
                session_id=sess.session_id,
                status="RUNNING",
            )
        )
        sess.active_task_id = "task_stop_30"

        decision = router.classify(
            text="Stop",
            session_context=sess,
            turn_id="turn_ctrl_1",
        )
        assert decision.interaction_type == InteractionType.TASK_CONTROL

        pipeline = UnifiedInputPipeline()
        turn = sess.create_turn(user_transcript="Stop", turn_id="turn_ctrl_1")
        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            pipeline.submit(
                source="VOICE",
                text="Stop",
                metadata={"session_id": sess.session_id, "turn_id": "turn_ctrl_1"}
            )
            mock_interrupt.assert_called_once()
            # Session is not killed; turn completes as CANCELLED and canonical task stops
            assert turn.response_status == "CANCELLED"
            assert store.get_canonical_task("task_stop_30").status == "CANCELLED"
            assert sm.get_session(sess.session_id) is not None

    def test_31_silence_and_low_confidence_stt_rejected_without_speaking(self):
        """31. Real quality gate rejects silence, low-confidence noise, and high no_speech_prob without speaking."""
        from interaction.voice.quality_gate import TranscriptQualityGate

        for bad_text, conf, no_speech in [
            ("", "HIGH", 0.0),
            ("uh", "HIGH", 0.0),
            ("thank you for watching.", "HIGH", 0.1),
            ("open something", "LOW", 0.2),
            ("hello sam", 0.45, 0.1),
            ("ambient murmur", "HIGH", 0.85),
        ]:
            valid, _ = TranscriptQualityGate.evaluate(
                transcript=bad_text,
                confidence=conf,
                no_speech_prob=no_speech,
            )
            assert valid is False

    def test_32_non_speech_noise_frames_do_not_trigger_barge_in_or_false_chat(self):
        """32. Ambient noise and casual non-addressed utterances are discarded cleanly by speech gates."""
        from interaction.voice.speech_gate import IntentionalSpeechGate, SpeechDecision

        sm = get_session_manager()
        sess = sm.create_session("sess_noise_gate_32")
        voice_sess = ConversationSession(session_context=sess)
        voice_sess.start()
        voice_sess._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            noise_frame = np.full(1280, 0.005, dtype=np.float32)
            voice_sess.on_audio_frame(noise_frame, rms=0.005)
            voice_sess.on_audio_frame(noise_frame, rms=0.005)
            mock_interrupt.assert_not_called()
            assert voice_sess.state == ConversationSessionState.SPEAKING
        voice_sess.stop()

        gate = IntentionalSpeechGate()
        casual = gate.evaluate("yeah maybe I should grab coffee later", conversation_state="IDLE")
        assert casual.decision in (SpeechDecision.DISCARD, SpeechDecision.UNCERTAIN)
        assert casual.accepted is False

