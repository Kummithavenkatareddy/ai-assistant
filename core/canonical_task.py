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
    "browser_click", "browser_type", "browser_input", "browser_select", "search_buses",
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


def normalize_task(
    raw: Any,
    goal_id: Optional[str] = None,
    session_id: str = "default_session",
    is_browser_task: bool = False,
) -> CanonicalTask:
    """
    Normalizes any raw planner output into a CanonicalTask.
    Called ONCE at the planner boundary. After this point, only CanonicalTask.action is read.
    Raises TaskNormalizationError if normalization is impossible.
    """
    if isinstance(raw, CanonicalTask):
        return raw

    # Detect browser context from raw dict if present
    if isinstance(raw, dict):
        if (
            is_browser_task
            or raw.get("task_type") == "BROWSER"
            or raw.get("domain") == "browser"
            or "browser" in str(raw.get("workflow_type", "")).lower()
            or "browser" in str(raw.get("action", "")).lower()
        ):
            is_browser_task = True

    if isinstance(raw, str):
        task_text = raw.strip()
        if not task_text:
            raise TaskNormalizationError("Empty string task cannot be normalized", FailureCategory.TASK_SCHEMA_INVALID)
        action = _infer_action_from_text(task_text, is_browser_context=is_browser_task)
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

    if action in ("bus_search", "search_bus", "browser_search_buses"):
        action = "search_buses"

    if action == "search_buses":
        date_cand = arguments.get("date") or arguments.get("travel_date") or raw.get("date") or raw.get("travel_date") or ""
        norm_date = parse_and_normalize_date(str(date_cand)) or extract_and_normalize_date_from_text(str(date_cand))
        if not norm_date:
            norm_date = extract_and_normalize_date_from_text(str(raw.get("description", ""))) or extract_and_normalize_date_from_text(str(raw.get("raw_text", "")))
        if norm_date:
            arguments["date"] = norm_date
            arguments["travel_date"] = norm_date
        origin_val = arguments.get("origin") or raw.get("origin")
        if origin_val and isinstance(origin_val, str):
            arguments["origin"] = origin_val.strip().title()
        dest_val = arguments.get("destination") or raw.get("destination")
        if dest_val and isinstance(dest_val, str):
            arguments["destination"] = dest_val.strip().title()
        if "site" not in arguments:
            arguments["site"] = raw.get("site", "abhibus")
        arguments["domain"] = "browser"
        arguments["goal"] = "search_bus"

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


def _infer_action_from_text(text: str, is_browser_context: bool = False) -> str:
    """Best-effort action inference from a free-text task string."""
    lower = text.lower().strip()
    if lower in _KNOWN_ACTIONS:
        return lower

    # 1. Navigation / URLs
    if lower.startswith(("navigate to ", "navigate ", "browse to ", "go to ", "visit ")):
        return "browser_open"
    if re.search(r"\b(?:https?://|(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|io|co|ai|edu|gov))\b", lower):
        return "browser_open"

    # 2. Date selection / Pickers - Must NEVER become open_app
    MONTH_NAMES = r"(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)"
    if (
        re.search(r"\b(?:select|choose|pick|set|enter|type)?\s*date\b", lower)
        or re.search(r"\bdate\s+(?:is|to|as|for|on)?\s*\d+", lower)
        or ("date" in lower and re.search(rf"\d{{1,2}}\s+{MONTH_NAMES}\s+\d{{4}}", lower))
        or (is_browser_context and re.search(rf"\d{{1,2}}\s+{MONTH_NAMES}", lower))
    ):
        return "browser_select"

    # 3. Known web platforms / discovery
    KNOWN_WEB_SERVICES = ("abhibus", "redbus", "bookmyshow", "youtube", "amazon", "flipkart", "makemytrip", "irctc", "wikipedia", "google")
    if lower.startswith(("open ", "launch ", "start ")):
        app = lower.split(None, 1)[-1].strip()
        if any(b in app for b in ("chrome", "browser", "firefox", "edge")):
            return "browser_open"
        if re.search(r"\b(?:https?://|(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|io|co|ai|edu|gov))\b", app):
            return "browser_open"
        if any(w in app.lower() for w in KNOWN_WEB_SERVICES):
            return "browser_open"
        if is_browser_context:
            return "browser_open"
        return "open_app"

    # 4. Bus searches
    if any(lower.startswith(p) for p in ("search buses", "find buses", "search for buses", "search bus", "book bus", "book buses")) or (re.search(r"\bbus(?:es)?\b", lower) and "from " in lower and " to " in lower):
        return "search_buses"

    # 5. Selection actions in browser context
    if lower.startswith(("select ", "choose ", "pick ")):
        if is_browser_context or any(w in lower for w in ("date", "bus", "seat", "option", "ticket", "flight", "train", "hotel", "result", "item")):
            return "browser_select"

    # 6. Click / Input
    if is_browser_context:
        if ("click" in lower or "tap" in lower) and any(w in lower for w in ("enter", "type", "input", "fill")):
            return "browser_type"
        if lower.startswith(("click ", "click on ", "tap ", "tap on ", "press ")):
            return "browser_click"
        if lower.startswith(("input ", "type ", "enter ", "fill ", "write ")):
            return "browser_type"
    else:
        if ("click" in lower or "tap" in lower) and any(w in lower for w in ("enter", "type", "input", "fill")):
            return "input_text"
        if lower.startswith(("click ", "click on ", "tap ", "tap on ", "press ")):
            return "click_element"
        if lower.startswith(("input ", "type ", "enter ", "fill ", "write ")):
            return "input_text"

    # 7. Specialized domain apps (spotify, whatsapp)
    if "spotify" in lower:
        if any(w in lower for w in ("play", "listen")):
            return "spotify_play"
        if "search" in lower:
            return "spotify_search"
        return "open_app"
    if "whatsapp" in lower or "message" in lower or "send" in lower:
        return "whatsapp_send"

    if any(w in lower for w in ("browse", "google", "search online", "website")) or lower.startswith("search "):
        return "browser_search"

    if lower.startswith("run ") or lower.startswith("execute "):
        return "terminal_run"

    # Boundary enforcement: inside a browser context, NEVER escape to open_app
    if is_browser_context:
        return "browser_click" if any(w in lower for w in ("click", "tap", "press", "button", "link")) else "browser_type"

    return "open_app"


MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def parse_and_normalize_date(date_text: str, default_year: Optional[int] = None) -> Optional[str]:
    """
    Deterministically normalizes an explicit user date into ISO format (YYYY-MM-DD).
    Supported formats:
      - '10 October 2026', '10th October 2026'
      - '10 October', '10th October'
      - 'October 10 2026', 'October 10, 2026'
      - 'October 10'
      - '10/10/2026', '10-10-2026', '2026-10-10'
      - 'tomorrow', 'today', 'day after tomorrow'
    """
    if not date_text:
        return None
    import datetime
    s = str(date_text).strip().lower()
    s = re.sub(r"[,;.]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    now = datetime.date.today()
    cur_year = default_year or now.year

    if s == "today":
        return now.isoformat()
    if s == "tomorrow":
        return (now + datetime.timedelta(days=1)).isoformat()
    if s in ("day after tomorrow", "overmorrow"):
        return (now + datetime.timedelta(days=2)).isoformat()

    # ISO format YYYY-MM-DD
    m_iso = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", s)
    if m_iso:
        y, m, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            return datetime.date(y, m, d).isoformat()
        except ValueError:
            return None

    # DD/MM/YYYY or DD-MM-YYYY
    m_dmy = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})$", s)
    if m_dmy:
        d, m, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if y < 100:
            y += 2000
        try:
            return datetime.date(y, m, d).isoformat()
        except ValueError:
            return None

    # Pattern: 10 [th] October [2026]
    m_day_month = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)(?:\s+(\d{4}))?$", s)
    if m_day_month:
        d = int(m_day_month.group(1))
        month_str = m_day_month.group(2)
        y = int(m_day_month.group(3)) if m_day_month.group(3) else cur_year
        m = MONTH_MAP.get(month_str) or MONTH_MAP.get(month_str[:3])
        if m:
            try:
                return datetime.date(y, m, d).isoformat()
            except ValueError:
                return None

    # Pattern: October 10 [th] [2026]
    m_month_day = re.match(r"^([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(\d{4}))?$", s)
    if m_month_day:
        month_str = m_month_day.group(1)
        d = int(m_month_day.group(2))
        y = int(m_month_day.group(3)) if m_month_day.group(3) else cur_year
        m = MONTH_MAP.get(month_str) or MONTH_MAP.get(month_str[:3])
        if m:
            try:
                return datetime.date(y, m, d).isoformat()
            except ValueError:
                return None

    return None


def extract_and_normalize_date_from_text(text: str) -> Optional[str]:
    """
    Extracts an explicit date expression from natural-language task text
    and normalizes it to ISO YYYY-MM-DD.
    Ensures that sentence fragments or 'buses from X to Y...' never enter date field.
    """
    if not text:
        return None
    month_names = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
    patterns = [
        # 10 October 2026 / 10th October 2026 / 10 October
        rf"\b(\d{{1,2}}(?:st|nd|rd|th)?\s+{month_names}(?:[,\s]+\d{{4}})?)\b",
        # October 10 2026 / October 10, 2026 / October 10th / October 10
        rf"\b({month_names}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:[,\s]+\d{{4}})?)\b",
        # 10/10/2026 or 10-10-2026
        r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b",
        # 2026-10-10
        r"\b(\d{4}[/-]\d{1,2}[/-]\d{1,2})\b",
        # relative words
        r"\b(tomorrow|today|day after tomorrow)\b",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            raw_match = m.group(1).strip()
            norm = parse_and_normalize_date(raw_match)
            if norm:
                return norm
    return None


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
        if "app_name" not in args:
            parts = text.split(None, 1)
            app = parts[1].strip() if len(parts) > 1 else parts[0].strip()
            args["target"] = app
            args["app_name"] = app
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
        m = re.search(r"(?:search(?:\s+for)?|browse|google)\s+(.+?)(?:\s+(?:in\s+chrome|in\s+browser|on\s+the\s+web|on\s+google|online))?$", text, re.IGNORECASE)
        if m:
            clean_q = m.group(1).strip().strip("'\"")
            clean_q = re.sub(r"\s+(?:in\s+chrome|in\s+browser|on\s+the\s+web|on\s+google|online)$", "", clean_q, flags=re.IGNORECASE).strip().strip("'\"")
            args["query"] = clean_q
        else:
            args["query"] = text.strip()
    elif action == "browser_open":
        for prefix in ("open ", "launch ", "start ", "go to ", "visit ", "navigate to ", "navigate ", "browse to "):
            if lower.startswith(prefix):
                target = text[len(prefix):].strip()
                if target.lower() in ("chrome", "browser", "google chrome", "web browser", "internet"):
                    args["url"] = "https://www.google.com"
                elif target:
                    args["url"] = target if "://" in target else f"https://{target}"
                break
        if "url" not in args:
            m = re.search(r"(https?://\S+|(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|io|co|ai|edu|gov)\S*)", text, re.IGNORECASE)
            if m:
                u = m.group(0).rstrip(".,;")
                args["url"] = u if "://" in u else f"https://{u}"
            else:
                args["url"] = "https://www.google.com"
        args["target"] = args["url"]
    elif action in ("click_element", "browser_click"):
        m = re.match(r"^(?:click(?:\s+on)?|tap(?:\s+on)?|press)\s+(?:the\s+)?(.+?)$", text, re.IGNORECASE)
        if m:
            args["target"] = m.group(1).strip().rstrip(".,;")
        else:
            args["target"] = text.strip()
    elif action in ("input_text", "browser_type", "browser_input"):
        m_comp = re.search(
            r"(?:click(?:\s+on)?\s+(?:the\s+)?(.+?)\s+(?:and\s+)?(?:then\s+)?)?(?:input|type|enter|fill|write)\s+(?:text\s+(?:as\s+)?)?['\"]?([^'\"\n]+?)['\"]?(?:\s+(?:in|into|to|on)\s+(?:the\s+)?(.+?))?$",
            text,
            re.IGNORECASE,
        )
        if m_comp:
            btn_target = (m_comp.group(1) or "").strip().rstrip(".,;")
            val = (m_comp.group(2) or "").strip().rstrip(".,;")
            field_target = (m_comp.group(3) or "").strip().rstrip(".,;")
            target = field_target or btn_target or "textbox"
            args["target"] = target
            args["text"] = val
            args["value"] = val
            if btn_target:
                args["button_target"] = btn_target
        else:
            args["target"] = "textbox"
            args["text"] = text.strip()
            args["value"] = text.strip()
    elif action == "browser_select":
        m_date = re.search(r"(?:select|choose|pick|set|enter|type)?\s*(?:the\s+)?date\s+(?:is|to|as|for|on)?\s*(.+)$", text, re.IGNORECASE)
        if m_date:
            val = m_date.group(1).strip().rstrip(".,;")
            args["target"] = "date"
            args["value"] = val
            args["text"] = val
        else:
            m_sel = re.search(r"(?:select|choose|pick)\s+(?:the\s+)?(.+?)(?:\s+(?:from|in)\s+(?:the\s+)?(.+))?$", text, re.IGNORECASE)
            if m_sel:
                val = m_sel.group(1).strip().rstrip(".,;")
                tgt = (m_sel.group(2) or "option").strip().rstrip(".,;")
                args["target"] = tgt
                args["value"] = val
                args["text"] = val
            else:
                args["target"] = "option"
                args["value"] = text.strip()
                args["text"] = text.strip()
    elif action == "search_buses":
        m_route = re.search(r"from\s+([A-Za-z]+)\s+to\s+([A-Za-z]+)", text, re.IGNORECASE)
        if m_route:
            args["origin"] = m_route.group(1).strip().title()
            args["destination"] = m_route.group(2).strip().title()
        m_site = re.search(r"\b(?:on|in|at)\s+(abhibus|redbus|makemytrip|goibibo|ixigo)\b", text, re.IGNORECASE)
        args["site"] = m_site.group(1).lower() if m_site else "abhibus"
        args["domain"] = "browser"
        args["goal"] = "search_bus"

        norm_date = extract_and_normalize_date_from_text(text)
        if norm_date:
            args["date"] = norm_date
            args["travel_date"] = norm_date
        elif "date" in args:
            d_val = parse_and_normalize_date(args["date"]) or extract_and_normalize_date_from_text(args["date"]) or args["date"]
            args["date"] = d_val
            args["travel_date"] = d_val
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
