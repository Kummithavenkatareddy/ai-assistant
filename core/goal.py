import uuid
import threading
from enum import Enum
from typing import Optional, List, Dict, Any
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class GoalResult:
    """Authoritative goal-level execution and verification result."""
    goal_id: str
    status: str  # VERIFIED | COMPLETED | FAILED | WAITING_FOR_USER | CANCELLED
    intent: str = ""
    requested_query: str = ""
    completed_tasks: List[str] = field(default_factory=list)
    failed_tasks: List[str] = field(default_factory=list)
    verification: Dict[str, Any] = field(default_factory=dict)
    artifacts: Dict[str, Any] = field(default_factory=dict)
    details: str = ""
    timestamp: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "status": self.status,
            "intent": self.intent,
            "requested_query": self.requested_query,
            "completed_tasks": list(self.completed_tasks),
            "failed_tasks": list(self.failed_tasks),
            "verification": dict(self.verification),
            "artifacts": dict(self.artifacts),
            "details": self.details,
            "timestamp": self.timestamp,
        }


class GoalStatus(str, Enum):
    """Lifecycle status enumeration for goals."""
    QUEUED = "QUEUED"
    PENDING = "PENDING"
    WAITING_CONFIRMATION = "WAITING_CONFIRMATION"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    WAITING_FOR_CONTACT_SELECTION = "WAITING_FOR_CONTACT_SELECTION"
    WAITING = "WAITING"
    PAUSED = "PAUSED"
    SUCCEEDED = "SUCCEEDED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    # Transient sentinel: worker thread is still alive after supervisor timeout.
    # Goal must NOT be published as FAILED while in this state.
    ACTION_IN_PROGRESS = "ACTION_IN_PROGRESS"


class ExecutionContext:
    """Snapshot of environment context at the time of Goal execution."""
    def __init__(self) -> None:
        self.focused_window: str = ""
        self.active_application: str = ""
        self.browser_tab: str = ""
        self.browser_url: str = ""
        self.visual_grounding: List[Dict[str, Any]] = []
        self.interaction_history: List[str] = []
        self.last_completed_task: Optional[str] = None
        self.last_successful_click: Optional[Dict[str, int]] = None
        self.last_focused_window: Optional[str] = None
        self.last_browser_tab: Optional[str] = None
        self.last_search: Optional[str] = None
        self.current_page: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "focused_window": self.focused_window,
            "active_application": self.active_application,
            "browser_tab": self.browser_tab,
            "browser_url": self.browser_url,
            "visual_grounding": self.visual_grounding,
            "interaction_history": self.interaction_history,
            "last_completed_task": self.last_completed_task,
            "last_successful_click": self.last_successful_click,
            "last_focused_window": self.last_focused_window,
            "last_browser_tab": self.last_browser_tab,
            "last_search": self.last_search,
            "current_page": self.current_page
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutionContext":
        ctx = cls()
        ctx.focused_window = data.get("focused_window", "")
        ctx.active_application = data.get("active_application", "")
        ctx.browser_tab = data.get("browser_tab", "")
        ctx.browser_url = data.get("browser_url", "")
        ctx.visual_grounding = data.get("visual_grounding", [])
        ctx.interaction_history = data.get("interaction_history", [])
        ctx.last_completed_task = data.get("last_completed_task")
        ctx.last_successful_click = data.get("last_successful_click")
        ctx.last_focused_window = data.get("last_focused_window")
        ctx.last_browser_tab = data.get("last_browser_tab")
        ctx.last_search = data.get("last_search")
        ctx.current_page = data.get("current_page")
        return ctx


class Goal:
    """Represents a discrete goal, holding its execution state, active lock, and queue of tasks."""
    def __init__(
        self,
        goal_text: str,
        plan: Optional[List[Dict[str, Any]]] = None,
        parent_id: Optional[str] = None,
        priority: int = 0,
        dependencies: Optional[List[str]] = None,
        required_resources: Optional[List[str]] = None,
        goal_id: Optional[str] = None,
        status: Optional[str] = None,
        request_id: Optional[str] = None,
        deterministic_response: Optional[str] = None,
        intent: Optional[str] = None,
        requested_query: Optional[str] = None,
    ) -> None:
        self.goal_id: str = goal_id or str(uuid.uuid4())
        self.request_id: Optional[str] = request_id
        self.goal_text: str = goal_text
        self.parent_id: Optional[str] = parent_id
        self.priority: int = priority
        self.status: str = status or GoalStatus.QUEUED
        self.deterministic_response: Optional[str] = deterministic_response
        self.intent: Optional[str] = intent
        self.requested_query: Optional[str] = requested_query
        self.artifacts: Dict[str, Any] = {}

        self.dependencies: List[str] = dependencies or []
        self.required_resources: List[str] = required_resources or []
        
        self.task_queue: List[Any] = plan or []
        self.completed_tasks: List[Any] = []
        self.failed_tasks: List[Any] = []
        self.current_step: Optional[str] = None
        self.retry_count: int = 0
        self.estimated_progress: float = 0.0
        self.reasoning_summary: str = ""
        self.pending_question: Optional[str] = None
        self.waiting_for: Optional[str] = None
        self.waiting_candidates: List[str] = []
        self.execution_results: List[Dict[str, Any]] = []
        self.verified: bool = False

        # Tail-callback support: track the live worker thread and its shared result
        # container when execute_step hands off to a detached TailCallback thread.
        self._active_worker_thread: Optional[threading.Thread] = None
        self._active_worker_result: Dict[str, Any] = {}

        self.execution_owner: str = "FOREGROUND"
        self.terminal_reported: bool = False
        self.terminal_at: Optional[float] = None

        self.execution_context: ExecutionContext = ExecutionContext()
        self.lock: threading.Lock = threading.Lock()
        self.completion_event: threading.Event = threading.Event()

    def build_goal_result(self) -> GoalResult:
        """
        Builds the authoritative goal result capturing structured artifacts,
        verification status per required milestone, and strict goal completion criteria.
        """
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        has_results = bool(self.execution_results)
        last_res = self.execution_results[-1] if has_results else {}

        # 1. Determine intent
        intent = self.intent or ""
        if not intent:
            all_actions = [str(r.get("action", "")) for r in self.execution_results if isinstance(r, dict)]
            if any("spotify" in a and ("play" in a or "search" in a) for a in all_actions):
                intent = "spotify_compound_play"
            elif any("whatsapp" in a for a in all_actions):
                intent = "whatsapp_send"
            elif len(all_actions) == 1 and ("open_app" in all_actions[0] or "launch" in all_actions[0]):
                intent = "open_app"
            else:
                intent = "generic_action"

        # 2. Extract requested query
        query = self.requested_query or ""
        if not query:
            for r in self.execution_results:
                if isinstance(r, dict) and r.get("query"):
                    query = str(r["query"])
                    break
        if not query:
            import re
            m = re.search(r'\bplay\s+(.+?)(?:\s+(?:on|in)\s+spotify|\s+songs?|$)', self.goal_text, re.IGNORECASE)
            if m:
                query = m.group(1).strip()

        # 3. Aggregate verification checks
        verif: Dict[str, Any] = {}
        for r in self.execution_results:
            if not isinstance(r, dict):
                continue
            act = str(r.get("action", ""))
            v_ok = bool(r.get("verified", False))
            if "open_app" in act or "launch" in act or "desktop" in act:
                verif["spotify_ready"] = bool(verif.get("spotify_ready", False) or v_ok or r.get("success", False))
            if "search" in act:
                verif["search_verified"] = bool(verif.get("search_verified", False) or v_ok)
            if "play" in act:
                verif["playback_verified"] = bool(verif.get("playback_verified", False) or v_ok)

        # 4. Aggregate artifacts
        artifacts = dict(self.artifacts)
        for r in self.execution_results:
            if not isinstance(r, dict):
                continue
            data = r.get("data") if isinstance(r.get("data"), dict) else {}
            if data.get("selected_result") and not artifacts.get("selected_track"):
                artifacts["selected_track"] = data["selected_result"]
            if data.get("selected_track") and not artifacts.get("selected_track"):
                artifacts["selected_track"] = data["selected_track"]
            if data.get("playing_track"):
                artifacts["playing_track"] = data["playing_track"]
            if data.get("playing") is not None:
                artifacts["playing"] = data["playing"]

        # 5. Strict verification criteria check (Requirement 5)
        is_completed_status = self.status in (
            GoalStatus.SUCCEEDED, GoalStatus.COMPLETED, GoalStatus.RUNNING,
            "SUCCEEDED", "COMPLETED", "RUNNING"
        )
        no_remaining_queue = len(self.task_queue) == 0
        has_failures = bool(self.failed_tasks)

        if intent in ("spotify_compound_play", "spotify_play"):
            # Criteria: playback must be verified
            req_playback = verif.get("playback_verified", False)
            # If search was part of the plan, search must also be verified
            has_search_task = any("search" in str(r.get("action", "")) for r in self.execution_results if isinstance(r, dict))
            req_search = verif.get("search_verified", False) if has_search_task else True
            # If open_app was part of the plan, spotify readiness must be verified
            has_open_task = any("open_app" in str(r.get("action", "")) for r in self.execution_results if isinstance(r, dict))
            req_ready = verif.get("spotify_ready", False) if has_open_task else True

            verified = bool(is_completed_status and no_remaining_queue and not has_failures and req_playback and req_search and req_ready)
            status = "VERIFIED" if verified else "FAILED"
        else:
            all_results_ok = has_results and all(
                isinstance(r, dict)
                and r.get("success", False) is True
                and r.get("verified", True) is True
                and r.get("verification_status") not in (
                    "DELIVERY_UNVERIFIED", "UNVERIFIED", "FAILED",
                    "WHATSAPP_NOT_RUNNING", "CHAT_NOT_VERIFIED",
                    "AMBIGUOUS_CONTACT", "CONTACT_NOT_FOUND"
                )
                for r in self.execution_results
            )
            verified = bool(is_completed_status and no_remaining_queue and not has_failures and all_results_ok)
            if verified:
                status = "VERIFIED"
            elif has_failures or self.status in (GoalStatus.FAILED, "FAILED"):
                status = "FAILED"
            else:
                status = self.status

        details = (
            last_res.get("verification")
            or last_res.get("verification_reason")
            or last_res.get("failure_reason")
            or self.reasoning_summary
            or "Execution outcome"
        )

        return GoalResult(
            goal_id=self.goal_id,
            status=status,
            intent=intent,
            requested_query=query,
            completed_tasks=list(self.completed_tasks),
            failed_tasks=list(self.failed_tasks),
            verification=verif,
            artifacts=artifacts,
            details=details,
            timestamp=timestamp,
        )

    @property
    def authoritative_result(self) -> Dict[str, Any]:
        """Returns the authoritative GoalResult dictionary."""
        return self.build_goal_result().to_dict()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "request_id": self.request_id,
            "goal_text": self.goal_text,
            "parent_id": self.parent_id,
            "priority": self.priority,
            "status": self.status,
            "intent": self.intent,
            "requested_query": self.requested_query,
            "dependencies": list(self.dependencies),
            "required_resources": list(self.required_resources),
            "task_queue": list(self.task_queue),
            "completed_tasks": list(self.completed_tasks),
            "failed_tasks": list(self.failed_tasks),
            "artifacts": dict(self.artifacts),
            "current_step": self.current_step,
            "retry_count": self.retry_count,
            "estimated_progress": self.estimated_progress,
            "reasoning_summary": self.reasoning_summary,
            "pending_question": self.pending_question,
            "waiting_for": self.waiting_for,
            "waiting_candidates": list(self.waiting_candidates),
            "verified": self.verified,
            "authoritative_result": self.authoritative_result,
            "execution_context": self.execution_context.to_dict()
        }
