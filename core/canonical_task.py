"""
Canonical Task Schema for Sam Control-Plane.

ONE canonical typed schema used internally between:
  Planner -> TaskNormalizer -> CapabilityValidator -> Scheduler -> AgentPool -> Executor

INVARIANT: No raw LLM dict may reach:
  - TaskScheduler
  - AgentPool
  - ExecutiveAgent executor
  - ToolCallingLayer
  - Workflow execution
  - Driver execution

If normalization fails -> TASK_SCHEMA_INVALID.
"""

from __future__ import annotations

import uuid
import time
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Any

from logs.logger import logger


class FailureCategory(str, Enum):
    """Typed failure categories for deterministic recovery routing."""
    INFRASTRUCTURE_FAILURE = "INFRASTRUCTURE_FAILURE"
    READINESS_FAILURE = "READINESS_FAILURE"
    DEPENDENCY_FAILURE = "DEPENDENCY_FAILURE"
    ACTION_NOT_REGISTERED = "ACTION_NOT_REGISTERED"
    TASK_SCHEMA_INVALID = "TASK_SCHEMA_INVALID"
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
    PERMISSION_REQUIRED = "PERMISSION_REQUIRED"
    AMBIGUOUS_INPUT = "AMBIGUOUS_INPUT"
    WORKFLOW_FAILURE = "WORKFLOW_FAILURE"
    VERIFICATION_FAILURE = "VERIFICATION_FAILURE"
    REASONING_FAILURE = "REASONING_FAILURE"
    UNKNOWN = "UNKNOWN"


class TaskExecutionState(str, Enum):
    """Fine-grained execution lifecycle states (Issue 7)."""
    STARTED = "STARTED"
    EXECUTING = "EXECUTING"
    EXECUTED = "EXECUTED"
    VERIFYING = "VERIFYING"
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    BLOCKED = "BLOCKED"


@dataclass
class CanonicalTask:
    """
    Single canonical typed task schema used across the entire control plane.

    Required fields: task_id, action, arguments, dependencies, priority.
    Optional: description, goal_id, session_id, resource_requirements.

    No raw LLM dict may bypass normalization into this form.
    """
    task_id: str
    action: str  # SINGLE source of truth (Issue 9)
    arguments: Dict[str, Any] = field(default_factory=dict)
    dependencies: List[str] = field(default_factory=list)
    priority: str = "normal"  # high | normal | low
    description: str = ""
    goal_id: Optional[str] = None
    session_id: str = "default_session"
    resource_requirements: List[str] = field(default_factory=list)
    state: TaskExecutionState = field(default=TaskExecutionState.STARTED)
    failure_category: Optional[FailureCategory] = None
    failure_reason: str = ""
    attempt_number: int = 0
    max_attempts: int = 2
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "action": self.action,
            "arguments": dict(self.arguments),
            "dependencies": list(self.dependencies),
            "priority": self.priority,
            "description": self.description,
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "resource_requirements": list(self.resource_requirements),
            "state": self.state.value if hasattr(self.state, "value") else str(self.state),
            "failure_category": self.failure_category.value if self.failure_category else None,
            "failure_reason": self.failure_reason,
            "attempt_number": self.attempt_number,
        }


class TaskNormalizationError(ValueError):
    """Raised when a raw task dict cannot be normalized into CanonicalTask."""
    def __init__(self, message: str, failure_category: FailureCategory = FailureCategory.TASK_SCHEMA_INVALID):
        super().__init__(message)
        self.failure_category = failure_category


_ACTION_ALIASES = ("action", "action_name", "operation", "tool", "tool_name", "name")

_KNOWN_ACTIONS = frozenset({
    "open_app", "launch_app", "close_app",
    "spotify_search", "spotify_play", "spotify_compound_play", "spotify_select_result", "spotify_shortcut",
    "spotify_pause", "spotify_resume", "spotify_next", "spotify_prev", "spotify_previous",
    "whatsapp_send", "whatsapp_send_message", "whatsapp_search", "whatsapp_search_contact",
    "browser_open", "browser_search", "browser_switch_tab", "browser_new_tab",
    "weather_query", "get_weather", "query_weather",
    "terminal_run", "terminal_execute",
    "focus_window", "close_window", "maximize_window", "minimize_window", "restore_window",
    "media_control", "play_pause", "next_track", "prev_track", "stop",
    "click_element", "input_text",
    "screen_analyze", "describe_screen", "screen_summary",
    "memory_store", "memory_recall", "memory_forget",
    "vscode_open", "vscode_open_workspace",
    "search", "play", "select_result",
    "open_whatsapp", "open_browser", "open_spotify",
    "goal_completed",
})

_META_KEYS = frozenset({
    "task_id", "id", "action", "action_name", "operation", "name",
    "description", "dependencies", "priority", "goal_id", "session_id",
    "resource_requirements", "resources", "parameters",
})


def normalize_task(raw: Any, goal_id: Optional[str] = None, session_id: str = "default_session") -> CanonicalTask:
    """
    Normalizes any raw planner output into a CanonicalTask.
    Called ONCE at the planner boundary. After this point, only CanonicalTask.action is read.
    Raises TaskNormalizationError if normalization is impossible.
    """
    if isinstance(raw, CanonicalTask):
        return raw

    if isinstance(raw, str):
        task_text = raw.strip()
        if not task_text:
            raise TaskNormalizationError("Empty string task cannot be normalized", FailureCategory.TASK_SCHEMA_INVALID)
        action = _infer_action_from_text(task_text)
        args = _infer_args_from_text(task_text, action)
        logger.info(f"[TASK_NORMALIZER] String task normalized: '{task_text}' -> action='{action}' args={args}")
        return CanonicalTask(
            task_id=f"t_{uuid.uuid4().hex[:8]}",
            action=action,
            arguments=args,
            description=task_text,
            goal_id=goal_id,
            session_id=session_id,
        )

    if not isinstance(raw, dict):
        raise TaskNormalizationError(
            f"Task must be a dict or str, got {type(raw).__name__}",
            FailureCategory.TASK_SCHEMA_INVALID
        )

    task_id = str(raw.get("task_id") or raw.get("id") or f"t_{uuid.uuid4().hex[:8]}")

    action = ""
    for alias in _ACTION_ALIASES:
        val = raw.get(alias, "")
        if val and isinstance(val, str) and val.strip():
            candidate = val.strip().lower()
            if alias in ("action", "action_name", "operation") or candidate in _KNOWN_ACTIONS:
                action = candidate
                break

    if not action:
        name_val = str(raw.get("name", "")).strip().lower()
        if name_val and (name_val in _KNOWN_ACTIONS or "_" in name_val):
            action = name_val

    if not action:
        raise TaskNormalizationError(
            f"Task '{task_id}' has no recognizable action field. "
            f"Checked aliases: {_ACTION_ALIASES}. Raw keys: {list(raw.keys())}",
            FailureCategory.TASK_SCHEMA_INVALID
        )

    raw_params = raw.get("parameters") or raw.get("args") or {}
    arguments = dict(raw_params) if isinstance(raw_params, dict) else {}
    for k, v in raw.items():
        if k not in _META_KEYS and k not in arguments:
            arguments[k] = v

    raw_deps = raw.get("dependencies", [])
    dependencies = [str(d) for d in raw_deps if d] if isinstance(raw_deps, list) else []

    raw_prio = str(raw.get("priority", "normal")).lower()
    if raw_prio in ("high", "10", "20"):
        priority = "high"
    elif raw_prio in ("low", "50", "60"):
        priority = "low"
    else:
        priority = "normal"

    resources = raw.get("resource_requirements") or raw.get("resources") or []
    if not isinstance(resources, list):
        resources = []

    canonical = CanonicalTask(
        task_id=task_id,
        action=action,
        arguments=arguments,
        dependencies=dependencies,
        priority=priority,
        description=str(raw.get("description", "")),
        goal_id=goal_id,
        session_id=session_id,
        resource_requirements=[str(r) for r in resources],
    )
    logger.info(f"[TASK_NORMALIZER] Normalized task_id={canonical.task_id} action='{canonical.action}' args={canonical.arguments}")
    return canonical


def _infer_action_from_text(text: str) -> str:
    """Best-effort action inference from a free-text task string."""
    lower = text.lower().strip()
    if lower in _KNOWN_ACTIONS:
        return lower
    if lower.startswith(("open ", "launch ", "start ")):
        app = lower.split(None, 1)[-1].strip()
        if any(b in app for b in ("chrome", "browser", "firefox")):
            return "browser_open"
        return "open_app"
    if "spotify" in lower:
        if any(w in lower for w in ("play", "listen")):
            return "spotify_play"
        if "search" in lower:
            return "spotify_search"
        return "open_app"
    if "whatsapp" in lower or "message" in lower or "send" in lower:
        return "whatsapp_send"
    if any(w in lower for w in ("browse", "google", "search online", "website")):
        return "browser_search"
    if lower.startswith("run ") or lower.startswith("execute "):
        return "terminal_run"
    return "open_app"


def _infer_args_from_text(text: str, action: str) -> Dict[str, Any]:
    """Infer arguments for a normalized string task."""
    lower = text.lower().strip()
    args: Dict[str, Any] = {}
    if action in ("open_app", "launch_app"):
        for prefix in ("open ", "launch ", "start "):
            if lower.startswith(prefix):
                args["target"] = text[len(prefix):].strip()
                args["app_name"] = args["target"]
                break
    elif action in ("spotify_search", "spotify_play"):
        m = re.search(r"(?:play|search(?:\s+for)?|listen\s+to)\s+(.+?)(?:\s+on\s+spotify)?$", lower)
        if m:
            args["query"] = m.group(1).strip()
    elif action == "whatsapp_send":
        # Use the WhatsApp-specific deterministic parser first — it handles
        # all variations correctly, unlike the generic regex below which
        # misparses "send whatsapp message to harshith saying good night"
        # as contact="whatsapp message to harshith" instead of contact="harshith".
        try:
            from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
            parsed = parse_whatsapp_intent(text)
            if parsed and parsed.get("contact"):
                args["contact"] = parsed["contact"]
                if parsed.get("message"):
                    args["message"] = parsed["message"]
                if parsed.get("recipient_type"):
                    args["recipient_type"] = parsed["recipient_type"]
                if parsed.get("is_group"):
                    args["is_group"] = parsed["is_group"]
                return args
        except Exception:
            pass
        # Generic fallback for edge cases not handled by the WhatsApp parser
        m = re.search(r"(?:send|message)\s+(?:(?:a\s+)?(?:whatsapp\s+)?message\s+)?to\s+([A-Za-z\s]+?)\s+(?:saying|that|:)\s+(.+)$", lower)
        if m:
            args["contact"] = m.group(1).strip()
            args["message"] = m.group(2).strip()
    elif action == "browser_search":
        m = re.search(r"(?:search|browse|google)\s+(?:for\s+)?(.+)$", lower)
        if m:
            args["query"] = m.group(1).strip()
    return args


class CapabilityValidationError(ValueError):
    """Raised when a canonical task's action is not registered or unavailable."""
    def __init__(self, message: str, failure_category: FailureCategory = FailureCategory.ACTION_NOT_REGISTERED):
        super().__init__(message)
        self.failure_category = failure_category


def validate_capability(task: CanonicalTask, tool_registry=None) -> None:
    """
    Validates that task.action is registered in the ToolRegistry (or alias map).
    Must be called BEFORE scheduling.
    Raises CapabilityValidationError if action is not registered.
    """
    action = task.action
    if not action:
        raise CapabilityValidationError(
            f"Task '{task.task_id}' has empty action after normalization",
            FailureCategory.TASK_SCHEMA_INVALID
        )
    INTERNAL_ACTIONS = frozenset({"goal_completed", "goal_failed", "wait", "noop"})
    if action in INTERNAL_ACTIONS:
        return

    if tool_registry is None:
        try:
            from execution.tools.registry import get_tool_registry
            tool_registry = get_tool_registry()
        except Exception:
            logger.warning(f"[CAPABILITY_VALIDATOR] Could not get ToolRegistry; skipping validation for '{action}'")
            return

    is_registered = False
    try:
        is_registered = tool_registry.contains(action)
    except Exception as e:
        logger.warning(f"[CAPABILITY_VALIDATOR] Registry check failed for '{action}': {e}")
        return

    if not is_registered:
        raise CapabilityValidationError(
            f"ACTION_NOT_REGISTERED: action='{action}' task_id='{task.task_id}' "
            f"is not registered in ToolRegistry. "
            f"Do NOT add '{action}' to ToolRegistry blindly.",
            FailureCategory.ACTION_NOT_REGISTERED
        )

    logger.debug(f"[CAPABILITY_VALIDATOR] action='{action}' is registered. task_id={task.task_id}")


__all__ = [
    "CanonicalTask",
    "TaskNormalizationError",
    "CapabilityValidationError",
    "FailureCategory",
    "TaskExecutionState",
    "normalize_task",
    "validate_capability",
]
