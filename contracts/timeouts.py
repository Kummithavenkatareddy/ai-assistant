"""
Authoritative Timeout and Deadline Contracts for Sam.
contracts/timeouts.py

Removes the flawed assumption that a single timeout can represent an entire task.
Defines explicit, independent timeout and deadline classes for every subsystem:
1. LLMRequestTimeout
2. ToolExecutionTimeout
3. BrowserActionTimeout
4. NavigationTimeout
5. DynamicWaitTimeout
6. UserResponseTimeout
7. TaskExecutionDeadline
8. ConversationInactivityTimeout

Governing Principles:
- Conversation inactivity must NOT cancel a running background task.
- A task may continue while the conversation session becomes idle.
- Task execution deadline is separate from intermediate operation timeouts.
- Tasks track legitimate execution heartbeats independently of conversational output.
- Recovery is deadline-aware: blind retries are rejected if remaining budget is exhausted.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Set

DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS: float = 1800.0  # 30 minutes


def get_default_user_response_timeout() -> float:
    """
    Retrieves the configured user-response timeout in seconds.
    Priority order:
    1. Environment variable USER_RESPONSE_TIMEOUT_SECONDS
    2. settings.json under tasks.user_response_timeout_seconds
    3. DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS (1800.0s / 30m)
    """
    env_val = os.getenv("USER_RESPONSE_TIMEOUT_SECONDS")
    if env_val:
        try:
            return float(env_val)
        except ValueError:
            pass
    try:
        from services.config_manager import ConfigManager
        cfg = ConfigManager()
        val = cfg.settings.get("tasks", {}).get("user_response_timeout_seconds")
        if val is not None:
            return float(val)
    except Exception:
        pass
    return DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS


@dataclass
class LLMRequestTimeout:
    """Timeout for a single LLM reasoning step or API generation call."""
    timeout_seconds: float = 30.0
    max_retries: int = 2

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "llm_request_timeout",
            "timeout_seconds": self.timeout_seconds,
            "max_retries": self.max_retries,
        }


@dataclass
class ToolExecutionTimeout:
    """Timeout for a single tool execution invocation."""
    timeout_seconds: float = 60.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "tool_execution_timeout",
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass
class BrowserActionTimeout:
    """Timeout for a single browser DOM interaction (click, type, select)."""
    timeout_seconds: float = 15.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "browser_action_timeout",
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass
class NavigationTimeout:
    """Timeout for page navigation, URL transition, or network idle."""
    timeout_seconds: float = 30.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "navigation_timeout",
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass
class DynamicWaitTimeout:
    """Timeout for explicit predicate wait condition polling."""
    timeout_seconds: float = 20.0
    poll_interval: float = 0.2

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "dynamic_wait_timeout",
            "timeout_seconds": self.timeout_seconds,
            "poll_interval": self.poll_interval,
        }


@dataclass
class UserResponseTimeout:
    """
    Timeout when a task is waiting for user response (OTP, confirmation, clarification).
    Default is 1800.0s (30m), configurable via USER_RESPONSE_TIMEOUT_SECONDS
    or settings.json tasks.user_response_timeout_seconds.
    Can be explicitly set to None for unbounded waiting where requested.
    """
    timeout_seconds: Optional[float] = field(default_factory=get_default_user_response_timeout)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "user_response_timeout",
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass
class TaskExecutionDeadline:
    """
    Overall task deadline representing the maximum lifespan of a complex task.
    Long-running tasks may span minutes to hours, entirely independent of conversation turns.
    """
    duration_seconds: float = 3600.0  # Default 1 hour for background automation
    deadline_timestamp: Optional[float] = None
    started_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if self.deadline_timestamp is None:
            self.deadline_timestamp = self.started_at + self.duration_seconds

    def remaining_seconds(self, now: Optional[float] = None) -> float:
        current = now if now is not None else time.time()
        if self.deadline_timestamp is None:
            return float("inf")
        return max(0.0, self.deadline_timestamp - current)

    def is_expired(self, now: Optional[float] = None) -> bool:
        return self.remaining_seconds(now) <= 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "task_execution_deadline",
            "duration_seconds": self.duration_seconds,
            "deadline_timestamp": self.deadline_timestamp,
            "started_at": self.started_at,
            "remaining_seconds": self.remaining_seconds(),
            "is_expired": self.is_expired(),
        }


@dataclass
class ConversationInactivityTimeout:
    """
    Inactivity threshold for the conversational voice/chat session.
    CRITICAL INVARIANT:
    When this timer expires, the conversational session becomes IDLE or resets,
    but background tasks MUST CONTINUE EXECUTING.
    Conversation idle != Task cancelled.
    """
    timeout_seconds: float = 15.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "conversation_inactivity_timeout",
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass
class TaskProgressHeartbeat:
    """
    Authoritative liveness indicator.
    A task is considered alive if it is making legitimate progress (DOM interaction,
    checkpoint, verification, or heartbeat), even if no user-visible response has occurred.
    """
    task_id: str
    current_stage: str
    progress_summary: str = ""
    progress_percent: Optional[float] = None
    milestone: Optional[str] = None
    timestamp: float = field(default_factory=time.time)
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "current_stage": self.current_stage,
            "progress_summary": self.progress_summary,
            "progress_percent": self.progress_percent,
            "milestone": self.milestone,
            "timestamp": self.timestamp,
            "details": self.details,
        }


@dataclass
class TaskTimeoutConfig:
    """
    Comprehensive, hardened configuration bundling independent timeout classes.
    Replaces monolithic single-timeout assumptions.
    """
    llm_request_timeout: LLMRequestTimeout = field(default_factory=LLMRequestTimeout)
    tool_execution_timeout: ToolExecutionTimeout = field(default_factory=ToolExecutionTimeout)
    browser_action_timeout: BrowserActionTimeout = field(default_factory=BrowserActionTimeout)
    navigation_timeout: NavigationTimeout = field(default_factory=NavigationTimeout)
    dynamic_wait_timeout: DynamicWaitTimeout = field(default_factory=DynamicWaitTimeout)
    user_response_timeout: UserResponseTimeout = field(default_factory=UserResponseTimeout)
    task_execution_deadline: TaskExecutionDeadline = field(default_factory=TaskExecutionDeadline)
    conversation_inactivity_timeout: ConversationInactivityTimeout = field(default_factory=ConversationInactivityTimeout)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "llm_request_timeout": self.llm_request_timeout.to_dict(),
            "tool_execution_timeout": self.tool_execution_timeout.to_dict(),
            "browser_action_timeout": self.browser_action_timeout.to_dict(),
            "navigation_timeout": self.navigation_timeout.to_dict(),
            "dynamic_wait_timeout": self.dynamic_wait_timeout.to_dict(),
            "user_response_timeout": self.user_response_timeout.to_dict(),
            "task_execution_deadline": self.task_execution_deadline.to_dict(),
            "conversation_inactivity_timeout": self.conversation_inactivity_timeout.to_dict(),
        }


__all__ = [
    "DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS",
    "get_default_user_response_timeout",
    "LLMRequestTimeout",
    "ToolExecutionTimeout",
    "BrowserActionTimeout",
    "NavigationTimeout",
    "DynamicWaitTimeout",
    "UserResponseTimeout",
    "TaskExecutionDeadline",
    "ConversationInactivityTimeout",
    "TaskProgressHeartbeat",
    "TaskTimeoutConfig",
]
