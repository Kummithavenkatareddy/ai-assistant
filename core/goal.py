import uuid
import threading
from enum import Enum
from typing import Optional, List, Dict, Any

from datetime import datetime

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
    """Represents a high-level user request or sub-goal handled by the Scheduler."""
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
        deterministic_response: Optional[str] = None
    ) -> None:
        self.goal_id: str = goal_id or str(uuid.uuid4())
        self.request_id: Optional[str] = request_id
        self.goal_text: str = goal_text
        self.parent_id: Optional[str] = parent_id
        self.priority: int = priority
        self.status: str = status or GoalStatus.QUEUED
        self.deterministic_response: Optional[str] = deterministic_response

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

        self.execution_context: ExecutionContext = ExecutionContext()
        self.lock: threading.Lock = threading.Lock()
        self.completion_event: threading.Event = threading.Event()

    @property
    def authoritative_result(self) -> Dict[str, Any]:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        last_res = self.execution_results[-1] if self.execution_results else {}
        
        # Check strict verified completion criteria
        has_results = bool(self.execution_results)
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
        last_result_ok = (
            has_results
            and isinstance(last_res, dict)
            and last_res.get("success", False) is True
            and last_res.get("verified", True) is True
            and last_res.get("verification_status") not in (
                "DELIVERY_UNVERIFIED", "UNVERIFIED", "FAILED",
                "WHATSAPP_NOT_RUNNING", "CHAT_NOT_VERIFIED",
                "AMBIGUOUS_CONTACT", "CONTACT_NOT_FOUND"
            )
        )
        no_remaining_queue = len(self.task_queue) == 0
        is_completed_status = self.status in (GoalStatus.SUCCEEDED, GoalStatus.COMPLETED, "SUCCEEDED", "COMPLETED")

        is_verified = (
            is_completed_status
            and (all_results_ok or last_result_ok)
            and no_remaining_queue
            and bool(last_res.get("success", False))
            and bool(last_res.get("verified", True))
        )
        action_name = last_res.get("action", self.current_step or "unknown")

        normalized_status = self.status
        if is_completed_status:
            normalized_status = "SUCCEEDED" if is_verified else "FAILED"
        elif self.status in (GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION, "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION"):
            normalized_status = "WAITING_FOR_USER"
        elif self.status in (GoalStatus.PENDING, GoalStatus.QUEUED, "PENDING", "QUEUED"):
            normalized_status = "QUEUED"
        elif self.status in (GoalStatus.CANCELLED, "CANCELLED"):
            normalized_status = "CANCELLED"
        elif self.status in (GoalStatus.FAILED, "FAILED"):
            normalized_status = "FAILED"

        return {
            "goal_id": self.goal_id,
            "status": normalized_status,
            "action": action_name,
            "result": {
                "verified": is_verified,
                "timestamp": timestamp,
                "details": last_res.get("verification") or last_res.get("verification_reason") or last_res.get("failure_reason") or self.reasoning_summary or "Execution outcome"
            }
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "request_id": self.request_id,
            "goal_text": self.goal_text,
            "parent_id": self.parent_id,
            "priority": self.priority,
            "status": self.status,
            "dependencies": list(self.dependencies),
            "required_resources": list(self.required_resources),
            "task_queue": list(self.task_queue),
            "completed_tasks": list(self.completed_tasks),
            "failed_tasks": list(self.failed_tasks),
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
