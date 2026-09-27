"""
Explicit Workflow State Machines for Sam.
Base implementations migrated to workflows/base/state_machine.py during Phase E8.
"""

from __future__ import annotations

import time
import uuid
from typing import Optional, Dict, Any, List, Tuple, Set

from logs.logger import logger
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from core.task_context import TaskContext
from workflows.base.state_machine import (
    InvalidWorkflowTransitionError,
    WorkflowType,
    WorkflowOutcomeStatus,
    WorkflowOutcome,
    BaseWorkflowStateMachine,
)


class BrowserSearchWorkflowStateMachine(BaseWorkflowStateMachine):
    """
    Explicit State Machine for Browser & Search:
    States:
    - INIT
    - LAUNCHING_BROWSER
    - VERIFYING_BROWSER_READY
    - NAVIGATING_OR_SEARCHING
    - VERIFYING_PAGE_LOAD
    - COMPLETED
    - FAILED
    - CANCELLED
    - PAUSED
    - INTERRUPTED
    """

    TRANSITIONS = {
        "INIT": {"LAUNCHING_BROWSER"},
        "LAUNCHING_BROWSER": {"VERIFYING_BROWSER_READY", "FAILED"},
        "VERIFYING_BROWSER_READY": {"NAVIGATING_OR_SEARCHING", "FAILED"},
        "NAVIGATING_OR_SEARCHING": {"VERIFYING_PAGE_LOAD", "FAILED", "COMPLETED"},
        "VERIFYING_PAGE_LOAD": {"COMPLETED", "FAILED"},
        "PAUSED": {"LAUNCHING_BROWSER", "VERIFYING_BROWSER_READY", "NAVIGATING_OR_SEARCHING"},
        "INTERRUPTED": {"LAUNCHING_BROWSER", "VERIFYING_BROWSER_READY", "NAVIGATING_OR_SEARCHING"},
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
        url: Optional[str] = None,
    ) -> None:
        slots = {}
        if query:
            slots["query"] = query
        if url:
            slots["url"] = url

        super().__init__(
            workflow_id=workflow_id,
            goal_id=goal_id,
            session_id=session_id,
            workflow_type=WorkflowType.BROWSER_SEARCH,
            initial_state="INIT",
            slots=slots,
        )
        self.query = query
        self.url = url
        self.transition_to("LAUNCHING_BROWSER", reason="BROWSER_WORKFLOW_INITIALIZED")

    def get_allowed_transitions(self) -> Set[str]:
        return self.TRANSITIONS.get(self.current_state, set())

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        if self.current_state == "LAUNCHING_BROWSER":
            return {"action": "open_app", "target": "chrome"}
        elif self.current_state == "NAVIGATING_OR_SEARCHING":
            if self.url:
                return {"action": "browser_open", "url": self.url}
            return {"action": "browser_search", "query": self.query}
        return None

    def on_browser_launched(self) -> None:
        self.transition_to("VERIFYING_BROWSER_READY", reason="BROWSER_LAUNCH_ATTEMPTED")

    def verify_browser_ready(self, browser_ready: bool) -> bool:
        if browser_ready:
            self.transition_to("NAVIGATING_OR_SEARCHING", reason="BROWSER_READY_PROCEEDING")
            return True
        else:
            self.fail(error="BROWSER_NOT_READY")
            return False

    def on_navigation_attempted(self) -> None:
        self.transition_to("VERIFYING_PAGE_LOAD", reason="NAVIGATION_ATTEMPTED")

    def verify_page_load(self, page_loaded: bool) -> bool:
        if page_loaded:
            self.complete(result={"status": "LOADED", "query": self.query, "url": self.url})
            return True
        else:
            self.fail(error="PAGE_LOAD_VERIFICATION_FAILED")
            return False


# Compatibility re-export for canonical workflows migrated in Phase E
def __getattr__(name: str):
    if name == "SpotifyWorkflowStateMachine":
        from workflows.spotify.workflow import SpotifyWorkflowStateMachine
        return SpotifyWorkflowStateMachine
    if name == "WhatsAppWorkflowStateMachine":
        from workflows.whatsapp.workflow import WhatsAppWorkflowStateMachine
        return WhatsAppWorkflowStateMachine
    if name == "BrowserSearchWorkflowStateMachine":
        from workflows.browser.workflow import BrowserSearchWorkflowStateMachine
        return BrowserSearchWorkflowStateMachine
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = [
    "InvalidWorkflowTransitionError",
    "WorkflowType",
    "WorkflowOutcomeStatus",
    "WorkflowOutcome",
    "BaseWorkflowStateMachine",
    "BrowserSearchWorkflowStateMachine",
]
