"""
Browser Result and State Machine for sam P1.0.

Provides standard ActionResult factory and state tracking for browser tasks.
All capabilities MUST return contracts.action_result.ActionResult.
"""

from __future__ import annotations

import time
from enum import Enum
from typing import Optional, Dict, Any
from contracts.action_result import ActionResult
from logs.logger import logger


class BrowserVerificationResult(dict):
    """
    Authoritative verification result for browser operations.
    Supports:
    - Dict access: res["verified"], res["verification_status"]
    - Attribute access: res.verified, res.verification_status
    - 2-tuple unpacking: verif_ok, verif_stat = verify_url_opened(...)
    """

    def __init__(self, verified: bool, verification_status: str, browser_running: bool = False, **kwargs):
        super().__init__(
            verified=verified,
            verification_status=verification_status,
            browser_running=browser_running,
            **kwargs,
        )

    def __iter__(self):
        return iter((self["verified"], self["verification_status"]))

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"'BrowserVerificationResult' object has no attribute '{name}'")

    @property
    def verified(self) -> bool:
        return self.get("verified", False)

    @property
    def verification_status(self) -> str:
        return self.get("verification_status", "")

    @property
    def browser_running(self) -> bool:
        return self.get("browser_running", False)


class BrowserTaskState(str, Enum):
    RECEIVED = "RECEIVED"
    INTENT_PARSED = "INTENT_PARSED"
    SITE_RESOLVED = "SITE_RESOLVED"
    BROWSER_READY = "BROWSER_READY"
    NAVIGATING = "NAVIGATING"
    PAGE_READY = "PAGE_READY"
    INTERACTING = "INTERACTING"
    WAITING_FOR_RESULT = "WAITING_FOR_RESULT"
    RESULTS_FOUND = "RESULTS_FOUND"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"


class BrowserErrorType(str, Enum):
    NAVIGATION_FAILED = "NAVIGATION_FAILED"
    ELEMENT_NOT_FOUND = "ELEMENT_NOT_FOUND"
    RESULT_NOT_FOUND = "RESULT_NOT_FOUND"
    TIMEOUT = "TIMEOUT"
    SITE_BLOCKED = "SITE_BLOCKED"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    CAPTCHA_REQUIRED = "CAPTCHA_REQUIRED"
    AMBIGUOUS = "AMBIGUOUS"
    PERMISSION_REQUIRED = "PERMISSION_REQUIRED"
    CANCELLED = "CANCELLED"
    UNAVAILABLE = "UNAVAILABLE"
    EXCEPTION = "EXCEPTION"


def create_browser_success(
    action: str,
    message: str,
    site: str,
    data: Optional[Dict[str, Any]] = None,
    duration_ms: float = 0.0,
    verified: bool = True,
    verification_status: str = "OK"
) -> ActionResult:
    """Creates a standard successful ActionResult for browser operations."""
    payload = data or {}
    payload["site"] = site
    payload["task_state"] = BrowserTaskState.COMPLETED.value

    logger.info(
        f"[BROWSER][RESULT] success=true action={action} site={site} "
        f"verified={verified} status={verification_status} duration_ms={duration_ms:.1f}"
    )

    return ActionResult(
        success=True,
        action=action,
        message=message,
        data=payload,
        duration_ms=duration_ms,
        verified=verified,
        verification_status=verification_status,
        status="SUCCESS",
        status_string="success"
    )


def create_browser_failure(
    action: str,
    error_type: str,
    message: str,
    site: str,
    data: Optional[Dict[str, Any]] = None,
    duration_ms: float = 0.0,
    verification_status: str = "FAILED"
) -> ActionResult:
    """Creates a standard failed ActionResult for browser operations."""
    payload = data or {}
    payload["site"] = site
    payload["error_type"] = error_type

    logger.warning(
        f"[BROWSER][ERROR] type={error_type} action={action} site={site} message='{message}'"
    )

    return ActionResult(
        success=False,
        action=action,
        message=message,
        data=payload,
        duration_ms=duration_ms,
        verified=False,
        verification_status=verification_status,
        error_type=error_type,
        status="FAILED",
        status_string="failure"
    )
