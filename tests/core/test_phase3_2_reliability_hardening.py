"""
Phase 3.2 Regression Suite: Core Reliability Hardening & Decision Engine Validation.

Validates the 9 key areas:
A. Wake acknowledgement deduplication
B. Intent classification ("Open Spotify and play songs", "Open PDF file" -> TASK)
C. Stale task contamination / pronoun substring fix ("Harshith" != "it")
D. Confirmation handling ("Yes" -> resolves confirmation, not CHAT)
E. Clarification abandonment ("New request" boundary, never contact name)
F. Assistant identity (authoritative SAM, Venkata Reddy preferred, no Buddy)
G. Persistent user memory (SQLite preference save, reload, unavailable handling)
H. Capability routing (Spotify & PDF)
I. Live data honesty (Time injected, live financial lookup honesty constraints)
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.interaction.types import InteractionType, InteractionDecision
from core.interaction.router import (
    Layer1IntentRouter,
    get_layer1_intent_router,
    reset_layer1_intent_router,
)
from core.session.context import SessionContext, TurnContext
from core.session.manager import get_session_manager, reset_session_manager
from core.context.manager import ContextManager, DEFAULT_ASSISTANT_INSTRUCTIONS, DefaultMemoryProvider
from core.context.adapter import format_context_for_llm
from core.fast_router import fast_classify_intent
from core.task_state_store import CanonicalTaskState, TaskStateEnum


@pytest.fixture(autouse=True)
def clean_environment():
    """Ensure clean singletons for each test."""
    reset_session_manager()
    reset_layer1_intent_router()
    yield
    reset_session_manager()
    reset_layer1_intent_router()


# ==============================================================================
# 1. Routing Correctness (Section 4 Required Regression Cases)
# ==============================================================================

class TestRoutingCorrectness:
    """Tests the 15 required canonical routing regression cases."""

    def test_case_01_how_are_you_chat(self):
        router = get_layer1_intent_router()
        decision = router.classify("How are you?")
        assert decision.interaction_type == InteractionType.CHAT

    def test_case_02_what_is_redis_chat(self):
        router = get_layer1_intent_router()
        decision = router.classify("What is Redis?")
        assert decision.interaction_type == InteractionType.CHAT

    def test_case_03_tell_me_a_joke_chat(self):
        router = get_layer1_intent_router()
        decision = router.classify("Tell me a joke.")
        assert decision.interaction_type == InteractionType.CHAT

    def test_case_04_open_spotify_task(self):
        router = get_layer1_intent_router()
        decision = router.classify("Open Spotify.")
        assert decision.interaction_type == InteractionType.TASK

    def test_case_05_open_spotify_and_play_songs_task(self):
        router = get_layer1_intent_router()
        decision = router.classify("Open Spotify and play songs.")
        assert decision.interaction_type == InteractionType.TASK

    def test_case_06_open_whatsapp_task(self):
        router = get_layer1_intent_router()
        decision = router.classify("Open WhatsApp.")
        assert decision.interaction_type == InteractionType.TASK

    def test_case_07_open_pdf_file_task(self):
        router = get_layer1_intent_router()
        decision = router.classify("Open a PDF file.")
        assert decision.interaction_type == InteractionType.TASK

    def test_case_08_open_notepad_task(self):
        router = get_layer1_intent_router()
        decision = router.classify("Open Notepad.")
        assert decision.interaction_type == InteractionType.TASK

    def test_case_09_send_message_to_harshith_task(self):
        router = get_layer1_intent_router()
        decision = router.classify("Send a message to Harshith saying good night.")
        assert decision.interaction_type == InteractionType.TASK

    def test_case_10_stop_the_current_operation_task_control(self):
        router = get_layer1_intent_router()
        decision = router.classify("Stop the current operation.")
        assert decision.interaction_type == InteractionType.TASK_CONTROL

    def test_case_11_cancel_that_task_task_control(self):
        router = get_layer1_intent_router()
        decision = router.classify("Cancel that task.")
        assert decision.interaction_type == InteractionType.TASK_CONTROL

    def test_case_12_empty_utterance_ignore(self):
        router = get_layer1_intent_router()
        decision = router.classify("")
        assert decision.interaction_type == InteractionType.IGNORE

    def test_case_13_yes_without_pending_interaction_chat(self):
        router = get_layer1_intent_router()
        decision = router.classify("Yes")
        # Without pending interaction, "Yes" is a conversational acknowledgement
        assert decision.interaction_type == InteractionType.CHAT

    def test_case_14_yes_with_active_confirmation_resolves(self):
        from core.interaction.pending_interaction_resolver import PendingInteractionResolver
        from core.confirmation_manager import get_confirmation_manager

        cm = get_confirmation_manager()
        cm.register_confirmation(
            goal_id="g1",
            action_name="delete_file",
            prompt_text="Delete notes.txt?",
            parameters={"target": "notes.txt"}
        )
        assert cm.has_pending()

        sess = SessionContext(session_id="test_conf_sess")
        sess.pending_interaction = "confirm_delete"

        resolver = PendingInteractionResolver()
        decision = resolver.resolve("Yes", session_context=sess)
        assert decision is not None
        assert decision.interaction_type == InteractionType.CLARIFICATION
        assert decision.reason == "answers_active_pending_confirmation"
        assert not cm.has_pending()

    def test_case_15_new_request_while_clarification_pending_abandons(self):
        from core.interaction.pending_interaction_resolver import PendingInteractionResolver
        from core.pending_interaction import get_pending_interaction_manager, PendingInteraction

        pim = get_pending_interaction_manager()
        with patch("providers.llm.gateway.generate_embeddings", return_value=[0.0] * 128):
            pim.register(
                PendingInteraction(
                    interaction_id="pi_wa",
                    session_id="test_pi_sess",
                    goal_id="send_wa",
                    action="whatsapp_send",
                    question="Which contact?",
                    candidates=["Harshith", "Harsha"],
                )
            )
        sess = SessionContext(session_id="test_pi_sess")
        sess.pending_interaction = "pi_wa"

        resolver = PendingInteractionResolver()
        decision = resolver.resolve("New request", session_context=sess)
        assert decision is None
        assert pim.get_active(session_id="test_pi_sess") is None
        assert sess.pending_interaction is None


# ==============================================================================
# 2. Stale Task Contamination & Pronoun Substring Bug Fix
# ==============================================================================

class TestStaleTaskContaminationFix:
    """Verifies that 'Harshith' does not trigger pronoun ambiguity for 'it'."""

    def test_harshith_does_not_trigger_stale_task_pronoun_ambiguity(self):
        from core.conversation_task_router import ConversationTaskRouter, RoutingClassification

        mock_store = MagicMock()
        # Candidate uncompleted tasks in store
        task1 = CanonicalTaskState(task_id="t1", goal="open notepad", status=TaskStateEnum.RUNNING.value)
        task2 = CanonicalTaskState(task_id="t2", goal="open spotify", status=TaskStateEnum.RUNNING.value)
        mock_store.get_active_canonical_task_for_session.return_value = None
        mock_store.get_recent_active_canonical_tasks.return_value = [task1, task2]

        router = ConversationTaskRouter(task_store=mock_store)
        decision = router.route_message(
            "Send message to Harshith saying good night",
            session_id="sess_wa",
        )

        # Must NOT be CLARIFICATION_REQUIRED asking "Which task do you mean — the open notepad or the open spotify?"
        assert decision.decision != RoutingClassification.CLARIFICATION_REQUIRED.value
        assert "Which task do you mean" not in (decision.clarification_prompt or "")
        # Must be recognized as an action
        assert decision.decision in (RoutingClassification.NEW_TASK.value, RoutingClassification.ANSWER_PENDING_INPUT.value) or decision.entities.get("intent") == "whatsapp_send"


# ==============================================================================
# 3. Assistant Identity & Honesty
# ==============================================================================

class TestAssistantIdentity:
    """Verifies SAM canonical identity and live data honesty instructions."""

    def test_default_instructions_identify_sam_and_venkata_reddy(self):
        assert "You are SAM" in DEFAULT_ASSISTANT_INSTRUCTIONS
        assert "Venkata Reddy" in DEFAULT_ASSISTANT_INSTRUCTIONS
        assert "Buddy" not in DEFAULT_ASSISTANT_INSTRUCTIONS or "Never refer to yourself as Buddy" in DEFAULT_ASSISTANT_INSTRUCTIONS
        assert "Live Data & Honesty Constraints" in DEFAULT_ASSISTANT_INSTRUCTIONS

    def test_context_manager_builds_authoritative_sam_context(self):
        cm = ContextManager()
        pkg = cm.build()
        assert pkg.instructions is not None
        assert "You are SAM" in pkg.instructions
        assert "Current System Time" in pkg.instructions

        prompt, sys_inst = format_context_for_llm(pkg)
        assert sys_inst is not None
        assert "You are SAM" in sys_inst
        assert "Buddy" not in sys_inst or "Never refer to yourself as Buddy" in sys_inst


# ==============================================================================
# 4. Persistent User Memory
# ==============================================================================

class TestPersistentUserMemory:
    """Tests SQLite preferences memory save, reload, and context injection."""

    def test_user_name_saved_and_retrieved_in_context(self):
        from memory.memory_manager import get_memory
        mem = get_memory()
        # Save user name
        ok = mem.preferences.set("user_name", "Venkata Reddy")
        assert ok is True

        # Retrieve through DefaultMemoryProvider
        provider = DefaultMemoryProvider()
        memories = provider.get_relevant_memories("what is my name")
        user_name_mems = [m for m in memories if m.key == "user_name"]
        assert len(user_name_mems) > 0
        assert user_name_mems[0].value == "Venkata Reddy"

        # Context package includes it in long_term_memory
        cm = ContextManager()
        pkg = cm.build()
        keys = [m.key for m in pkg.long_term_memory]
        assert "user_name" in keys

        # format_context_for_llm serializes it
        prompt, _ = format_context_for_llm(pkg)
        assert "user_name: Venkata Reddy" in prompt

    def test_corrupt_memory_storage_handled_safely(self):
        """When memory database fails, ContextManager degrades safely without crashing."""
        provider = DefaultMemoryProvider()
        with patch("memory.memory_manager.get_memory", side_effect=Exception("Database locked / corrupt")):
            memories = provider.get_relevant_memories("query")
            assert memories == []  # Degrades safely

        cm = ContextManager()
        with patch.object(provider, "get_relevant_memories", side_effect=Exception("DB Failure")):
            pkg = cm.build(memory_provider=provider)
            assert pkg.long_term_memory == []


# ==============================================================================
# 5. Wake Acknowledgement Deduplication
# ==============================================================================

class TestWakeAcknowledgementDeduplication:
    """Verifies that duplicate wake events within the debounce window produce at most 1 acknowledgement."""

    def test_duplicate_wake_activations_debounced(self):
        from services.voice.conversation_session import ConversationSession, ConversationSessionState

        mock_audio = MagicMock()
        session = ConversationSession(audio_input_runtime=mock_audio)
        session._wake_response_enabled = True
        session._wake_response_text = "Yes Reddy?"

        speak_calls = []

        def mock_speak(text, **kwargs):
            speak_calls.append(text)
            completed_ev = kwargs.get("completed_event")
            if completed_ev:
                completed_ev.set()

        with patch("services.voice.speak.speak", side_effect=mock_speak):
            # First wake detection -> ACTIVATING -> ACTIVE_LISTENING
            session.activate()
            assert len(speak_calls) == 1
            assert session.state == ConversationSessionState.ACTIVE_LISTENING

            # Rapid duplicate wake detection while already listening -> must be ignored!
            session.activate()
            assert len(speak_calls) == 1

            # Even if state is reset to IDLE within debounce window (2.5s) -> must be debounced!
            session.state = ConversationSessionState.IDLE
            session.activate()
            assert len(speak_calls) == 1

            # After debounce window expires, new legitimate activation works
            session._last_wake_ack_time = time.time() - 3.0
            session.activate()
            assert len(speak_calls) == 2


# ==============================================================================
# 6. PDF Capability Fast-Path
# ==============================================================================

class TestPDFCapabilityRouting:
    """Verifies PDF opening and targeted clarification."""

    def test_open_pdf_without_filename_asks_clarification(self):
        res = fast_classify_intent("Open a PDF file")
        assert res.get("classification") == "ACTION"
        assert res.get("intent_type") == "clarification_needed"
        assert "Which PDF file" in res.get("question", "")

    def test_open_pdf_with_filename_generates_open_file_plan(self):
        res = fast_classify_intent("Open PDF quarterly_report.pdf")
        assert res.get("classification") == "ACTION"
        assert res.get("intent_type") == "open_file"
        plan = res.get("plan", [])
        assert len(plan) == 1
        assert plan[0].get("action") == "open_file"
        assert "quarterly_report.pdf" in plan[0].get("target")
