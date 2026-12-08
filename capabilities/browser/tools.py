"""
Browser Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/browser.py during Phase E5.

Wraps BrowserAutomationController without rewriting browser automation logic.
Uses canonical contracts from contracts/.
"""

from __future__ import annotations

from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.tools.base import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from capabilities.browser.drivers.automation_controller import BrowserAutomationController
from logs.logger import logger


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
            description="Open a web page URL or launch Chrome browser.",
            parameters={
                "url": ToolParameter(
                    name="url",
                    type_name="string",
                    description="The target web URL (e.g., 'https://github.com'). Defaults to 'https://www.google.com'.",
                    required=False,
                    default="https://www.google.com",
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

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_url = (params.get("url") or "").strip()
        if not raw_url or raw_url.lower() in ("chrome", "browser", "google chrome", "web browser"):
            raw_url = "https://www.google.com"


        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser open cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        url = normalize_browser_url(raw_url)

        # Delegate via BrowserGoal to BrowserTaskManager
        try:
            from capabilities.browser.task_manager import BrowserTaskManager
            from contracts.browser import BrowserGoal
            btm = BrowserTaskManager.get_instance()
            browser_goal = BrowserGoal(
                goal_type="navigate",
                url=url,
                variables={"url": url, "domain": "browser"},
                milestones=["NAVIGATE"],
                raw_text=f"Navigate to {url}",
            )
            task_res = btm.execute_goal(browser_goal, cancellation_token=cancellation_token)
            if task_res.verified:
                return ActionResult.execution_success(
                    action=self.name,
                    message=task_res.summary or f"Opened URL '{url}'",
                    data={"url": url, "normalized_url": url},
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=task_res.error or f"Failed to navigate to '{url}'",
                    error_type="BrowserNavigationError",
                )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser navigation exception: {str(exc)}",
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

    def _do_execute(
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
            from capabilities.browser.task_manager import BrowserTaskManager
            from contracts.browser import BrowserGoal
            btm = BrowserTaskManager.get_instance()
            browser_goal = BrowserGoal(
                goal_type="search",
                query=query,
                platform=site,
                variables={"query": query, "site": site, "domain": "browser"},
                milestones=["SEARCH"],
                raw_text=f"Search {query} on {site}",
            )
            task_res = btm.execute_goal(browser_goal, cancellation_token=cancellation_token)
            res_data = {"site": site, "query": query}
            if hasattr(task_res, "extracted_data") and task_res.extracted_data is not None:
                res_data["extracted_data"] = task_res.extracted_data
                res_data["results"] = task_res.extracted_data
            if task_res.verified:
                return ActionResult.execution_success(
                    action=self.name,
                    message=task_res.summary or f"Searched '{query}' on {site}",
                    data=res_data,
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=task_res.error or f"Search failed for '{query}' on {site}",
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


class GenericBrowserAutomationTool(BaseTool):
    """
    Canonical, generic DOM-driven browser automation tool.
    Capable of performing any previously unknown web task through the generic substrate:
    NAVIGATE -> INSPECT DOM -> BUILD SEMANTIC DOM -> IDENTIFY ELEMENT -> ACT -> WAIT -> OBSERVE -> VERIFY -> EXTRACT RESULT
    """

    def __init__(self, engine: Optional[Any] = None) -> None:
        self._engine = engine
        schema = ToolSchema(
            name="browser.perform_web_task",
            description="Execute any generic web task through DOM-driven browser automation without website-specific tools.",
            parameters={
                "goal": ToolParameter(
                    name="goal",
                    type_name="string",
                    description="The web interaction goal (e.g. 'Find buses from Bangalore to Nellore for tomorrow', 'Find weather in Bangalore').",
                    required=True,
                ),
                "url": ToolParameter(
                    name="url",
                    type_name="string",
                    description="Optional starting URL.",
                    required=False,
                    default="",
                ),
                "max_steps": ToolParameter(
                    name="max_steps",
                    type_name="integer",
                    description="Maximum bounded steps in the action loop.",
                    required=False,
                    default=10,
                ),
            },
        )
        super().__init__(
            name="browser.perform_web_task",
            description="Perform a generic DOM-driven web automation task.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=60.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        goal = str(params.get("goal") or "").strip()
        url = str(params.get("url") or "").strip()
        max_steps = int(params.get("max_steps") or 10)

        if not goal:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'goal' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Web task cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            if self._engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                self._engine = get_generic_browser_engine()

            variables = params.get("variables")
            constraints = params.get("constraints")
            milestones = params.get("milestones")
            use_context_aware = bool(params.get("context_aware") or variables or constraints or milestones) or any(
                w in goal.lower() for w in ("book", "buy", "reserve", "ticket", "checkout", "passenger", "payment")
            )

            if use_context_aware and hasattr(self._engine, "run_context_aware_task"):
                task_res = self._engine.run_context_aware_task(
                    goal=goal,
                    variables=variables,
                    constraints=constraints,
                    milestones=milestones,
                    initial_url=url or None,
                    max_steps=max_steps,
                    cancellation_token=cancellation_token,
                )
            else:
                task_res = self._engine.run_web_task(
                    goal=goal,
                    initial_url=url or None,
                    max_steps=max_steps,
                    cancellation_token=cancellation_token,
                )

            if task_res.error and not task_res.data:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=task_res.error,
                    error_type="BrowserExecutionError",
                )

            return ActionResult.execution_success(
                action=self.name,
                message=task_res.summary or f"Completed web task: {goal}",
                data=task_res.data,
                verified=task_res.verified,
                verification_status=VerificationStatus.VERIFIED.value if task_res.verified else VerificationStatus.UNAVAILABLE.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Generic browser automation exception: {str(exc)}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        if result.success and result.data is not None:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class BrowserBusSearchTool(BaseTool):
    """
    Compatibility wrapper delegating to generic browser execution.
    Maintained for backward-compatible dispatch while utilizing the generic substrate.
    """

    def __init__(self, controller: Optional[BrowserAutomationController] = None) -> None:
        self._controller = controller or BrowserAutomationController.get()
        schema = ToolSchema(
            name="browser.search_buses",
            description="Search available buses, operators, and fares between two cities.",
            parameters={
                "origin": ToolParameter(
                    name="origin",
                    type_name="string",
                    description="Departure city (e.g. 'Bangalore').",
                    required=True,
                ),
                "destination": ToolParameter(
                    name="destination",
                    type_name="string",
                    description="Arrival city (e.g. 'Nellore').",
                    required=True,
                ),
                "date": ToolParameter(
                    name="date",
                    type_name="string",
                    description="Travel date (e.g. 'tomorrow', '29 September').",
                    required=False,
                    default="tomorrow",
                ),
            },
        )
        super().__init__(
            name="browser.search_buses",
            description="Search buses between cities.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=30.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        origin = str(params.get("origin") or "").strip().title()
        destination = str(params.get("destination") or "").strip().title()
        date_val = str(params.get("date") or "tomorrow").strip()

        if not origin or not destination:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameters 'origin' and 'destination' are required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Bus search cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        site = str(params.get("site") or "abhibus").lower().strip()
        from capabilities.browser.date_normalizer import parse_and_normalize_date, extract_and_normalize_date_from_text
        norm_date = parse_and_normalize_date(date_val) or extract_and_normalize_date_from_text(date_val) or date_val

        # Delegate completely to BrowserTaskManager via BrowserGoal
        try:
            from capabilities.browser.task_manager import BrowserTaskManager
            from contracts.browser import BrowserGoal
            btm = BrowserTaskManager.get_instance()

            browser_goal = BrowserGoal(
                goal_type="search_buses",
                platform=site,
                origin=origin,
                destination=destination,
                date=norm_date,
                variables={
                    "domain": "browser",
                    "goal": "search_bus",
                    "site": site,
                    "origin": origin,
                    "destination": destination,
                    "date": norm_date,
                    "travel_date": norm_date,
                },
                milestones=["SEARCH", "RESULTS"],
                raw_text=params.get("raw_text") or f"Search buses on {site} from {origin} to {destination} on {norm_date}",
            )

            task_res = btm.execute_goal(browser_goal, cancellation_token=cancellation_token)

            extracted_buses = task_res.data.get("buses") or []
            if task_res.verified and extracted_buses:
                summary = f"Found {len(extracted_buses)} matching bus services from {origin} to {destination} for {norm_date} on {site}."
                return ActionResult.execution_success(
                    action=self.name,
                    message=summary,
                    data={
                        "origin": origin,
                        "destination": destination,
                        "date": norm_date,
                        "site": site,
                        "service_count": len(extracted_buses),
                        "buses": extracted_buses,
                        "summary": summary,
                        "url": task_res.url or (task_res.data or {}).get("url", ""),
                        "title": task_res.title or (task_res.data or {}).get("title", ""),
                    },
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            else:
                err_msg = task_res.error or f"No verified bus results found from {origin} to {destination} on {norm_date} ({task_res.summary})"
                return ActionResult.execution_failure(
                    action=self.name,
                    error=err_msg,
                    error_type="BusSearchVerificationFailed" if not task_res.verified else "NoResultsFound",
                    data={
                        "origin": origin,
                        "destination": destination,
                        "date": norm_date,
                        "site": site,
                        "buses": [],
                        "url": task_res.url,
                        "title": task_res.title,
                    },
                )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Bus search automation failed: {exc}",
                error_type="BrowserExecutionError",
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        # TOOL_SUCCESS != MILESTONE_VERIFIED != GOAL_VERIFIED
        # Requires actual extracted records and valid result url
        buses = result.data.get("buses") if result.data else None
        if result.success and buses and len(buses) > 0 and result.verified:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


BrowserSearchBusesTool = BrowserBusSearchTool


class BrowserExtractResultsTool(BaseTool):
    """Tool for extracting and normalizing structured listings from browser search."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="browser.extract_results",
            description="Extract structured results from the active browser view.",
            parameters={},
        )
        super().__init__(
            name="browser.extract_results",
            description="Extract browser search results.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["BROWSER"],
            timeout=10.0,
            has_verification=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        from capabilities.browser.generic_engine import get_generic_browser_engine
        engine = get_generic_browser_engine()
        extracted = engine.extract_structured()
        return ActionResult.execution_success(
            action=self.name,
            message="Extracted structured search results.",
            data={"extracted": True, "results": extracted},
            verified=True,
            verification_status=VerificationStatus.VERIFIED.value,
        )

    def verify(self, params: Dict[str, Any], result: ActionResult, context: Optional[Any] = None) -> ActionResult:
        result.verified = True
        return result


class BrowserClickTool(BaseTool):
    """
    DOM-first tool for clicking an interactive element or button on the active browser page.
    Operates strictly within the browser page context without taking over OS mouse/focus.
    """

    def __init__(self, engine: Optional[Any] = None) -> None:
        self._engine = engine
        schema = ToolSchema(
            name="browser.click",
            description="Click a button, link, or interactive element on the active browser page.",
            parameters={
                "target": ToolParameter(
                    name="target",
                    type_name="string",
                    description="The element identifier, label, text, or selector to click (e.g. 'source button', 'Search').",
                    required=True,
                ),
                "role": ToolParameter(
                    name="role",
                    type_name="string",
                    description="Optional ARIA role of the element (e.g. 'button', 'link').",
                    required=False,
                    default="",
                ),
            },
        )
        super().__init__(
            name="browser.click",
            description="Click an element on the active browser page.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        target = str(params.get("target") or params.get("element_id") or "").strip()
        if not target:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'target' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Click cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        # Invariant: Direct microsteps cannot bypass BrowserTaskManager or execute ungrounded
        from capabilities.browser.task_manager import BrowserTaskManager
        btm = BrowserTaskManager.get_instance()
        active_obs = btm.get_active_observation()
        if active_obs is None and self._engine is not None and getattr(self._engine, "_simulated_page_html", None) is not None:
            dom = self._engine.get_semantic_dom()
            from contracts.browser import BrowserObservation
            active_obs = BrowserObservation(
                observation_id="obs_simulated",
                url=dom.url,
                title=dom.title,
                interactive_elements=dom.elements,
                semantic_dom=dom,
            )

        if active_obs is None:
            logger.warning(
                f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED direct execution of '{self.name}' "
                f"without active BrowserTaskManager observation: target='{target}'"
            )
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Direct browser microstep execution blocked: no active observation for target '{target}'. All browser tasks must be submitted through BrowserTaskManager.",
                error_type="ELEMENT_NOT_FOUND",
            )

        # Ground against active observation
        el = active_obs.get_element_by_id(target)
        if not el:
            from capabilities.browser.semantic_resolver import get_semantic_resolver
            resolved = get_semantic_resolver().resolve(target, active_obs, expected_role="button")
            if resolved.success and resolved.element_id:
                target = resolved.element_id
            else:
                logger.warning(
                    f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED target '{target}' not found in active observation {active_obs.observation_id}"
                )
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Element '{target}' not found in current observation '{active_obs.observation_id}'.",
                    error_type="ELEMENT_NOT_FOUND",
                )

        try:
            if self._engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                self._engine = get_generic_browser_engine()

            res = self._engine.click(target=target)
            if res.success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=res.message or f"Clicked '{target}'",
                    data={"target": target, "action": "click"},
                    verified=res.verified,
                    verification_status=VerificationStatus.VERIFIED.value if res.verified else VerificationStatus.UNAVAILABLE.value,
                )

            return ActionResult.execution_failure(
                action=self.name,
                error=res.error or f"Failed to click '{target}'",
                error_type="BrowserClickError",
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser click exception: {exc}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        if result.success:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class BrowserTypeTool(BaseTool):
    """
    DOM-first tool for typing text into an input field or textbox on the active browser page.
    Operates strictly within the browser page context without taking over OS keyboard/focus.
    """

    def __init__(self, engine: Optional[Any] = None) -> None:
        self._engine = engine
        schema = ToolSchema(
            name="browser.type",
            description="Type text into an input field, textbox, or search field on the active browser page.",
            parameters={
                "target": ToolParameter(
                    name="target",
                    type_name="string",
                    description="The target field, input box label, placeholder, or selector (e.g. 'source field', 'From').",
                    required=True,
                ),
                "text": ToolParameter(
                    name="text",
                    type_name="string",
                    description="The text to type into the field (e.g. 'Nellore').",
                    required=False,
                    default="",
                ),
                "value": ToolParameter(
                    name="value",
                    type_name="string",
                    description="Alias for text.",
                    required=False,
                    default="",
                ),
                "button_target": ToolParameter(
                    name="button_target",
                    type_name="string",
                    description="Optional button or dropdown trigger to click before typing.",
                    required=False,
                    default="",
                ),
            },
        )
        super().__init__(
            name="browser.type",
            description="Type text into a field on the active browser page.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        text_val = str(params.get("text") or params.get("value") or "").strip()
        target = str(params.get("target") or params.get("field") or params.get("element_id") or "").strip()
        button_target = str(params.get("button_target") or "").strip()

        if not target and button_target:
            target = button_target
            button_target = ""

        if not target:
            target = "textbox"

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Input cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        # Invariant: Direct microsteps cannot bypass BrowserTaskManager or execute ungrounded
        from capabilities.browser.task_manager import BrowserTaskManager
        btm = BrowserTaskManager.get_instance()
        active_obs = btm.get_active_observation()
        if active_obs is None and self._engine is not None and getattr(self._engine, "_simulated_page_html", None) is not None:
            dom = self._engine.get_semantic_dom()
            from contracts.browser import BrowserObservation
            active_obs = BrowserObservation(
                observation_id="obs_simulated",
                url=dom.url,
                title=dom.title,
                interactive_elements=dom.elements,
                semantic_dom=dom,
            )

        if active_obs is None:
            logger.warning(
                f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED direct execution of '{self.name}' "
                f"without active BrowserTaskManager observation: target='{target}'"
            )
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Direct browser microstep execution blocked: no active observation for target '{target}'. All browser tasks must be submitted through BrowserTaskManager.",
                error_type="ELEMENT_NOT_FOUND",
            )

        el = active_obs.get_element_by_id(target)
        if not el:
            from capabilities.browser.semantic_resolver import get_semantic_resolver
            resolved = get_semantic_resolver().resolve(target, active_obs, expected_role="textbox")
            if resolved.success and resolved.element_id:
                target = resolved.element_id
            else:
                logger.warning(
                    f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED target '{target}' not found in active observation {active_obs.observation_id}"
                )
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Element '{target}' not found in current observation '{active_obs.observation_id}'.",
                    error_type="ELEMENT_NOT_FOUND",
                )

        try:
            if self._engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                self._engine = get_generic_browser_engine()

            # If button_target specified, click it first to reveal or activate input
            if button_target:
                self._engine.click(target=button_target)

            res = self._engine.type(target=target, value=text_val)
            if res.success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=res.message or f"Entered '{text_val}' into '{target}'",
                    data={"target": target, "text": text_val, "action": "type"},
                    verified=res.verified,
                    verification_status=VerificationStatus.VERIFIED.value if res.verified else VerificationStatus.UNAVAILABLE.value,
                )

            return ActionResult.execution_failure(
                action=self.name,
                error=res.error or f"Failed to type into '{target}'",
                error_type="BrowserInputError",
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser type exception: {exc}",
                error_type=type(exc).__name__,
            )


class BrowserSelectTool(BaseTool):
    """
    DOM-first tool for selecting options or dates on the active browser page.
    Operates strictly within the browser page context without desktop fallback.
    """

    def __init__(self, engine: Optional[Any] = None) -> None:
        self._engine = engine
        schema = ToolSchema(
            name="browser.select",
            description="Select an option, date, or dropdown item on the active browser page.",
            parameters={
                "target": ToolParameter(
                    name="target",
                    type_name="string",
                    description="The target field, dropdown, or date control (e.g. 'date', 'option').",
                    required=True,
                ),
                "value": ToolParameter(
                    name="value",
                    type_name="string",
                    description="The value, date, or option label to select (e.g. '15 October 2026').",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="browser.select",
            description="Select an option or date in the active browser page.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        target = str(params.get("target") or params.get("element_id") or "option").strip()
        val = str(params.get("value") or params.get("text") or "").strip()

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Selection cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        # Invariant: Direct microsteps cannot bypass BrowserTaskManager or execute ungrounded
        from capabilities.browser.task_manager import BrowserTaskManager
        btm = BrowserTaskManager.get_instance()
        active_obs = btm.get_active_observation()
        if active_obs is None and self._engine is not None and getattr(self._engine, "_simulated_page_html", None) is not None:
            dom = self._engine.get_semantic_dom()
            from contracts.browser import BrowserObservation
            active_obs = BrowserObservation(
                observation_id="obs_simulated",
                url=dom.url,
                title=dom.title,
                interactive_elements=dom.elements,
                semantic_dom=dom,
            )

        if active_obs is None:
            logger.warning(
                f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED direct execution of '{self.name}' "
                f"without active BrowserTaskManager observation: target='{target}'"
            )
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Direct browser microstep execution blocked: no active observation for target '{target}'. All browser tasks must be submitted through BrowserTaskManager.",
                error_type="ELEMENT_NOT_FOUND",
            )

        el = active_obs.get_element_by_id(target)
        if not el:
            from capabilities.browser.semantic_resolver import get_semantic_resolver
            resolved = get_semantic_resolver().resolve(target, active_obs, expected_role="combobox")
            if resolved.success and resolved.element_id:
                target = resolved.element_id
            else:
                logger.warning(
                    f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED target '{target}' not found in active observation {active_obs.observation_id}"
                )
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Element '{target}' not found in current observation '{active_obs.observation_id}'.",
                    error_type="ELEMENT_NOT_FOUND",
                )

        try:
            if self._engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                self._engine = get_generic_browser_engine()

            res = self._engine.select(target=target, value=val)
            if not res.success:
                # If select failed, try typing the value into the control
                res = self._engine.type(target=target, value=val)

            if res.success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=res.message or f"Selected '{val}' in '{target}'",
                    data={"target": target, "value": val, "action": "select"},
                    verified=res.verified,
                    verification_status=VerificationStatus.VERIFIED.value if res.verified else VerificationStatus.UNAVAILABLE.value,
                )

            return ActionResult.execution_failure(
                action=self.name,
                error=res.error or f"Failed to select '{val}' in '{target}'",
                error_type="BrowserSelectionError",
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser select exception: {exc}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        if result.success:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        if result.success:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


__all__ = [
    "GenericBrowserAutomationTool",
    "BrowserOpenTool",
    "BrowserSearchTool",
    "BrowserBusSearchTool",
    "BrowserExtractResultsTool",
    "BrowserClickTool",
    "BrowserTypeTool",
    "BrowserSelectTool",
    "normalize_browser_url",
]
