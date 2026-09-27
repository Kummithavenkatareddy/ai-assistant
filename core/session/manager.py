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
from core.session.context import SessionContext, TurnContext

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

    def create_session(self, session_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None) -> SessionContext:
        """Create a new session and set as active."""
        sid = session_id or generate_session_id()
        ctx = SessionContext(session_id=sid, metadata=metadata or {})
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

    def get_or_create_session(self, session_id: Optional[str] = None) -> SessionContext:
        """Get existing session or create if missing."""
        with self._lock:
            sid = session_id or self._active_session_id
            if sid not in self._sessions:
                self._sessions[sid] = SessionContext(session_id=sid)
            return self._sessions[sid]

    def start_turn(
        self,
        user_input: str,
        session_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> TurnContext:
        """Start a new turn in the given session."""
        with self._lock:
            session = self.get_or_create_session(session_id)
            turn = session.create_turn(user_input=user_input, correlation_id=correlation_id)
            return turn

    def complete_turn(
        self,
        turn_id: str,
        response_text: str = "",
        graph_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> Optional[TurnContext]:
        """Complete a turn and store its final response."""
        with self._lock:
            session = self.get_session(session_id)
            if not session:
                return None
            for turn in session.recent_turns:
                if turn.turn_id == turn_id:
                    turn.completed = True
                    turn.response_text = response_text
                    if graph_id:
                        turn.graph_id = graph_id
                    return turn
            return None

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
