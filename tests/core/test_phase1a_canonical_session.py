"""
Phase 1A Validation Suite: Canonical Continuous Session Contract.

Tests:
1. Canonical session creation & identity (session_id -> conversation_id relationship).
2. Turn creation and sequential turn_index increment.
3. Provider-independent message representation (normalized schema).
4. Configurable bounded rolling history.
5. Active task reference and pending interaction tracking.
6. Session multi-turn continuity integrated with ConversationSession.
7. Legacy ConversationManager identity alignment (no split conversation_id).
8. Provider-agnostic serialization (to_dict).
"""

import time
import pytest
from unittest.mock import MagicMock, patch
import numpy as np

from interaction.sessions.context import SessionContext, TurnContext
from interaction.sessions.manager import SessionManager, get_session_manager, reset_session_manager
from interaction.voice.session import ConversationSession, ConversationSessionState
from interaction.conversation.manager import ConversationManager


@pytest.fixture(autouse=True)
def clean_session_manager():
    """Ensure clean session manager singleton between tests."""
    reset_session_manager()
    yield
    reset_session_manager()


class TestPhase1ACanonicalSession:

    def test_01_session_creation_and_identity_relationship(self):
        """A single live voice session has one canonical identity: session_id -> conversation_id."""
        # Auto-generated ID
        ctx = SessionContext(session_id="sess_test_101")
        assert ctx.session_id == "sess_test_101"
        assert ctx.conversation_id == "conv_sess_test_101"
        assert ctx.turn_index == 0
        assert ctx.current_state == "IDLE"
        assert ctx.created_at > 0
        assert ctx.last_activity_at == ctx.created_at

        # Explicit conversation_id preserves linkage
        ctx_custom = SessionContext(session_id="sess_abc", conversation_id="conv_custom_456")
        assert ctx_custom.session_id == "sess_abc"
        assert ctx_custom.conversation_id == "conv_custom_456"

        # Via SessionManager
        sm = SessionManager()
        sess = sm.create_session(session_id="sess_manager_1")
        assert sess.session_id == "sess_manager_1"
        assert sess.conversation_id == "conv_sess_manager_1"
        assert sm.get_session("sess_manager_1") is sess

    def test_02_singleton_session_manager_access(self):
        """get_session_manager returns thread-safe persistent instance."""
        sm1 = get_session_manager()
        sm2 = get_session_manager()
        assert sm1 is sm2
        s = sm1.get_or_create_session("sess_singleton")
        assert sm2.get_session("sess_singleton") is s

    def test_03_turn_creation_and_index_increment(self):
        """Turns increment turn_index sequentially and track lifecycle timestamps."""
        session = SessionContext(session_id="sess_turns")

        turn1 = session.create_turn(
            user_transcript="Hello Buddy",
            normalized_transcript="hello buddy",
            source="VOICE",
        )
        assert turn1.turn_index == 1
        assert session.turn_index == 1
        assert turn1.user_transcript == "Hello Buddy"
        assert turn1.normalized_transcript == "hello buddy"
        assert turn1.completed is False
        assert turn1.started_at > 0
        assert len(session.turns) == 1

        # Complete turn 1
        comp1 = session.complete_turn(
            turn_id=turn1.turn_id,
            response_text="Hello! How can I help?",
            response_status="COMPLETED",
        )
        assert comp1 is turn1
        assert turn1.completed is True
        assert turn1.response_text == "Hello! How can I help?"
        assert turn1.response_status == "COMPLETED"
        assert turn1.completed_at is not None

        # Turn 2
        turn2 = session.create_turn(
            user_transcript="What is the weather today?",
            normalized_transcript="what is the weather today",
            source="VOICE",
        )
        assert turn2.turn_index == 2
        assert session.turn_index == 2
        assert len(session.turns) == 2
        assert session.get_recent_turns(limit=1)[0].turn_id == turn2.turn_id

    def test_04_provider_independent_message_representation(self):
        """History uses normalized Buddy-level event schema rather than provider-specific objects."""
        session = SessionContext(session_id="sess_hist")

        # User message
        msg_user = session.add_history_message(
            role="user",
            content="What is a deadlock?",
            turn_id="turn_1",
        )
        assert msg_user["role"] == "user"
        assert msg_user["content"] == "What is a deadlock?"
        assert msg_user["turn_id"] == "turn_1"
        assert isinstance(msg_user["timestamp"], float)
        assert isinstance(msg_user["metadata"], dict)

        # Assistant response
        msg_asst = session.add_history_message(
            role="assistant",
            content="A deadlock occurs when two processes wait indefinitely for each other.",
            turn_id="turn_1",
        )
        assert msg_asst["role"] == "assistant"

        # Task turns
        msg_req = session.add_history_message(
            role="task_request",
            content="Open VS Code",
            turn_id="turn_2",
            metadata={"app": "vscode"},
        )
        assert msg_req["role"] == "task_request"
        assert msg_req["metadata"] == {"app": "vscode"}

        msg_res = session.add_history_message(
            role="task_result",
            content="VS Code launched successfully",
            turn_id="turn_2",
            metadata={"status": "success"},
        )
        assert msg_res["role"] == "task_result"

        # Verify filtering
        user_only = session.get_history(roles=["user"])
        assert len(user_only) == 1
        assert user_only[0]["content"] == "What is a deadlock?"

        all_hist = session.get_history()
        assert len(all_hist) == 4

    def test_05_configurable_bounded_rolling_history(self):
        """History is bounded by max_history_messages using FIFO eviction."""
        session = SessionContext(session_id="sess_bounded", max_history_messages=4)

        for i in range(10):
            session.add_history_message(role="user", content=f"Message {i}")

        history = session.get_history()
        assert len(history) == 4
        # Oldest evicted; remaining messages are 6, 7, 8, 9
        assert [m["content"] for m in history] == [
            "Message 6",
            "Message 7",
            "Message 8",
            "Message 9",
        ]

    def test_06_active_task_reference_and_pending_interaction(self):
        """Tracks active task ID and pending interactions/confirmations cleanly."""
        session = SessionContext(session_id="sess_tasks")
        assert session.active_task_id is None

        # Turn linked to a task
        turn = session.create_turn(user_transcript="Run security scan")
        session.complete_turn(
            turn_id=turn.turn_id,
            response_text="Started security scan",
            response_status="TASK_QUEUED",
            task_id="task_sec_999",
        )
        assert session.active_task_id == "task_sec_999"
        assert "task_sec_999" in session.active_task_ids

        # Pending interaction / confirmation
        conf_id = session.add_pending_confirmation(
            task_id="task_sec_999",
            graph_id="graph_sec_1",
            action_name="delete_files",
            details={"path": "C:/temp/junk"},
        )
        assert session.get_active_confirmation()["action_name"] == "delete_files"
        resolved = session.clear_pending_confirmation(conf_id)
        assert resolved["action_name"] == "delete_files"
        assert session.get_active_confirmation() is None

    def test_07_conversation_session_references_canonical_session_context(self):
        """ConversationSession references SessionContext without owning a separate history container."""
        custom_ctx = SessionContext(session_id="sess_voice_live")
        conv_session = ConversationSession(session_context=custom_ctx)

        # Identity linkage
        assert conv_session.session_id == custom_ctx.session_id
        assert conv_session.conversation_id == custom_ctx.conversation_id
        assert conv_session.session_context is custom_ctx

        # State synchronization
        conv_session._set_state(ConversationSessionState.ACTIVE_LISTENING)
        assert custom_ctx.current_state == "ACTIVE_LISTENING"

        conv_session._set_state(ConversationSessionState.SPEAKING)
        assert custom_ctx.current_state == "SPEAKING"

        # Conversation history property delegates to canonical context
        custom_ctx.add_history_message("user", "Hello from voice")
        assert conv_session.conversation_history == custom_ctx.conversation_history
        assert len(conv_session.conversation_history) == 1
        assert conv_session.conversation_history[0]["content"] == "Hello from voice"

    def test_08_session_survives_multiple_voice_turns(self):
        """SessionContext accumulates turns across multiple voice interactions."""
        submitted_turns = []

        def mock_sink(text, meta):
            submitted_turns.append((text, meta))
            return meta.get("request_id", "req-1")

        session_ctx = SessionContext(session_id="sess_multi_turn_voice")
        conv_session = ConversationSession(
            session_context=session_ctx,
            agent_input_sink=mock_sink,
            audio_input_runtime=MagicMock(),
            wake_detector=MagicMock(),
        )
        assert conv_session.start() is True

        mock_stt = MagicMock()
        conv_session.stt_router.get_provider = MagicMock(return_value=mock_stt)

        # Activate
        with patch("interaction.voice.speak.speak"):
            conv_session.activate()

        # Voice Turn 1
        mock_stt.transcribe.return_value = "What is the capital of France?"
        conv_session._set_state(ConversationSessionState.INPUT_READY)
        conv_session._process_turn_async(np.zeros(1280, dtype=np.float32))

        assert len(submitted_turns) == 1
        meta1 = submitted_turns[0][1]
        assert meta1["session_id"] == session_ctx.session_id
        assert meta1["conversation_id"] == session_ctx.conversation_id
        assert meta1["session_context"] is session_ctx
        assert session_ctx.turn_index == 1
        assert session_ctx.turns[0].user_transcript == "What is the capital of France?"

        # Assistant speaks response and completes
        conv_session.notify_tts_completed()
        assert session_ctx.turns[0].completed is True

        # Voice Turn 2
        mock_stt.transcribe.return_value = "And what is its population?"
        conv_session._set_state(ConversationSessionState.INPUT_READY)
        conv_session._process_turn_async(np.zeros(1280, dtype=np.float32))

        assert len(submitted_turns) == 2
        assert session_ctx.turn_index == 2
        assert session_ctx.turns[1].user_transcript == "And what is its population?"
        conv_session.notify_tts_completed()
        assert session_ctx.turns[1].completed is True

        conv_session.stop()
        assert session_ctx.current_state == "IDLE"

    def test_09_legacy_conversation_manager_identity_alignment(self):
        """ConversationManager aligns with canonical session conversation_id and populates history."""
        sm = get_session_manager()
        sess = sm.create_session(session_id="sess_legacy_sync")

        cm = ConversationManager()
        # Mock process_message to avoid heavy LLM calls
        cm.process_message = MagicMock(return_value={"response": "Paris is the capital."})

        resp = cm.handle_message("What is Paris?", session_id=sess.session_id)
        assert resp == "Paris is the capital."

        # Verify unified identity
        assert cm.conversation_id == sess.conversation_id

        # Verify history committed to canonical SessionContext
        hist = sess.get_history()
        assert len(hist) == 2
        assert hist[0]["role"] == "user"
        assert hist[0]["content"] == "What is Paris?"
        assert hist[1]["role"] == "assistant"
        assert hist[1]["content"] == "Paris is the capital."

    def test_10_canonical_serialization(self):
        """SessionContext.to_dict() outputs clean provider-independent data."""
        ctx = SessionContext(session_id="sess_serial")
        ctx.create_turn(user_transcript="Ping")
        ctx.complete_turn(turn_id=ctx.turns[0].turn_id, response_text="Pong")

        d = ctx.to_dict()
        assert d["session_id"] == "sess_serial"
        assert d["conversation_id"] == "conv_sess_serial"
        assert d["turn_index"] == 1
        assert d["turns_count"] == 1
        assert len(d["conversation_history"]) == 2
        assert d["conversation_history"][0]["role"] == "user"
        assert d["conversation_history"][1]["role"] == "assistant"
