"""
Session Manager for Sam V2.

Maintains active sessions, turns, context boundaries, and pending confirmations
across continuous multi-turn conversations.
"""

from __future__ import annotations

import logging
import threading
from typing import Dict, List, Optional, Any

from contracts.execution_identity import generate_session_id, generate_turn_id
from interaction.sessions.context import SessionContext, TurnContext

logger = logging.getLogger("SAM.V2.SessionManager")


class SessionManager:
    """
    Manages session lifetimes, turn lifecycles, and context windows for Sam V2.
    Thread-safe.
    """

    def __init__(self, default_session_id: Optional[str] = None):
        self._lock = threading.RLock()
        self._sessions: Dict[str, SessionContext] = {}
        self._active_session_id: str = default_session_id or generate_session_id()
        # Initialize default session
        self.get_or_create_session(self._active_session_id)

    @property
    def active_session_id(self) -> str:
        with self._lock:
            return self._active_session_id

    def create_session(
        self,
        session_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SessionContext:
        """Create a new session and set as active."""
        sid = session_id or generate_session_id()
        ctx = SessionContext(
            session_id=sid,
            conversation_id=conversation_id or "",
            metadata=metadata or {},
        )
        with self._lock:
            self._sessions[sid] = ctx
            self._active_session_id = sid
        logger.info(f"Created session {sid}")
        return ctx

    def get_session(self, session_id: Optional[str] = None) -> Optional[SessionContext]:
        """Get an existing session by ID or active session."""
        with self._lock:
            sid = session_id or self._active_session_id
            return self._sessions.get(sid)

    def get_or_create_session(
        self,
        session_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> SessionContext:
        """Get existing session or create (and restore persisted history without LLM calls) if missing."""
        with self._lock:
            sid = session_id or self._active_session_id
            if sid not in self._sessions:
                ctx = SessionContext(
                    session_id=sid,
                    conversation_id=conversation_id or "",
                )
                self._restore_persisted_session_locked(ctx)
                self._sessions[sid] = ctx
            return self._sessions[sid]

    def _restore_persisted_session_locked(self, ctx: SessionContext) -> None:
        """Best-effort zero-LLM session history restoration from SQLite conversation_sessions."""
        try:
            from persistence.database import resolve_memory_database_path  # noqa: PLC0415
            db_path = resolve_memory_database_path()
            if not db_path:
                return
            from memory.layered_memory_manager import get_layered_memory_manager  # noqa: PLC0415
            lm = get_layered_memory_manager()
            saved = lm.get_conversation_session(ctx.session_id)
            if not saved:
                return
            if saved.conversation_id and not ctx.conversation_id:
                ctx.conversation_id = saved.conversation_id
            if saved.turns:
                for entry in saved.turns[-20:]:
                    if isinstance(entry, dict) and entry.get("content"):
                        ctx.add_history_message(
                            role=str(entry.get("role", "user")),
                            content=str(entry.get("content", "")),
                            turn_id=str(entry.get("turn_id") or "") or None,
                            timestamp=entry.get("timestamp"),
                        )
                ctx.metadata["restored_from_db"] = True
                ctx.metadata["restored_turns_count"] = len(ctx.conversation_history)
                ctx.metadata["active_topic"] = saved.active_topic
        except Exception:
            pass

    @staticmethod
    def _persist_turn_to_store(session: SessionContext, turn: TurnContext) -> None:
        """Persists user/assistant turn messages cleanly to LayeredMemoryManager without LLM calls."""
        try:
            from persistence.database import resolve_memory_database_path  # noqa: PLC0415
            db_path = resolve_memory_database_path()
            if not db_path:
                return
            from memory.layered_memory_manager import get_layered_memory_manager  # noqa: PLC0415
            lm = get_layered_memory_manager()
            u_text = (turn.normalized_transcript or turn.user_transcript or turn.user_input or "").strip()
            if u_text:
                lm.record_conversation_turn(
                    session_id=session.session_id,
                    conversation_id=session.conversation_id or "default",
                    role="user",
                    content=u_text[:800],
                    active_topic=str(session.metadata.get("active_topic", "General")),
                )
            if turn.response_text:
                lm.record_conversation_turn(
                    session_id=session.session_id,
                    conversation_id=session.conversation_id or "default",
                    role="assistant",
                    content=str(turn.response_text)[:800],
                    active_topic=str(session.metadata.get("active_topic", "General")),
                )
        except Exception:
            pass

    def start_turn(
        self,
        user_input: str,
        session_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        source: str = "TEXT",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TurnContext:
        """Start a new turn in the given session."""
        with self._lock:
            session = self.get_or_create_session(session_id)
            turn = session.create_turn(
                user_input=user_input,
                correlation_id=correlation_id,
                turn_id=turn_id,
                source=source,
                metadata=metadata,
            )
            return turn

    def complete_turn(
        self,
        turn_id: str,
        response_text: str = "",
        response_status: str = "COMPLETED",
        task_id: Optional[str] = None,
        graph_id: Optional[str] = None,
        session_id: Optional[str] = None,
        commit_to_history: bool = True,
    ) -> Optional[TurnContext]:
        """Complete a turn and store its final response and status."""
        with self._lock:
            session = self.get_session(session_id)
            if not session:
                return None
            turn = session.complete_turn(
                turn_id=turn_id,
                response_text=response_text,
                response_status=response_status,
                task_id=task_id,
                graph_id=graph_id,
                commit_to_history=commit_to_history,
            )
            if turn is not None and commit_to_history:
                self._persist_turn_to_store(session, turn)
            return turn

    def create_generation(self, session_id: str, turn_id: str) -> Tuple[str, Any]:
        """Creates and tracks a new active generation for the session."""
        with self._lock:
            session = self.get_or_create_session(session_id)
            return session.create_generation(turn_id)

    def invalidate_generation(self, session_id: str, turn_id: Optional[str] = None, reason: str = "Barge-in detected") -> None:
        """Invalidates active generation and requests cooperative cancellation."""
        with self._lock:
            session = self.get_session(session_id)
            if session:
                session.invalidate_generation(turn_id, reason)

    def is_generation_valid(self, session_id: str, turn_id: str, generation_id: Optional[str] = None) -> bool:
        """Authoritatively verifies whether a generated response is still current and valid."""
        with self._lock:
            session = self.get_session(session_id)
            if not session:
                return False
            return session.is_generation_valid(turn_id, generation_id)

    def register_graph(self, session_id: str, graph_id: str) -> None:
        """Track an active TaskGraph executing for the session."""
        with self._lock:
            session = self.get_or_create_session(session_id)
            if graph_id not in session.active_graph_ids:
                session.active_graph_ids.append(graph_id)

    def unregister_graph(self, session_id: str, graph_id: str) -> None:
        """Remove a completed or cancelled TaskGraph."""
        with self._lock:
            session = self.get_session(session_id)
            if session and graph_id in session.active_graph_ids:
                session.active_graph_ids.remove(graph_id)

    def add_pending_confirmation(
        self,
        session_id: str,
        task_id: str,
        graph_id: str,
        action_name: str,
        details: Dict[str, Any],
        confirmation_id: Optional[str] = None,
    ) -> str:
        """Register a pending confirmation request for a task."""
        with self._lock:
            session = self.get_or_create_session(session_id)
            return session.add_pending_confirmation(
                task_id=task_id,
                graph_id=graph_id,
                action_name=action_name,
                details=details,
                confirmation_id=confirmation_id,
            )

    def get_active_confirmation(
        self, session_id: Optional[str] = None, confirmation_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Retrieve active pending confirmation."""
        with self._lock:
            session = self.get_session(session_id)
            if not session:
                return None
            return session.get_active_confirmation(confirmation_id)

    def resolve_confirmation(
        self,
        session_id: Optional[str] = None,
        confirmation_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Pop and clear the resolved confirmation."""
        with self._lock:
            session = self.get_session(session_id)
            if not session:
                return None
            return session.clear_pending_confirmation(confirmation_id)

    def record_tool_result(
        self,
        session_id: str,
        tool_name: str,
        output: Any,
        status: str = "success",
    ) -> None:
        """Record a tool execution result into session history."""
        with self._lock:
            session = self.get_or_create_session(session_id)
            session.record_tool_result(tool_name, output, status)


_global_session_manager: Optional[SessionManager] = None
_session_manager_lock = threading.Lock()


def get_session_manager() -> SessionManager:
    """Returns thread-safe singleton SessionManager instance."""
    global _global_session_manager
    if _global_session_manager is None:
        with _session_manager_lock:
            if _global_session_manager is None:
                _global_session_manager = SessionManager()
    return _global_session_manager


def reset_session_manager() -> None:
    """Resets singleton SessionManager instance (primarily for testing)."""
    global _global_session_manager
    with _session_manager_lock:
        _global_session_manager = None


def set_session_manager(manager: Optional[SessionManager]) -> None:
    """Explicitly binds the process-wide SessionManager singleton (used by bootstrap)."""
    global _global_session_manager
    with _session_manager_lock:
        _global_session_manager = manager
