"""
Structured Browser State, Task Types, Lifecycle State Machine, and Verification Semantics.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Dict, Any, List


class BrowserTaskType(str, Enum):
    OPEN_WEBSITE = "OPEN_WEBSITE"
    NAVIGATE_URL = "NAVIGATE_URL"
    SEARCH_WEB = "SEARCH_WEB"
    SEARCH_SITE = "SEARCH_SITE"
    OPEN_RESULT = "OPEN_RESULT"
    CLICK_ELEMENT = "CLICK_ELEMENT"
    FILL_FIELD = "FILL_FIELD"
    SELECT_OPTION = "SELECT_OPTION"
    SUBMIT_FORM = "SUBMIT_FORM"
    EXTRACT_RESULTS = "EXTRACT_RESULTS"
    NAVIGATE_SECTION = "NAVIGATE_SECTION"
    VERIFY_PAGE = "VERIFY_PAGE"


class BrowserVerificationStatus(str, Enum):
    NAVIGATION_SUCCESS = "NAVIGATION_SUCCESS"
    PAGE_LOADED = "PAGE_LOADED"
    SEARCH_SUBMITTED = "SEARCH_SUBMITTED"
    RESULTS_VISIBLE = "RESULTS_VISIBLE"
    WORKFLOW_COMPLETE = "WORKFLOW_COMPLETE"
    VERIFICATION_UNAVAILABLE = "VERIFICATION_UNAVAILABLE"
    ACTION_FAILED = "ACTION_FAILED"
    AMBIGUOUS_RESULT = "AMBIGUOUS_RESULT"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    ELEMENT_NOT_FOUND = "ELEMENT_NOT_FOUND"


class BrowserTaskLifecycleState(str, Enum):
    RECEIVED = "RECEIVED"
    CLASSIFIED = "CLASSIFIED"
    RESOLVE_WEBSITE = "RESOLVE_WEBSITE"
    ENSURE_BROWSER = "ENSURE_BROWSER"
    RESOLVE_PROFILE = "RESOLVE_PROFILE"
    FOCUS_BROWSER = "FOCUS_BROWSER"
    NAVIGATE = "NAVIGATE"
    VERIFY_PAGE = "VERIFY_PAGE"
    INTERACT = "INTERACT"
    WAIT_FOR_STATE = "WAIT_FOR_STATE"
    VERIFY_RESULT = "VERIFY_RESULT"
    COMPLETED = "COMPLETED"

    # Failure / Terminal States
    PROFILE_AMBIGUOUS = "PROFILE_AMBIGUOUS"
    WEBSITE_UNKNOWN = "WEBSITE_UNKNOWN"
    NAVIGATION_FAILED = "NAVIGATION_FAILED"
    ELEMENT_NOT_FOUND = "ELEMENT_NOT_FOUND"
    INTERACTION_FAILED = "INTERACTION_FAILED"
    PAGE_TIMEOUT = "PAGE_TIMEOUT"
    RESULT_AMBIGUOUS = "RESULT_AMBIGUOUS"
    VERIFICATION_UNAVAILABLE = "VERIFICATION_UNAVAILABLE"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    CANCELLED = "CANCELLED"


@dataclass
class BrowserState:
    """Represents the real-time operational state of the controlled browser."""
    browser: str = "chrome"
    browser_process: bool = False
    browser_window: bool = False
    chrome_profile: Optional[str] = None
    active_tab: Optional[str] = None
    current_url: str = ""
    current_domain: str = ""
    page_title: str = ""
    page_type: str = "UNKNOWN"
    navigation_state: str = "IDLE"
    focused: bool = False
    hwnd: int = 0
    pid: int = 0
    last_action: Optional[str] = None
    last_action_success: bool = False
    verification_status: str = BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "browser": self.browser,
            "browser_process": self.browser_process,
            "browser_window": self.browser_window,
            "chrome_profile": self.chrome_profile,
            "active_tab": self.active_tab,
            "current_url": self.current_url,
            "current_domain": self.current_domain,
            "page_title": self.page_title,
            "page_type": self.page_type,
            "navigation_state": self.navigation_state,
            "focused": self.focused,
            "hwnd": self.hwnd,
            "pid": self.pid,
            "last_action": self.last_action,
            "last_action_success": self.last_action_success,
            "verification_status": self.verification_status,
            "metadata": dict(self.metadata)
        }


@dataclass
class BrowserTask:
    """Structured browser task instruction produced by BrowserTaskPlanner."""
    task_type: BrowserTaskType
    target_site: str = "generic"
    url: Optional[str] = None
    query: Optional[str] = None
    destination_section: Optional[str] = None
    parameters: Dict[str, Any] = field(default_factory=dict)
    state: BrowserTaskLifecycleState = BrowserTaskLifecycleState.RECEIVED
    raw_prompt: str = ""
    retry_count: int = 0
    max_retries: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_type": self.task_type.value,
            "target_site": self.target_site,
            "url": self.url,
            "query": self.query,
            "destination_section": self.destination_section,
            "parameters": self.parameters,
            "state": self.state.value,
            "raw_prompt": self.raw_prompt,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries
        }
