"""
Phase 2A Validation Suite: Canonical Voice Interaction Contract + Layer-1 Intent Router.

Tests:
1. CHAT: "What is a deadlock?"
2. CHAT: "Explain Raft."
3. CHAT: "How does asyncio work?"
4. CHAT: "Good morning Sam."
5. Additional CHAT: "What is async programming?", "Tell me how TCP works.", "What is the difference between a process and a thread?"
6. TASK: "Open Chrome."
7. TASK: "Send Suhas good night on WhatsApp."
8. TASK: "Search for Python asyncio documentation."
9. Additional TASK: "Open Spotify.", "Send a message to Harsh.", "Play my Python playlist.", "Open the browser and search for Docker."
10. TASK_CONTROL: "Cancel that."
11. TASK_CONTROL: "Stop."
12. Additional TASK_CONTROL: "abort", "pause", "never mind", "stop talking", "be quiet"
13. CLARIFICATION: active pending interaction + appropriate answer (e.g., "The one from college.")
14. IGNORE: empty transcript
15. IGNORE: unusable / STT noise token transcript
16. Session identity propagation (decision.session_id == SessionContext.session_id)
17. Turn identity propagation (decision.turn_id == TurnContext.turn_id)
18. Active task propagation (decision.active_task_id == SessionContext.active_task_id)
19. Serialization: InteractionDecision.to_dict() is fully serializable
20. No task execution: CHAT / TASK classification does not invoke or instantiate TaskScheduler or AgentHarness
21. No duplicate session: Router uses canonical SessionContext
22. Observability: Emits VOICE_INTERACTION_CLASSIFIED event with safe metadata
"""

import pytest
from unittest.mock import MagicMock, patch

from interaction.sessions.context import SessionContext, TurnContext
from interaction.sessions.manager import get_session_manager, reset_session_manager
from contracts.decision_routing import InteractionType, InteractionDecision
from interaction.routing.layer1_router import (
    Layer1IntentRouter,
    get_layer1_intent_router,
    reset_layer1_intent_router,
)


@pytest.fixture(autouse=True)
def clean_singletons():
    """Ensure clean router and session manager singletons between tests."""
    reset_session_manager()
    reset_layer1_intent_router()
    yield
    reset_session_manager()
    reset_layer1_intent_router()


class TestPhase2ALayer1IntentRouter:

    def test_01_chat_deadlock(self):
        """1. CHAT: 'What is a deadlock?'"""
        router = get_layer1_intent_router()
        decision = router.classify("What is a deadlock?")
        assert decision.interaction_type == InteractionType.CHAT
        assert decision.confidence >= 0.90
        assert "what is a deadlock" in decision.normalized_text.lower()

    def test_02_chat_explain_raft(self):
        """2. CHAT: 'Explain Raft.'"""
        router = get_layer1_intent_router()
        decision = router.classify("Explain Raft.")
        assert decision.interaction_type == InteractionType.CHAT
        assert decision.confidence >= 0.90

    def test_03_chat_asyncio_work(self):
        """3. CHAT: 'How does asyncio work?'"""
        router = get_layer1_intent_router()
        decision = router.classify("How does asyncio work?")
        assert decision.interaction_type == InteractionType.CHAT
        assert decision.confidence >= 0.90

    def test_04_chat_good_morning(self):
        """4. CHAT: 'Good morning Sam.'"""
        router = get_layer1_intent_router()
        decision = router.classify("Good morning Sam.")
        assert decision.interaction_type == InteractionType.CHAT
        assert decision.confidence >= 0.90

    def test_05_additional_chat_questions_not_diverted_to_task(self):
        """General questions containing technical keywords must remain CHAT."""
        router = get_layer1_intent_router()
        
        q1 = router.classify("What is async programming?")
        assert q1.interaction_type == InteractionType.CHAT

        q2 = router.classify("Tell me how TCP works.")
        assert q2.interaction_type == InteractionType.CHAT

        q3 = router.classify("How are you?")
        assert q3.interaction_type == InteractionType.CHAT

        q4 = router.classify("What is the difference between a process and a thread?")
        assert q4.interaction_type == InteractionType.CHAT

    def test_06_task_open_chrome(self):
        """5. TASK: 'Open Chrome.'"""
        router = get_layer1_intent_router()
        decision = router.classify("Open Chrome.")
        assert decision.interaction_type == InteractionType.TASK
        assert decision.confidence >= 0.90

    def test_07_task_whatsapp_suhas(self):
        """6. TASK: 'Send Suhas good night on WhatsApp.'"""
        router = get_layer1_intent_router()
        decision = router.classify("Send Suhas good night on WhatsApp.")
        assert decision.interaction_type == InteractionType.TASK
        assert decision.confidence >= 0.90

    def test_08_task_search_documentation(self):
        """7. TASK: 'Search for Python asyncio documentation.'"""
        router = get_layer1_intent_router()
        decision = router.classify("Search for Python asyncio documentation.")
        assert decision.interaction_type == InteractionType.TASK
        assert decision.confidence >= 0.90

    def test_09_additional_tasks(self):
        """Additional desktop, web, messaging, and media action requests."""
        router = get_layer1_intent_router()

        t1 = router.classify("Open Spotify.")
        assert t1.interaction_type == InteractionType.TASK

        t2 = router.classify("Send a message to Harsh.")
        assert t2.interaction_type == InteractionType.TASK

        t3 = router.classify("Open the browser and search for Docker.")
        assert t3.interaction_type == InteractionType.TASK

        t4 = router.classify("Play my Python playlist.")
        assert t4.interaction_type == InteractionType.TASK

    def test_10_task_control_cancel_that(self):
        """8. TASK_CONTROL: 'Cancel that.'"""
        router = get_layer1_intent_router()
        decision = router.classify("Cancel that.")
        assert decision.interaction_type == InteractionType.TASK_CONTROL
        assert decision.confidence >= 0.95

    def test_11_task_control_stop(self):
        """9. TASK_CONTROL: 'Stop.'"""
        router = get_layer1_intent_router()
        decision = router.classify("Stop.")
        assert decision.interaction_type == InteractionType.TASK_CONTROL
        assert decision.confidence >= 0.95

    def test_12_additional_task_controls(self):
        """Additional control commands: abort, pause, never mind, stop talking, be quiet."""
        router = get_layer1_intent_router()
        for phrase in ("abort", "pause", "never mind", "stop talking", "be quiet", "shut up", "halt"):
            dec = router.classify(phrase)
            assert dec.interaction_type == InteractionType.TASK_CONTROL, f"Failed for {phrase}"

    def test_13_clarification_with_active_pending_interaction(self):
        """10. CLARIFICATION: active pending interaction + appropriate answer."""
        session = SessionContext(session_id="sess_clarify_test")
        session.pending_interaction = {
            "interaction_id": "pi_1234",
            "question": "Which Suhas do you mean?",
            "task_id": "task_wa_01",
            "missing_slots": ["contact"],
        }
        session.active_task_id = "task_wa_01"

        router = get_layer1_intent_router()
        decision = router.classify(
            text="The one from college.",
            session_context=session,
        )
        assert decision.interaction_type == InteractionType.CLARIFICATION
        assert decision.confidence >= 0.90
        assert decision.active_task_id == "task_wa_01"
        assert decision.metadata["pending_interaction"]["interaction_id"] == "pi_1234"

    def test_14_ignore_empty_transcript(self):
        """11. IGNORE: empty transcript."""
        router = get_layer1_intent_router()
        decision = router.classify("")
        assert decision.interaction_type == InteractionType.IGNORE
        assert decision.confidence == 1.0

        decision_ws = router.classify("     ")
        assert decision_ws.interaction_type == InteractionType.IGNORE

    def test_15_ignore_unusable_stt_noise(self):
        """12. IGNORE: unusable/very-low-confidence transcript."""
        router = get_layer1_intent_router()
        for noise in ("[noise]", "[silence]", "[applause]", "<unk>", "..."):
            decision = router.classify(noise)
            assert decision.interaction_type == InteractionType.IGNORE, f"Failed for {noise}"

    def test_16_session_identity_propagation(self):
        """13. decision.session_id == SessionContext.session_id"""
        session = SessionContext(session_id="sess_identity_prop")
        router = get_layer1_intent_router()
        decision = router.classify("What is Raft?", session_context=session)
        assert decision.session_id == "sess_identity_prop"

    def test_17_turn_identity_propagation(self):
        """14. decision.turn_id == TurnContext.turn_id"""
        session = SessionContext(session_id="sess_turn_prop")
        turn = session.create_turn(user_transcript="Hello Buddy")
        router = get_layer1_intent_router()
        decision = router.classify(
            text="Hello Buddy",
            session_context=session,
            turn_context=turn,
        )
        assert decision.turn_id == turn.turn_id

    def test_18_active_task_propagation(self):
        """15. decision.active_task_id == SessionContext.active_task_id"""
        session = SessionContext(session_id="sess_task_prop")
        session.active_task_id = "task_active_777"
        router = get_layer1_intent_router()
        decision = router.classify("Stop", session_context=session)
        assert decision.active_task_id == "task_active_777"

    def test_19_serialization(self):
        """16. InteractionDecision can be safely serialized."""
        decision = InteractionDecision(
            interaction_type=InteractionType.CHAT,
            confidence=0.98,
            normalized_text="what is a deadlock",
            original_text="What is a deadlock?",
            reason="general_information_question",
            session_id="sess_abc",
            turn_id="turn_xyz",
            active_task_id=None,
            metadata={"source": "VOICE"},
        )
        data = decision.to_dict()
        assert data["interaction_type"] == "CHAT"
        assert data["confidence"] == 0.98
        assert data["normalized_text"] == "what is a deadlock"
        assert data["original_text"] == "What is a deadlock?"
        assert data["session_id"] == "sess_abc"
        assert data["turn_id"] == "turn_xyz"
        assert data["metadata"] == {"source": "VOICE"}

    def test_20_no_task_execution_on_chat(self):
        """17. CHAT classification must NOT instantiate or invoke DeterministicScheduler/AgentHarness."""
        router = get_layer1_intent_router()
        
        # Patch DeterministicScheduler and AgentHarness to verify zero invocation
        with patch("orchestration.scheduling.scheduler.DeterministicScheduler") as mock_scheduler:
            with patch("execution.harness.AgentHarness") as mock_harness:
                decision = router.classify("What is a deadlock?")
                assert decision.interaction_type == InteractionType.CHAT
                mock_scheduler.assert_not_called()
                mock_harness.assert_not_called()

    def test_21_no_duplicate_session_created(self):
        """18. Router must use the canonical SessionContext and not create a duplicate."""
        sm = get_session_manager()
        session = sm.create_session("sess_authoritative_unique")
        initial_count = len(sm._sessions)

        router = get_layer1_intent_router()
        decision = router.classify("Explain Raft.", session_context=session)
        assert decision.session_id == "sess_authoritative_unique"
        # No extra session was spawned in SessionManager
        assert len(sm._sessions) == initial_count
        assert sm.get_session("sess_authoritative_unique") is session

    def test_22_observability_event_emitted(self):
        """Observability: structured VOICE_INTERACTION_CLASSIFIED event is emitted."""
        router = get_layer1_intent_router()
        with patch("interaction.routing.layer1_router.emit_event") as mock_emit:
            decision = router.classify("What is a deadlock?", session_id="sess_obs_1", turn_id="turn_obs_1")
            mock_emit.assert_called_once()
            call_args = mock_emit.call_args
            assert call_args[0][0] == "VOICE_INTERACTION_CLASSIFIED"
            payload = call_args[0][1]
            assert payload["interaction_type"] == "CHAT"
            assert payload["session_id"] == "sess_obs_1"
            assert payload["turn_id"] == "turn_obs_1"
