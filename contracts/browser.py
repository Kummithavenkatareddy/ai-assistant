"""
Canonical Browser Automation Contracts for Sam Phase C Extension.

Defines dependency-neutral contracts for:
- BrowserActionType
- SemanticElement
- SemanticDOM
- BrowserAction
- BrowserActionResult
- BrowserTaskState
- BrowserTaskResult
"""

from __future__ import annotations

import time
from enum import Enum
from typing import Dict, List, Optional, Any, Union
from dataclasses import dataclass, field, asdict


class BrowserActionType(str, Enum):
    """Supported generic browser interaction operations."""
    NAVIGATE = "navigate"
    INSPECT = "inspect"
    CLICK = "click"
    TYPE = "type"
    SELECT = "select"
    SCROLL = "scroll"
    PRESS_KEY = "press_key"
    WAIT_FOR = "wait_for"
    EXTRACT = "extract"
    SCREENSHOT = "screenshot"
    REFRESH = "refresh"
    GO_BACK = "go_back"
    COMPLETE = "complete"


@dataclass
class SemanticElement:
    """
    Compact semantic representation of an interactive or informational DOM element.
    Contains stable accessibility and human-readable metadata rather than raw HTML.
    """
    element_id: str
    tag: str = ""
    role: str = ""
    name: str = ""
    label: str = ""
    placeholder: str = ""
    text: str = ""
    input_type: str = ""
    value: str = ""
    enabled: bool = True
    selected: bool = False
    href: Optional[str] = None
    selector: str = ""
    attributes: Dict[str, str] = field(default_factory=dict)
    is_sensitive: bool = False

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        if self.is_sensitive:
            d["value"] = "[REDACTED]"
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SemanticElement":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class SemanticDOM:
    """
    Compact, structured representation of the active page state.
    Exposes stable element lookup mechanisms adhering to the canonical semantic resolution order:
    1. Accessibility role / accessible name
    2. Associated label
    3. Placeholder
    4. Meaningful visible text
    5. Stable DOM attributes (id, name)
    6. CSS selector / XPath as fallback
    """
    url: str = ""
    title: str = ""
    elements: List[SemanticElement] = field(default_factory=list)
    raw_summary: str = ""
    timestamp: float = field(default_factory=time.time)

    def get_element_by_id(self, element_id: str) -> Optional[SemanticElement]:
        for el in self.elements:
            if el.element_id == element_id:
                return el
        return None

    def find_element(
        self,
        query: str,
        role: Optional[str] = None,
        tag: Optional[str] = None,
    ) -> Optional[SemanticElement]:
        """
        Resolves an element by query string using canonical semantic precedence:
        1. Role + Accessible Name exact/sub match
        2. Associated Label
        3. Placeholder
        4. Visible text
        5. Stable DOM attributes (id, name)
        6. Selector fallback
        """
        q = query.strip().lower()

        # 1. Role + Accessible Name
        for el in self.elements:
            if role and el.role.lower() != role.lower():
                continue
            if el.name and (q == el.name.lower() or q in el.name.lower()):
                return el

        # 2. Associated Label
        for el in self.elements:
            if role and el.role.lower() != role.lower():
                continue
            if el.label and (q == el.label.lower() or q in el.label.lower()):
                return el

        # 3. Placeholder
        for el in self.elements:
            if role and el.role.lower() != role.lower():
                continue
            if el.placeholder and (q == el.placeholder.lower() or q in el.placeholder.lower()):
                return el

        # 4. Visible text
        for el in self.elements:
            if role and el.role.lower() != role.lower():
                continue
            if el.text and (q == el.text.lower() or q in el.text.lower()):
                return el

        # 5. Stable DOM attributes
        for el in self.elements:
            if role and el.role.lower() != role.lower():
                continue
            attr_name = el.attributes.get("name", "").lower()
            attr_id = el.attributes.get("id", "").lower()
            aria_label = el.attributes.get("aria-label", "").lower()
            if q in (attr_name, attr_id, aria_label):
                return el

        # 6. Tag/Selector match fallback
        for el in self.elements:
            if tag and el.tag.lower() == tag.lower():
                return el
            if el.selector and q in el.selector.lower():
                return el

        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page": {
                "url": self.url,
                "title": self.title,
                "timestamp": self.timestamp,
                "raw_summary": self.raw_summary,
            },
            "elements": [el.to_dict() for el in self.elements],
        }


@dataclass
class BrowserAction:
    """A generic, typed browser action instruction."""
    action: BrowserActionType
    target: Optional[Union[str, Dict[str, Any]]] = None
    value: Optional[str] = None
    direction: Optional[str] = None  # "up", "down", "left", "right"
    key: Optional[str] = None
    condition: Optional[str] = None
    timeout_s: float = 10.0
    extract_target: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action.value if hasattr(self.action, "value") else str(self.action),
            "target": self.target,
            "value": "[REDACTED]" if (self.target and "password" in str(self.target).lower()) else self.value,
            "direction": self.direction,
            "key": self.key,
            "condition": self.condition,
            "timeout_s": self.timeout_s,
            "extract_target": self.extract_target,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BrowserAction":
        raw_act = str(data.get("action", "inspect")).lower()
        try:
            act = BrowserActionType(raw_act)
        except ValueError:
            raise ValueError(f"Unknown browser action type: '{raw_act}'")

        return cls(
            action=act,
            target=data.get("target"),
            value=data.get("value"),
            direction=data.get("direction"),
            key=data.get("key"),
            condition=data.get("condition"),
            timeout_s=float(data.get("timeout_s", 10.0)),
            extract_target=data.get("extract_target"),
        )


@dataclass
class BrowserActionResult:
    """The structured result of executing a single generic BrowserAction."""
    action: str
    success: bool
    message: str = ""
    verified: bool = False
    dom_changed: bool = False
    extracted_data: Optional[Any] = None
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    duration_s: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserTaskState:
    """
    Task-isolated browser session state.
    Guarantees browser state from one task never leaks into another task.
    """
    task_id: str
    browser_session_id: str
    goal: str
    current_url: str = ""
    page_title: str = ""
    last_observation: Optional[SemanticDOM] = None
    last_action: Optional[BrowserAction] = None
    step_count: int = 0
    retry_count: int = 0
    max_steps: int = 15
    extracted_results: List[Any] = field(default_factory=list)
    completed: bool = False
    waiting_for_user: bool = False
    waiting_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "browser_session_id": self.browser_session_id,
            "goal": self.goal,
            "current_url": self.current_url,
            "page_title": self.page_title,
            "step_count": self.step_count,
            "retry_count": self.retry_count,
            "completed": self.completed,
            "waiting_for_user": self.waiting_for_user,
            "waiting_reason": self.waiting_reason,
            "extracted_count": len(self.extracted_results),
        }


@dataclass
class BrowserTaskResult:
    """Canonical structured result returned by the generic browser automation layer."""
    type: str = "browser_result"
    summary: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    url: str = ""
    title: str = ""
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    verified: bool = False
    steps_executed: int = 0
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


__all__ = [
    "BrowserActionType",
    "SemanticElement",
    "SemanticDOM",
    "BrowserAction",
    "BrowserActionResult",
    "BrowserTaskState",
    "BrowserTaskResult",
]
