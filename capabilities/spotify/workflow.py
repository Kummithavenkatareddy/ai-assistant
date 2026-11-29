"""
Canonical Spotify Playback Workflow State Machine for Sam V2.
Consolidated into workflows/spotify/workflow.py during Phase E3.

States:
- INIT
- LAUNCHING_APP
- VERIFYING_APP_READY (Verifies window & UI readiness; do NOT assume process launch alone is sufficient!)
- SEARCHING_TRACK
- TRIGGERING_PLAYBACK
- VERIFYING_PLAYBACK
- COMPLETED
- FAILED
- CANCELLED
- PAUSED
- INTERRUPTED
"""

from __future__ import annotations

from typing import Optional, Dict, Any, Set

from workflows.base.state_machine import (
    BaseWorkflowStateMachine,
    WorkflowType,
    InvalidWorkflowTransitionError,
)


class SpotifyWorkflowStateMachine(BaseWorkflowStateMachine):
    """
    Explicit State Machine for Spotify Playback:
    Guarantees deterministic multi-step state transitions and verification gating.
    """

    TRANSITIONS = {
        "INIT": {"LAUNCHING_APP"},
        "LAUNCHING_APP": {"VERIFYING_APP_READY", "FAILED"},
        "VERIFYING_APP_READY": {"SEARCHING_TRACK", "TRIGGERING_PLAYBACK", "FAILED"},
        "SEARCHING_TRACK": {"TRIGGERING_PLAYBACK", "FAILED"},
        "TRIGGERING_PLAYBACK": {"VERIFYING_PLAYBACK", "FAILED", "COMPLETED"},
        "VERIFYING_PLAYBACK": {"COMPLETED", "FAILED"},
        "PAUSED": {"LAUNCHING_APP", "VERIFYING_APP_READY", "SEARCHING_TRACK", "TRIGGERING_PLAYBACK"},
        "INTERRUPTED": {"LAUNCHING_APP", "VERIFYING_APP_READY", "SEARCHING_TRACK", "TRIGGERING_PLAYBACK"},
        "COMPLETED": set(),
        "FAILED": set(),
        "CANCELLED": set(),
    }

    def __init__(
        self,
        workflow_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        query: Optional[str] = None,
    ) -> None:
        slots = {}
        if query:
            slots["query"] = query

        super().__init__(
            workflow_id=workflow_id,
            goal_id=goal_id,
            session_id=session_id,
            workflow_type=WorkflowType.SPOTIFY,
            initial_state="INIT",
            slots=slots,
        )
        self.query = query
        self.transition_to("LAUNCHING_APP", reason="SPOTIFY_WORKFLOW_INITIALIZED")

    def get_allowed_transitions(self) -> Set[str]:
        return self.TRANSITIONS.get(self.current_state, set())

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        if self.current_state == "LAUNCHING_APP":
            return {"action": "open_app", "target": "spotify"}
        elif self.current_state == "SEARCHING_TRACK":
            return {"action": "spotify_search", "query": self.query}
        elif self.current_state == "TRIGGERING_PLAYBACK":
            return {"action": "spotify_play", "query": self.query}
        return None

    def on_app_launched(self) -> None:
        """Step 1 complete: Process/window launch attempted -> must verify UI readiness."""
        self.transition_to("VERIFYING_APP_READY", reason="APP_LAUNCH_ATTEMPTED")

    def verify_app_ready(self, window_ready: bool, player_ready: bool) -> bool:
        """
        Explicit verification constraint:
        Do NOT assume opening a process/window means the application is ready for playback.
        Both window focus and player UI readiness must be verified.
        """
        if self.current_state != "VERIFYING_APP_READY":
            raise InvalidWorkflowTransitionError(f"Cannot verify app ready from state '{self.current_state}'")

        if window_ready and player_ready:
            if self.query:
                self.transition_to("SEARCHING_TRACK", reason="APP_READY_SEARCHING_QUERY")
            else:
                self.transition_to("TRIGGERING_PLAYBACK", reason="APP_READY_TRIGGERING_PLAYBACK")
            return True
        else:
            self.fail(error="SPOTIFY_UI_NOT_READY")
            return False

    def on_playback_triggered(self) -> None:
        self.transition_to("VERIFYING_PLAYBACK", reason="PLAYBACK_TRIGGERED")

    def verify_playback(self, is_playing: bool) -> bool:
        if is_playing:
            self.complete(result={"status": "PLAYING", "query": self.query})
            return True
        else:
            self.fail(error="PLAYBACK_VERIFICATION_FAILED")
            return False


__all__ = ["SpotifyWorkflowStateMachine"]
