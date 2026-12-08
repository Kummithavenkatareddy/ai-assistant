"""
Canonical Browser Search Workflow State Machine for Sam V2.
Consolidated into workflows/browser/workflow.py during Phase E5.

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

CRITICAL ARCHITECTURAL BOUNDARY:
- Inherits from workflows.base.state_machine.BaseWorkflowStateMachine.
- No LLM dependency in state machine transitions.
- No second scheduler/router.
"""

from __future__ import annotations

from typing import Optional, Dict, Any, Set

from workflows.base.state_machine import (
    BaseWorkflowStateMachine,
    WorkflowType,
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


__all__ = ["BrowserSearchWorkflowStateMachine"]
