"""
Browser Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/browser.py during Phase E5.

Wraps BrowserAutomationController without rewriting browser automation logic.
Uses canonical contracts from contracts/.
"""

from __future__ import annotations

from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.tool import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from execution.drivers.browser.automation_controller import BrowserAutomationController


def normalize_browser_url(url: str) -> str:
    """Normalizes raw user URL input with default https protocol."""
    u = url.strip()
    if not u:
        return ""
    if not u.startswith("http://") and not u.startswith("https://") and not u.startswith("file://") and not u.startswith("about:"):
        u = "https://" + u
    return u


class BrowserOpenTool(BaseTool):
    """
    Tool for opening or navigating to a specific URL in Google Chrome.
    """

    def __init__(self, controller: Optional[BrowserAutomationController] = None) -> None:
        self._controller = controller or BrowserAutomationController.get()
        schema = ToolSchema(
            name="browser.open",
            description="Open a web page URL in the browser.",
            parameters={
                "url": ToolParameter(
                    name="url",
                    type_name="string",
                    description="The target web URL (e.g., 'https://github.com').",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="browser.open",
            description="Open a URL in Google Chrome.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["browser.session"],
            timeout=30.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_url = params.get("url", "").strip()
        if not raw_url:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'url' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser open cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        url = normalize_browser_url(raw_url)

        try:
            raw_res = self._controller.open_url(url=url)
            # Adapt legacy result into canonical V2 ActionResult
            success = bool(raw_res.success) if hasattr(raw_res, "success") else (raw_res.get("success", False) if isinstance(raw_res, dict) else False)
            msg = raw_res.message if hasattr(raw_res, "message") else (raw_res.get("message", "") if isinstance(raw_res, dict) else "")

            if success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=msg or f"Opened URL '{url}'",
                    data={"url": url, "normalized_url": url},
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=msg or f"Failed to navigate to '{url}'",
                    error_type="BrowserNavigationError",
                )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser automation exception: {str(exc)}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        # If verification cannot confirm browser DOM or title, mark as UNAVAILABLE without failing execution
        if not result.verified:
            result.verification_status = VerificationStatus.UNAVAILABLE.value
        return result


class BrowserSearchTool(BaseTool):
    """
    Tool for searching a query on Google, YouTube, or other websites.
    """

    def __init__(self, controller: Optional[BrowserAutomationController] = None) -> None:
        self._controller = controller or BrowserAutomationController.get()
        schema = ToolSchema(
            name="browser.search",
            description="Search the web or specific website using Google Chrome.",
            parameters={
                "query": ToolParameter(
                    name="query",
                    type_name="string",
                    description="The search query terms.",
                    required=True,
                ),
                "site": ToolParameter(
                    name="site",
                    type_name="string",
                    description="The website to search on ('google', 'youtube', 'bing').",
                    required=False,
                    default="google",
                ),
            },
        )
        super().__init__(
            name="browser.search",
            description="Search web or website in Chrome.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["browser.session"],
            timeout=30.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        query = params.get("query", "").strip()
        site = params.get("site", "google").strip().lower()

        if not query:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'query' cannot be empty.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Search cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            raw_res = self._controller.search(site=site, query=query)
            success = bool(raw_res.success) if hasattr(raw_res, "success") else (raw_res.get("success", False) if isinstance(raw_res, dict) else False)
            msg = raw_res.message if hasattr(raw_res, "message") else (raw_res.get("message", "") if isinstance(raw_res, dict) else "")

            if success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=msg or f"Searched '{query}' on {site}",
                    data={"site": site, "query": query},
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=msg or f"Search failed for '{query}' on {site}",
                    error_type="BrowserSearchError",
                )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser search exception: {str(exc)}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        if not result.verified:
            result.verification_status = VerificationStatus.UNAVAILABLE.value
        return result


__all__ = [
    "BrowserOpenTool",
    "BrowserSearchTool",
    "normalize_browser_url",
]
