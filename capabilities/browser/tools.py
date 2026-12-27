"""
Browser Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/browser.py during Phase E5.

Wraps BrowserAutomationController without rewriting browser automation logic.
Uses canonical contracts from contracts/.
"""

from __future__ import annotations

from typing import Dict, Any, List, Optional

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


def _extract_canonical_execution_meta(context: Optional[Any]) -> Dict[str, str]:
    """Extracts JSON-safe parent task / plan / attempt / session identifiers from TaskContext."""
    if context is None:
        return {}
    meta: Dict[str, str] = {}
    ctx_meta = getattr(context, "metadata", None)
    if isinstance(ctx_meta, dict):
        for k in ("parent_task_id", "plan_id", "plan_version", "step_id", "attempt_id", "request_id", "session_id", "turn_id", "canonical_lock_owner"):
            val = str(ctx_meta.get(k) or "").strip()
            if val:
                meta[k] = val
    raw_task_id = str(getattr(context, "task_id", None) or "").strip()
    if raw_task_id:
        meta.setdefault("canonical_lock_owner", raw_task_id)
        meta.setdefault("parent_task_id", raw_task_id)
        meta.setdefault("scheduler_step_id", raw_task_id)
    for attr, dest in (("session_id", "session_id"), ("turn_id", "turn_id")):
        val = str(getattr(context, attr, None) or "").strip()
        if val and dest not in meta:
            meta[dest] = val
    return meta


_INTERNAL_PROGRAMMING_EXCEPTIONS = (
    AttributeError,
    TypeError,
    KeyError,
    NameError,
    IndexError,
    UnboundLocalError,
    ImportError,
    SyntaxError,
    AssertionError,
    NotImplementedError,
)


def _is_internal_programming_error(exc: BaseException) -> bool:
    """Returns True for non-transient internal Python bugs that must fail immediately without retry."""
    return isinstance(exc, _INTERNAL_PROGRAMMING_EXCEPTIONS)


_SENSITIVE_URL_MUTATION_TERMS = (
    "checkout",
    "payment",
    "pay-now",
    "purchase",
    "billing",
    "transfer",
    "wire",
    "delete",
    "deactivate",
    "authorize",
    "oauth/authorize",
)


def _resolve_active_browser_observation(engine: Optional[Any]) -> Optional[Any]:
    from capabilities.browser.task_manager import BrowserTaskManager
    btm = BrowserTaskManager.get_instance()
    active_obs = btm.get_active_observation()
    if engine is not None and getattr(engine, "_simulated_page_html", None) is not None:
        sim_url = str(getattr(engine, "_simulated_url", "") or getattr(engine, "_simulated_page_url", "") or "")
        if active_obs is None or (sim_url and str(getattr(active_obs, "url", "") or "") != sim_url):
            dom = engine.get_semantic_dom()
            from contracts.browser import BrowserObservation
            active_obs = BrowserObservation(
                observation_id="obs_simulated",
                url=dom.url,
                title=dom.title,
                interactive_elements=dom.elements,
                semantic_dom=dom,
            )
    return active_obs


class BrowserOpenTool(BaseTool):
    """
    Tool for opening or navigating to a specific URL in Google Chrome.
    Supports bounded primitive operations ('navigate', 'back', 'refresh')
    when called by BrowserTaskManager through ToolCallingLayer.
    """

    def __init__(self, controller: Optional[BrowserAutomationController] = None) -> None:
        self._controller = controller
        schema = ToolSchema(
            name="browser.open",
            description="Open a web page URL, go back, or refresh Chrome browser.",
            parameters={
                "url": ToolParameter(
                    name="url",
                    type_name="string",
                    description="The target web URL (e.g., 'https://github.com'). Defaults to 'https://www.google.com'.",
                    required=False,
                    default="https://www.google.com",
                ),
                "operation": ToolParameter(
                    name="operation",
                    type_name="string",
                    description="Operation mode: 'navigate', 'back', or 'refresh'.",
                    required=False,
                    default="navigate",
                    enum_values=["navigate", "back", "refresh"],
                ),
                "primitive": ToolParameter(
                    name="primitive",
                    type_name="boolean",
                    description="Internal flag for single-step primitive navigation without re-entering BrowserTaskManager goal loop.",
                    required=False,
                    default=False,
                ),
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation_id.", required=False, default=""),
                "document_id": ToolParameter(name="document_id", type_name="string", description="Bound document_id.", required=False, default=""),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Bound tab_id.", required=False, default=""),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound browser_session_id.", required=False, default=""),
                "irreversible": ToolParameter(name="irreversible", type_name="boolean", description="Set true if navigation commits an external side effect.", required=False, default=False),
            },
        )
        output_schema = ToolSchema(
            name="browser.open.output",
            description="Structured output of browser.open",
            parameters={
                "url": ToolParameter(name="url", type_name="string", description="Opened URL", required=False),
                "normalized_url": ToolParameter(name="normalized_url", type_name="string", description="Normalized URL", required=False),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Active browser session ID", required=False),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Active tab ID", required=False),
            },
        )
        super().__init__(
            name="browser.open",
            description="Open a URL in Google Chrome.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["browser.session"],
            timeout=30.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        p = params or {}
        if bool(p.get("irreversible")) or str(p.get("risk_unknown") or "").lower() in ("1", "true", "yes"):
            return PermissionLevel.CONFIRMATION_REQUIRED
        op = str(p.get("operation") or "navigate").strip().lower()
        if op == "navigate":
            url_low = str(p.get("url") or "").lower()
            if any(term in url_low for term in _SENSITIVE_URL_MUTATION_TERMS):
                return PermissionLevel.CONFIRMATION_REQUIRED
        return PermissionLevel.SAFE_WRITE

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_url = (params.get("url") or "").strip()
        op = str(params.get("operation") or "navigate").strip().lower()
        is_primitive = bool(params.get("primitive")) or op in ("back", "refresh")
        if not raw_url or raw_url.lower() in ("chrome", "google chrome"):
            raw_url = "about:blank"
        elif raw_url.lower() in ("browser", "web browser"):
            raw_url = "https://www.google.com"

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser open cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        url = normalize_browser_url(raw_url)
        from capabilities.browser.context_builder import redact_url_secrets
        from capabilities.browser.url_normalizer import resolve_navigation_target
        nav_resolved = resolve_navigation_target(raw_url)
        if nav_resolved and nav_resolved.get("url"):
            url = nav_resolved["url"]
        safe_url = redact_url_secrets(url)

        if is_primitive:
            try:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                from capabilities.browser.task_manager import BrowserTaskManager

                btm = BrowserTaskManager.get_instance()
                active_ctx = btm.get_active_context()
                active_obs = btm.get_active_observation()
                req_sess = str(params.get("browser_session_id") or "").strip()
                active_sess = str(
                    getattr(active_obs, "browser_session_id", "")
                    or getattr(active_ctx, "browser_session_id", "")
                    or ""
                ).strip()
                if req_sess and active_sess and req_sess != active_sess:
                    return ActionResult.execution_failure(
                        action=self.name,
                        error=f"Browser session mismatch: expected '{req_sess}', active is '{active_sess}'.",
                        error_type="SESSION_MISMATCH",
                        retryable=False,
                    )

                engine = get_generic_browser_engine()
                if op == "back":
                    res = engine.go_back()
                elif op == "refresh":
                    res = engine.refresh()
                else:
                    res = engine.navigate(url)
                if res.success:
                    btm.invalidate_observation(
                        task_id=getattr(active_ctx, "task_id", None),
                        reason=f"primitive_{op}",
                    )
                    return ActionResult.execution_success(
                        action=self.name,
                        message=res.message or f"Executed browser.{op}",
                        data={
                            "operation": op,
                            "url": safe_url,
                            "normalized_url": safe_url,
                            "browser_session_id": active_sess or req_sess,
                            "tab_id": str(
                                getattr(active_obs, "tab_id", "")
                                or getattr(active_ctx, "active_tab_id", "")
                                or params.get("tab_id")
                                or ""
                            ),
                        },
                        verified=bool(getattr(res, "verified", True)),
                        verification_status=VerificationStatus.VERIFIED.value if getattr(res, "verified", True) else VerificationStatus.UNAVAILABLE.value,
                    )
                return ActionResult.execution_failure(
                    action=self.name,
                    error=res.error or f"Browser {op} failed for '{safe_url}'",
                    error_type="BrowserNavigationError",
                )
            except Exception as exc:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Browser {op} exception: {exc}",
                    error_type=type(exc).__name__,
                    retryable=not _is_internal_programming_error(exc),
                )

        # Delegate via BrowserGoal to BrowserTaskManager
        try:
            from capabilities.browser.task_manager import BrowserTaskManager
            from contracts.browser import BrowserGoal
            btm = BrowserTaskManager.get_instance()
            goal_vars = {"url": url, "domain": "browser", "require_account_profile": False}
            if params.get("requested_browser"):
                goal_vars["requested_browser"] = str(params["requested_browser"])
            goal_vars.update(_extract_canonical_execution_meta(context))
            browser_goal = BrowserGoal(
                goal_type="navigate",
                url=url,
                variables=goal_vars,
                milestones=["NAVIGATE"],
                raw_text=f"Navigate to {safe_url}",
            )
            task_res = btm.execute_goal(browser_goal, cancellation_token=cancellation_token)
            if task_res.verified:
                out_data = {"url": safe_url, "normalized_url": safe_url}
                if isinstance(getattr(task_res, "data", None), dict):
                    out_data.update({k: v for k, v in task_res.data.items() if k in ("actual_url", "title", "excerpt", "browser_selection", "browser_session_id", "tab_id", "profile_id")})
                return ActionResult.execution_success(
                    action=self.name,
                    message=task_res.summary or f"Opened URL '{safe_url}'",
                    data=out_data,
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            else:
                if isinstance(getattr(task_res, "data", None), dict) and task_res.data.get("waiting_for_user"):
                    return ActionResult(
                        success=False,
                        action=self.name,
                        message=task_res.summary or "Waiting for user browser profile or action",
                        data=task_res.data,
                        verified=False,
                        execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
                        error_code="WAITING_FOR_USER",
                        retryable=False,
                    )
                err_code = str(getattr(task_res, "error", None) or "BrowserNavigationError")
                non_retryable = any(k in err_code for k in ("NoUsableCDPSession", "CHROME_", "DEFAULT_USER_DATA_DIR", "Invalid", "SecurityMissingAuthority"))
                return ActionResult.execution_failure(
                    action=self.name,
                    error=task_res.summary or task_res.error or f"Failed to navigate to '{safe_url}'",
                    error_type=err_code,
                    retryable=not non_retryable,
                    metadata={"error_classification": "environment_failure" if non_retryable else "recoverable"},
                )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser navigation exception: {str(exc)}",
                error_type=type(exc).__name__,
                retryable=not _is_internal_programming_error(exc),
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
        self._controller = controller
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
        raw_site = str(params.get("site") or "").strip().lower()
        site = raw_site or "google"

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
            import urllib.parse
            from capabilities.browser.task_manager import BrowserTaskManager
            from capabilities.browser.url_normalizer import SEARCH_TEMPLATES, extract_explicit_source_site
            from contracts.browser import BrowserGoal
            btm = BrowserTaskManager.get_instance()

            # Phase V3-C.1: Preserve explicit destination site from caller goal/context
            # instead of silently defaulting to Google when another site was requested/opened!
            if (not raw_site or raw_site == "google") and context is not None:
                cand_texts = [
                    str(getattr(context, "original_goal", "") or ""),
                    str(getattr(context, "goal", "") or ""),
                    str(getattr(context, "user_request", "") or ""),
                ]
                if isinstance(context, dict):
                    cand_texts.extend([
                        str(context.get("original_goal") or ""),
                        str(context.get("goal") or ""),
                        str(context.get("url") or ""),
                        str(context.get("site") or ""),
                    ])
                for ct in cand_texts:
                    inferred = extract_explicit_source_site(ct)
                    if inferred and inferred != "google":
                        site = inferred
                        break
                # Also honor explicit URL from previous browser.open step when site wasn't forced to google
                if site == "google" and not raw_site:
                    prev_url = ""
                    if isinstance(context, dict):
                        prev_url = str(context.get("current_url") or context.get("last_url") or "")
                    else:
                        prev_url = str(getattr(context, "current_url", "") or getattr(context, "last_url", "") or "")
                    if prev_url:
                        inferred_prev = extract_explicit_source_site(prev_url)
                        if inferred_prev and inferred_prev != "google":
                            site = inferred_prev

            # Normalize aliases (e.g. 'en.wikipedia.org' -> 'wikipedia')
            site_key = site.split(".")[0] if site not in SEARCH_TEMPLATES and site.split(".")[0] in SEARCH_TEMPLATES else site
            if site_key == "en" and "wikipedia" in site:
                site_key = "wikipedia"
            if site_key in SEARCH_TEMPLATES:
                search_tmpl = SEARCH_TEMPLATES[site_key]
                search_url = search_tmpl.format(query=urllib.parse.quote_plus(query))
                site = site_key
            elif raw_site in ("", "google") and site == "google":
                search_url = SEARCH_TEMPLATES["google"].format(query=urllib.parse.quote_plus(query))
            else:
                # Unknown non-Google site requested: construct explicit site search URL or fail clearly (never silent Google!)
                search_url = SEARCH_TEMPLATES["google"].format(query=urllib.parse.quote_plus(f"site:{site} {query}"))
            goal_vars = {
                "query": query,
                "site": site,
                "url": search_url,
                "domain": "browser",
                "require_account_profile": False,
            }
            goal_vars.update(_extract_canonical_execution_meta(context))
            browser_goal = BrowserGoal(
                goal_type="search",
                url=search_url,
                query=query,
                platform=site,
                variables=goal_vars,
                milestones=["SEARCH"],
                raw_text=f"Search {query} on {site}",
            )
            task_res = btm.execute_goal(browser_goal, cancellation_token=cancellation_token)
            res_data = {"site": site, "query": query, "url": search_url}
            if isinstance(getattr(task_res, "data", None), dict):
                for k in ("actual_url", "title", "excerpt", "browser_selection", "browser_session_id", "tab_id", "profile_id"):
                    if k in task_res.data:
                        res_data[k] = task_res.data[k]
            if res_data.get("actual_url"):
                res_data["url"] = res_data["actual_url"]
            if hasattr(task_res, "extracted_data") and task_res.extracted_data is not None:
                res_data["extracted_data"] = task_res.extracted_data
                res_data["results"] = task_res.extracted_data
            if task_res.verified:
                if "search_result" not in res_data and "results" not in res_data:
                    res_data["search_result"] = {
                        "site": site,
                        "query": query,
                        "url": res_data.get("url", search_url),
                        "title": getattr(task_res, "title", "") or res_data.get("title", ""),
                        "excerpt": res_data.get("excerpt", ""),
                    }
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
                retryable=not _is_internal_programming_error(exc),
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
                    default=15,
                ),
                "site": ToolParameter(
                    name="site",
                    type_name="string",
                    description="Optional target site keyword (e.g., 'wikipedia').",
                    required=False,
                    default="",
                ),
                "query": ToolParameter(
                    name="query",
                    type_name="string",
                    description="Optional search query for autonomous lookup.",
                    required=False,
                    default="",
                ),
                "variables": ToolParameter(
                    name="variables",
                    type_name="object",
                    description="Optional structured variables.",
                    required=False,
                ),
                "constraints": ToolParameter(
                    name="constraints",
                    type_name="object",
                    description="Optional task constraints.",
                    required=False,
                ),
                "milestones": ToolParameter(
                    name="milestones",
                    type_name="array",
                    description="Optional milestone sequence.",
                    required=False,
                ),
            },
        )
        super().__init__(
            name="browser.perform_web_task",
            description="Perform a generic DOM-driven web automation task.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["browser.session"],
            has_verification=True,
            supports_cancellation=True,
            timeout=180.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        goal = str(params.get("goal") or "").strip()
        url = str(params.get("url") or "").strip()
        max_steps = int(params.get("max_steps") or 15)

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
            from capabilities.browser.url_normalizer import extract_browser_goal_metadata
            g_meta = extract_browser_goal_metadata(goal)
            variables = dict(params.get("variables") or {})
            variables.update(_extract_canonical_execution_meta(context))
            for k_meta in ("origin", "destination", "time_window", "top_k", "date", "source_constraint", "required_domains", "prefers_open_page"):
                if k_meta in g_meta and g_meta[k_meta] and k_meta not in variables:
                    variables[k_meta] = g_meta[k_meta]
            if params.get("date") and "date" not in variables:
                variables["date"] = str(params["date"])
                variables["travel_date"] = str(params["date"])
            if params.get("operation") and "operation" not in variables:
                variables["operation"] = str(params["operation"])
            site_val = str(params.get("site") or params.get("platform") or variables.get("site") or g_meta.get("site") or "").strip().lower()
            query_val = str(params.get("query") or variables.get("query") or g_meta.get("query") or "").strip()
            if not url:
                url = str(variables.get("resolved_url") or g_meta.get("url") or "").strip()
            if site_val:
                variables["site"] = site_val
                if not url:
                    from capabilities.browser.url_normalizer import KNOWN_WEBSITES, SEARCH_TEMPLATES
                    if query_val and site_val in SEARCH_TEMPLATES:
                        import urllib.parse
                        url = SEARCH_TEMPLATES[site_val].format(query=urllib.parse.quote_plus(query_val))
                    elif site_val in KNOWN_WEBSITES:
                        url = KNOWN_WEBSITES[site_val]
            if query_val:
                variables["query"] = query_val
            if url:
                variables.setdefault("url", url)
            constraints = dict(params.get("constraints") or {})
            for ck, cv in (
                ("deliverables", g_meta.get("deliverables", [])),
                ("prohibitions", g_meta.get("prohibitions", [])),
                ("required_fragments", g_meta.get("required_fragments", [])),
                ("required_domains", g_meta.get("required_domains", [])),
                ("source_constraint", g_meta.get("source_constraint", "")),
                ("no_booking", bool(g_meta.get("no_booking", False))),
            ):
                if cv and ck not in constraints:
                    constraints[ck] = cv
            if g_meta.get("time_window") and "time_window" not in constraints:
                constraints["time_window"] = g_meta["time_window"]
            if g_meta.get("top_k") and "top_k" not in constraints:
                constraints["top_k"] = g_meta["top_k"]
            milestones = list(params.get("milestones") or [])

            from capabilities.browser.generic_engine import get_generic_browser_engine
            eng_ref = self._engine
            if eng_ref is None:
                default_eng = get_generic_browser_engine()
                if getattr(default_eng, "_simulated_page_html", None) is not None:
                    eng_ref = default_eng

            if eng_ref is not None:
                use_context_aware = bool(
                    params.get("context_aware")
                    or params.get("variables")
                    or params.get("constraints")
                    or milestones
                ) or any(
                    w in goal.lower() for w in ("book", "buy", "reserve", "ticket", "checkout", "passenger", "payment")
                )
                if use_context_aware and hasattr(eng_ref, "run_context_aware_task"):
                    task_res = eng_ref.run_context_aware_task(
                        goal=goal,
                        variables=variables,
                        constraints=constraints,
                        milestones=milestones or None,
                        initial_url=url or None,
                        max_steps=max_steps,
                        cancellation_token=cancellation_token,
                    )
                else:
                    task_res = eng_ref.run_web_task(
                        goal=goal,
                        initial_url=url or None,
                        max_steps=max_steps,
                        cancellation_token=cancellation_token,
                    )
            else:
                from capabilities.browser.task_manager import BrowserTaskManager
                from contracts.browser import BrowserGoal

                variables.setdefault("autonomous_mode", True)
                btm = BrowserTaskManager.get_instance()
                existing_ctx = None
                resume_id = str(params.get("resume_browser_task_id") or "").strip()
                if resume_id:
                    existing_ctx = btm.state_store.load_browser_task_context(resume_id)
                if existing_ctx is None and (variables.get("scheduler_step_id") or variables.get("parent_task_id")):
                    try:
                        existing_ctx = btm.state_store.find_latest_browser_task(
                            scheduler_step_id=str(variables.get("scheduler_step_id") or ""),
                            parent_task_id=str(variables.get("parent_task_id") or ""),
                        )
                    except Exception:
                        try:
                            existing_ctx = btm.state_store.find_waiting_browser_task(
                                scheduler_step_id=str(variables.get("scheduler_step_id") or ""),
                                parent_task_id=str(variables.get("parent_task_id") or ""),
                            )
                        except Exception:
                            existing_ctx = None
                existing_status = str(getattr(getattr(existing_ctx, "status", None), "value", getattr(existing_ctx, "status", ""))) if existing_ctx is not None else ""
                if existing_ctx is not None and existing_status == "WAITING_FOR_USER":
                    task_res = btm.resume_task(
                        existing_ctx.task_id,
                        user_input=str(params.get("user_response") or "Done"),
                        max_steps=max_steps,
                        cancellation_token=cancellation_token,
                    )
                elif existing_ctx is not None and existing_status in ("CHECKPOINT", "RECOVERY", "OBSERVING", "DECIDING", "ACTING", "VERIFYING", "BLOCKED"):
                    logger.info(
                        f"[BROWSER_ROUTER] Resuming durable browser_task={existing_ctx.task_id} "
                        f"status={existing_status} actions_used={(existing_ctx.budgets or {}).get('actions_used', 0)}"
                    )
                    if existing_status != "OBSERVING" and existing_status in ("CHECKPOINT", "RECOVERY", "BLOCKED"):
                        try:
                            existing_ctx.transition_to(BrowserTaskStateEnum.OBSERVING, reason="Resuming durable retry/checkpoint without resetting budgets")
                        except Exception:
                            pass
                    if variables:
                        existing_ctx.variables.update(variables)
                    task_res = btm.execute_task_loop(
                        existing_ctx,
                        cancellation_token=cancellation_token,
                        max_steps=max_steps,
                    )
                else:
                    eff_budgets = None
                    if existing_ctx is not None and existing_status == "FAILED":
                        # Canonical retry after terminal FAILED: carry forward cumulative budgets & prior facts without resetting progress
                        eff_budgets = dict(getattr(existing_ctx, "budgets", {}) or {})
                    browser_goal = BrowserGoal(
                        goal_type="web_task",
                        url=url or None,
                        query=query_val or goal,
                        platform=site_val or None,
                        origin=str(variables.get("origin") or "") or None,
                        destination=str(variables.get("destination") or "") or None,
                        date=str(variables.get("date") or "") or None,
                        variables=variables,
                        constraints=constraints,
                        milestones=milestones or ["NAVIGATE", "INTERACT", "COMPLETE"],
                        raw_text=goal,
                    )
                    if existing_ctx is not None and existing_status == "FAILED":
                        new_ctx = btm.create_task(
                            goal=goal,
                            variables=variables,
                            constraints=constraints,
                            milestones=milestones or ["NAVIGATE", "INTERACT", "COMPLETE"],
                            budgets=eff_budgets,
                        )
                        new_ctx.checkpoints = list(getattr(existing_ctx, "checkpoints", []) or [])
                        new_ctx.collected_facts = list(getattr(existing_ctx, "collected_facts", []) or [])
                        new_ctx.verified_completed_operations = list(getattr(existing_ctx, "verified_completed_operations", []) or [])
                        new_ctx.failed_strategies = list(getattr(existing_ctx, "failed_strategies", []) or [])
                        new_ctx.verification_debt = list(getattr(existing_ctx, "verification_debt", []) or [])
                        btm.state_store.save_browser_task_context(new_ctx)
                        task_res = btm.execute_task_loop(
                            new_ctx,
                            cancellation_token=cancellation_token,
                            max_steps=max_steps,
                        )
                    else:
                        task_res = btm.execute_goal(
                            browser_goal,
                            cancellation_token=cancellation_token,
                            max_steps=max_steps,
                        )

            res_data = dict(task_res.data) if isinstance(getattr(task_res, "data", None), dict) else {}
            if res_data.get("waiting_for_user"):
                return ActionResult(
                    success=False,
                    action=self.name,
                    message=task_res.summary or "User interaction required in browser",
                    data=res_data,
                    verified=False,
                    execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
                    error_code="WAITING_FOR_USER",
                    retryable=False,
                )

            if task_res.error or not task_res.verified:
                err_code = str(task_res.error or "BrowserGoalNotVerified")
                non_retry = any(
                    k in err_code
                    for k in (
                        "TaskBlockedError",
                        "CAPTCHA",
                        "NoUsableCDPSession",
                        "BudgetExceeded",
                        "MaxStepsExceeded",
                        "GoalEvidenceIncomplete",
                        "PermissionDenied",
                    )
                )
                return ActionResult.execution_failure(
                    action=self.name,
                    error=task_res.summary or err_code,
                    error_type=err_code,
                    retryable=not non_retry,
                    metadata={"partial_data": res_data} if res_data else {},
                )

            out_msg = str(res_data.get("answer") or task_res.summary or f"Completed web task: {goal}")
            return ActionResult.execution_success(
                action=self.name,
                message=out_msg,
                data=res_data,
                verified=True,
                verification_status=VerificationStatus.VERIFIED.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Generic browser automation exception: {str(exc)}",
                error_type=type(exc).__name__,
                retryable=not _is_internal_programming_error(exc),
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
        self._controller = controller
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

        # Delegate completely to BrowserTaskManager via BrowserGoal (consolidated under web_task loop)
        try:
            from capabilities.browser.task_manager import BrowserTaskManager
            from capabilities.browser.url_normalizer import KNOWN_WEBSITES, site_to_required_domain
            from contracts.browser import BrowserGoal
            btm = BrowserTaskManager.get_instance()
            resolved_url = str(params.get("url") or KNOWN_WEBSITES.get(site, "")).strip()
            req_dom = site_to_required_domain(site)
            goal_vars = {
                "domain": "browser",
                "goal": "search_bus",
                "operation": "availability_search",
                "site": site,
                "platform": site,
                "origin": origin,
                "destination": destination,
                "date": norm_date,
                "travel_date": norm_date,
                **({"url": resolved_url} if resolved_url else {}),
                "autonomous_mode": True,
            }
            goal_vars.update(_extract_canonical_execution_meta(context))

            browser_goal = BrowserGoal(
                goal_type="web_task",
                platform=site,
                url=resolved_url or None,
                origin=origin,
                destination=destination,
                date=norm_date,
                variables=goal_vars,
                constraints={
                    "deliverables": ["filtered_options"],
                    "no_booking": True,
                    "prohibitions": ["availability search only; do not book"],
                    **({"required_domains": [req_dom]} if req_dom else {}),
                    "source_constraint": site,
                },
                milestones=["NAVIGATE", "INTERACT", "COMPLETE"],
                raw_text=params.get("raw_text") or f"Check available buses from {origin} to {destination} on {norm_date} in {site}",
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
                error_type=type(exc).__name__ if _is_internal_programming_error(exc) else "BrowserExecutionError",
                retryable=not _is_internal_programming_error(exc),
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
            parameters={
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Expected managed browser session ID.", required=False, default=""),
            },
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
        from capabilities.browser.task_manager import BrowserTaskManager
        from capabilities.browser.context_builder import redact_browser_text
        btm = BrowserTaskManager.get_instance()
        active_obs = btm.get_active_observation()
        req_sess = str((params or {}).get("browser_session_id") or "").strip()
        active_sess = str(getattr(active_obs, "browser_session_id", "") or "").strip()
        if req_sess and active_sess and req_sess != active_sess:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser session mismatch: expected '{req_sess}', active is '{active_sess}'.",
                error_type="SESSION_MISMATCH",
            )
        engine = get_generic_browser_engine()
        extracted = engine.extract_structured()
        obs_url = str(getattr(active_obs, "url", "") or "")
        obs_title = redact_browser_text(str(getattr(active_obs, "title", "") or ""))
        obs_excerpt = redact_browser_text(str(getattr(active_obs, "visible_text_summary", "") or "")[:600])
        if btm.observation_provider.is_live() and hasattr(btm.observation_provider, "get_page_content"):
            try:
                live_html, live_url, live_title = btm.observation_provider.get_page_content(context=btm.get_active_task_context())
                if live_url:
                    obs_url = str(live_url)
                if live_title:
                    obs_title = redact_browser_text(str(live_title))
                if live_html:
                    extracted = btm.dom_analyzer.extract_structured_data(live_html)
            except Exception:
                pass
        if isinstance(extracted, str):
            extracted = redact_browser_text(extracted)
        elif isinstance(extracted, list):
            extracted = [
                {k: (redact_browser_text(v) if isinstance(v, str) else v) for k, v in item.items()}
                if isinstance(item, dict) else (redact_browser_text(item) if isinstance(item, str) else item)
                for item in extracted
            ]
        return ActionResult.execution_success(
            action=self.name,
            message=f"Extracted grounded browser content from {obs_title or obs_url or 'active page'}.",
            data={
                "extracted": True,
                "url": obs_url,
                "title": obs_title,
                "excerpt": obs_excerpt,
                "results": extracted,
            },
            verified=True,
            verification_status=VerificationStatus.VERIFIED.value,
        )

    def verify(self, params: Dict[str, Any], result: ActionResult, context: Optional[Any] = None) -> ActionResult:
        result.verified = True
        return result


_IRREVERSIBLE_CLICK_TERMS = (
    "submit",
    "pay",
    "payment",
    "purchase",
    "buy",
    "checkout",
    "place order",
    "order now",
    "book now",
    "confirm",
    "delete",
    "remove",
    "send",
    "transfer",
    "publish",
    "authorize",
)


def _validate_bound_browser_state(
    tool_name: str,
    params: Dict[str, Any],
    active_obs: Any,
    require_editable: bool = False,
    expected_role: str = "",
    engine: Optional[Any] = None,
) -> tuple[bool, str, Optional[str], Optional[str]]:
    """
    Validates session/tab/document/observation identity, element membership, and live actionability.
    Returns (ok, resolved_target, error_msg, error_type).
    """
    target = str(params.get("target") or params.get("field") or params.get("element_id") or "").strip()

    active_obs_id = str(getattr(active_obs, "observation_id", "") or "").strip()
    if active_obs_id in ("obs_bootstrap_nav", "obs_nav"):
        return (
            False,
            target,
            f"Element interaction '{tool_name}' requires a fresh post-navigation DOM observation (current is bootstrap marker '{active_obs_id}').",
            "STALE_OBSERVATION",
        )

    obs_id = str(params.get("observation_id") or "").strip()
    if obs_id and getattr(active_obs, "observation_id", "") and obs_id != active_obs.observation_id:
        return (
            False,
            target,
            f"Stale observation_id '{obs_id}'; active observation is '{active_obs.observation_id}'.",
            "STALE_OBSERVATION",
        )

    doc_id = str(params.get("document_id") or "").strip()
    active_doc_id = str(getattr(active_obs, "document_id", "") or "").strip()
    if doc_id and active_doc_id and doc_id != active_doc_id:
        return (
            False,
            target,
            f"Stale document_id '{doc_id}'; active document is '{active_doc_id}'.",
            "STALE_DOCUMENT",
        )

    tab_id = str(params.get("tab_id") or "").strip()
    active_tab_id = str(getattr(active_obs, "tab_id", "") or "").strip()
    if tab_id and active_tab_id and tab_id != active_tab_id:
        return (
            False,
            target,
            f"Tab mismatch: expected tab '{tab_id}', active tab is '{active_tab_id}'.",
            "TAB_MISMATCH",
        )

    sess_id = str(params.get("browser_session_id") or params.get("session_id") or "").strip()
    active_sess_id = str(getattr(active_obs, "browser_session_id", "") or "").strip()
    if sess_id and active_sess_id and sess_id != active_sess_id:
        return (
            False,
            target,
            f"Browser session mismatch: expected '{sess_id}', active is '{active_sess_id}'.",
            "SESSION_MISMATCH",
        )

    el = active_obs.get_element_by_id(target)
    if not el and expected_role:
        from capabilities.browser.semantic_resolver import get_semantic_resolver
        resolved = get_semantic_resolver().resolve(target, active_obs, expected_role=expected_role)
        if resolved.success and resolved.element_id:
            target = resolved.element_id
            el = active_obs.get_element_by_id(target)

    if not el:
        return (
            False,
            target,
            f"Element '{target}' not found in current observation '{active_obs.observation_id}'.",
            "ELEMENT_NOT_FOUND",
        )

    if getattr(el, "visible", True) is False:
        return False, target, f"Element '{target}' is not visible.", "ELEMENT_NOT_VISIBLE"
    if getattr(el, "enabled", True) is False:
        return False, target, f"Element '{target}' is disabled.", "ELEMENT_DISABLED"
    if require_editable and getattr(el, "editable", True) is False:
        return False, target, f"Element '{target}' is not editable.", "ELEMENT_NOT_EDITABLE"

    if engine is not None and hasattr(engine, "revalidate_element"):
        try:
            ok_live, live_reason = engine.revalidate_element(
                el,
                expected_doc_id=active_doc_id,
                require_editable=require_editable,
                dom=getattr(active_obs, "semantic_dom", None),
            )
        except TypeError:
            ok_live, live_reason = engine.revalidate_element(
                target,
                expected_doc_id=active_doc_id,
                require_editable=require_editable,
            )
        if not ok_live:
            err_kind = "ELEMENT_OCCLUDED" if "ELEMENT_OCCLUDED" in str(live_reason) else (
                "AMBIGUOUS_TARGET" if "AMBIGUOUS_TARGET" in str(live_reason) else "STALE_ELEMENT_REFERENCE"
            )
            return False, target, f"Live element revalidation failed: {live_reason}", err_kind

    return True, target, None, None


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
                "observation_id": ToolParameter(
                    name="observation_id",
                    type_name="string",
                    description="Expected observation_id from browser.observe.",
                    required=False,
                    default="",
                ),
                "document_id": ToolParameter(
                    name="document_id",
                    type_name="string",
                    description="Expected document_id from browser.observe.",
                    required=False,
                    default="",
                ),
                "tab_id": ToolParameter(
                    name="tab_id",
                    type_name="string",
                    description="Expected tab_id hosting the target element.",
                    required=False,
                    default="",
                ),
                "browser_session_id": ToolParameter(
                    name="browser_session_id",
                    type_name="string",
                    description="Expected managed browser session ID.",
                    required=False,
                    default="",
                ),
                "irreversible": ToolParameter(
                    name="irreversible",
                    type_name="boolean",
                    description="Set true when click may submit external transaction or irreversible state change.",
                    required=False,
                    default=False,
                ),
            },
        )
        output_schema = ToolSchema(
            name="browser.click.output",
            description="Structured click execution output",
            parameters={
                "target": ToolParameter(name="target", type_name="string", description="Clicked element reference", required=True),
                "action": ToolParameter(name="action", type_name="string", description="Operation executed", required=True),
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation ID", required=False),
                "document_id": ToolParameter(name="document_id", type_name="string", description="Bound document ID", required=False),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Bound tab ID", required=False),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound browser session ID", required=False),
            },
        )
        super().__init__(
            name="browser.click",
            description="Click an element on the active browser page.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        """
        Escalate clicks that explicitly declare irreversible effects or target
        submission/payment/deletion/account-mutating controls to CONFIRMATION_REQUIRED.
        """
        if bool((params or {}).get("irreversible")):
            return PermissionLevel.CONFIRMATION_REQUIRED
        target_text = " ".join(
            str((params or {}).get(k) or "")
            for k in ("target", "element_label", "action_intent", "expected_effect")
        ).lower()
        role = str((params or {}).get("role") or "").lower()
        if role in ("submit", "payment") or any(term in target_text for term in _IRREVERSIBLE_CLICK_TERMS):
            return PermissionLevel.CONFIRMATION_REQUIRED
        if str((params or {}).get("risk_unknown") or "").lower() in ("1", "true", "yes"):
            return PermissionLevel.CONFIRMATION_REQUIRED
        return PermissionLevel.SAFE_WRITE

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

        active_obs = _resolve_active_browser_observation(self._engine)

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

        if target.startswith("visual:"):
            try:
                vx, vy = (int(v) for v in target.split(":", 1)[1].split(",")[:2])
            except Exception as exc:
                return ActionResult.execution_failure(action=self.name, error=f"Invalid visual target '{target}': {exc}", error_type="InvalidArgumentsError")
            try:
                if self._engine is None:
                    from capabilities.browser.generic_engine import get_generic_browser_engine
                    self._engine = get_generic_browser_engine()
                res = self._engine.click_coordinates(vx, vy)
                if res.success:
                    return ActionResult.execution_success(
                        action=self.name,
                        message=res.message or f"Visual click ({vx},{vy})",
                        data={
                            "target": target,
                            "action": "click",
                            "observation_id": getattr(active_obs, "observation_id", ""),
                            "document_id": getattr(active_obs, "document_id", ""),
                            "tab_id": getattr(active_obs, "tab_id", ""),
                            "browser_session_id": getattr(active_obs, "browser_session_id", ""),
                        },
                        verified=res.verified,
                        verification_status=VerificationStatus.VERIFIED.value if res.verified else VerificationStatus.UNAVAILABLE.value,
                    )
                return ActionResult.execution_failure(action=self.name, error=res.error or "Visual click failed", error_type="BrowserClickError")
            except Exception as exc:
                return ActionResult.execution_failure(action=self.name, error=f"Visual click exception: {exc}", error_type=type(exc).__name__)

        ok_bound, target, err_msg, err_type = _validate_bound_browser_state(
            self.name,
            params,
            active_obs,
            require_editable=False,
            expected_role=str(params.get("role") or "button"),
            engine=self._engine,
        )
        if not ok_bound:
            logger.warning(f"[BROWSER_ROUTER] BOUND_CHECK_FAILED {self.name}: {err_msg}")
            return ActionResult.execution_failure(
                action=self.name,
                error=err_msg or f"Element '{target}' validation failed.",
                error_type=err_type or "ELEMENT_NOT_FOUND",
            )

        try:
            if self._engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                self._engine = get_generic_browser_engine()

            dom_arg = getattr(active_obs, "semantic_dom", None)
            try:
                res = self._engine.click(target=target, dom=dom_arg)
            except TypeError:
                res = self._engine.click(target=target)
            if res.success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=res.message or f"Clicked '{target}'",
                    data={
                        "target": target,
                        "action": "click",
                        "observation_id": getattr(active_obs, "observation_id", ""),
                        "document_id": getattr(active_obs, "document_id", ""),
                        "tab_id": getattr(active_obs, "tab_id", ""),
                        "browser_session_id": getattr(active_obs, "browser_session_id", ""),
                    },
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
                retryable=not _is_internal_programming_error(exc),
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
                "key": ToolParameter(
                    name="key",
                    type_name="string",
                    description="Optional keyboard key to press (e.g. 'Enter', 'Escape', 'Tab').",
                    required=False,
                    default="",
                ),
                "irreversible": ToolParameter(name="irreversible", type_name="boolean", description="True if typing/pressing Enter submits an irreversible mutation.", required=False, default=False),
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation_id.", required=False, default=""),
                "document_id": ToolParameter(name="document_id", type_name="string", description="Bound document_id.", required=False, default=""),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Bound tab_id.", required=False, default=""),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound browser_session_id.", required=False, default=""),
            },
        )
        output_schema = ToolSchema(
            name="browser.type.output",
            description="Structured fill/type execution output",
            parameters={
                "target": ToolParameter(name="target", type_name="string", description="Target element reference", required=True),
                "text": ToolParameter(name="text", type_name="string", description="Entered value", required=False),
                "action": ToolParameter(name="action", type_name="string", description="Operation executed", required=True),
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation ID", required=False),
                "document_id": ToolParameter(name="document_id", type_name="string", description="Bound document ID", required=False),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Bound tab ID", required=False),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound session ID", required=False),
            },
        )
        super().__init__(
            name="browser.type",
            description="Type text into a field on the active browser page.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        p = params or {}
        if bool(p.get("irreversible")) or str(p.get("risk_unknown") or "").lower() in ("1", "true", "yes"):
            return PermissionLevel.CONFIRMATION_REQUIRED
        target_low = " ".join(str(p.get(k) or "") for k in ("target", "field", "element_id")).lower()
        key_val = str(p.get("key") or "").strip().lower()
        if any(term in target_low for term in ("password", "cvv", "card", "pin", "otp", "wire", "transfer")):
            return PermissionLevel.CONFIRMATION_REQUIRED
        if key_val == "enter" and any(term in target_low for term in _IRREVERSIBLE_CLICK_TERMS):
            return PermissionLevel.CONFIRMATION_REQUIRED
        return PermissionLevel.SAFE_WRITE

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        text_val = str(params.get("text") or params.get("value") or "").strip()
        key_val = str(params.get("key") or "").strip()
        target = str(params.get("target") or params.get("field") or params.get("element_id") or "").strip()
        button_target = str(params.get("button_target") or "").strip()

        if not target and button_target:
            target = button_target
            button_target = ""

        if not target and not key_val:
            target = "textbox"

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Input cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        active_obs = _resolve_active_browser_observation(self._engine)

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

        if key_val and not text_val and target and target == str(getattr(active_obs, "observation_id", "") or "").strip():
            target = ""

        if key_val and not target:
            req_sess = str(params.get("browser_session_id") or "").strip()
            active_sess = str(getattr(active_obs, "browser_session_id", "") or "").strip()
            if req_sess and active_sess and req_sess != active_sess:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Browser session mismatch: expected '{req_sess}', active is '{active_sess}'.",
                    error_type="SESSION_MISMATCH",
                )
            ok_bound, err_msg, err_type = True, None, None
        else:
            ok_bound, target, err_msg, err_type = _validate_bound_browser_state(
                self.name,
                params,
                active_obs,
                require_editable=not bool(key_val),
                expected_role="textbox" if not key_val else "",
                engine=self._engine,
            )
        if not ok_bound:
            logger.warning(f"[BROWSER_ROUTER] BOUND_CHECK_FAILED {self.name}: {err_msg}")
            return ActionResult.execution_failure(
                action=self.name,
                error=err_msg or f"Element '{target}' validation failed.",
                error_type=err_type or "ELEMENT_NOT_FOUND",
            )

        try:
            if self._engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                self._engine = get_generic_browser_engine()

            dom_arg = getattr(active_obs, "semantic_dom", None)
            if button_target:
                try:
                    self._engine.click(target=button_target, dom=dom_arg)
                except TypeError:
                    self._engine.click(target=button_target)

            if key_val and not text_val:
                res = self._engine.press_key(key=key_val, target=target or None, dom=dom_arg)
                return_action = "press_key"
            else:
                try:
                    res = self._engine.type(target=target, value=text_val, dom=dom_arg)
                except TypeError:
                    res = self._engine.type(target=target, value=text_val)
                if res.success and key_val and hasattr(self._engine, "press_key"):
                    self._engine.press_key(key=key_val, target=target, dom=dom_arg)
                return_action = "type"
            if res.success:
                safe_text = "[REDACTED]" if any(m in target.lower() for m in ("password", "pass", "cvv", "pin", "otp")) else text_val
                return ActionResult.execution_success(
                    action=self.name,
                    message=res.message or (f"Pressed key '{key_val}'" if return_action == "press_key" else f"Entered text into '{target}'"),
                    data={
                        "target": target or "page",
                        "text": safe_text,
                        "key": key_val,
                        "action": return_action,
                        "observation_id": getattr(active_obs, "observation_id", ""),
                        "document_id": getattr(active_obs, "document_id", ""),
                        "tab_id": getattr(active_obs, "tab_id", ""),
                        "browser_session_id": getattr(active_obs, "browser_session_id", ""),
                    },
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
                retryable=not _is_internal_programming_error(exc),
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
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation_id.", required=False, default=""),
                "document_id": ToolParameter(name="document_id", type_name="string", description="Bound document_id.", required=False, default=""),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Bound tab_id.", required=False, default=""),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound browser_session_id.", required=False, default=""),
            },
        )
        output_schema = ToolSchema(
            name="browser.select.output",
            description="Structured select execution output",
            parameters={
                "target": ToolParameter(name="target", type_name="string", description="Target element reference", required=True),
                "value": ToolParameter(name="value", type_name="string", description="Selected value", required=True),
                "action": ToolParameter(name="action", type_name="string", description="Operation executed", required=True),
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation ID", required=False),
                "document_id": ToolParameter(name="document_id", type_name="string", description="Bound document ID", required=False),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Bound tab ID", required=False),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound session ID", required=False),
            },
        )
        super().__init__(
            name="browser.select",
            description="Select an option or date in the active browser page.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        p = params or {}
        if bool(p.get("irreversible")) or str(p.get("risk_unknown") or "").lower() in ("1", "true", "yes"):
            return PermissionLevel.CONFIRMATION_REQUIRED
        val_low = f"{p.get('target', '')} {p.get('value', '')}".lower()
        if any(term in val_low for term in ("payment method", "plan upgrade", "delete account", "authorize")):
            return PermissionLevel.CONFIRMATION_REQUIRED
        return PermissionLevel.SAFE_WRITE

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

        active_obs = _resolve_active_browser_observation(self._engine)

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

        ok_bound, target, err_msg, err_type = _validate_bound_browser_state(
            self.name,
            params,
            active_obs,
            require_editable=False,
            expected_role="combobox",
            engine=self._engine,
        )
        if not ok_bound:
            logger.warning(f"[BROWSER_ROUTER] BOUND_CHECK_FAILED {self.name}: {err_msg}")
            return ActionResult.execution_failure(
                action=self.name,
                error=err_msg or f"Element '{target}' validation failed.",
                error_type=err_type or "ELEMENT_NOT_FOUND",
            )

        try:
            if self._engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                self._engine = get_generic_browser_engine()

            dom_arg = getattr(active_obs, "semantic_dom", None)
            resolved_el = active_obs.get_element_by_id(target) if active_obs is not None and hasattr(active_obs, "get_element_by_id") else None
            wkind = (getattr(resolved_el, "widget_kind", "") or "").lower()
            if wkind == "typeahead_combobox" and not getattr(resolved_el, "options", None):
                return ActionResult.execution_failure(
                    action=self.name,
                    error=(
                        f"Element '{target}' is an editable typeahead combobox; cannot call browser.select directly. "
                        "Use browser.type to enter filter text, re-observe, and click the rendered option."
                    ),
                    error_type="SEMANTIC_ROLE_MISMATCH",
                )
            try:
                res = self._engine.select(target=target, value=val, dom=dom_arg)
            except TypeError:
                res = self._engine.select(target=target, value=val)

            if res.success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=res.message or f"Selected '{val}' in '{target}'",
                    data={
                        "target": target,
                        "value": val,
                        "action": "select",
                        "observation_id": getattr(active_obs, "observation_id", ""),
                        "document_id": getattr(active_obs, "document_id", ""),
                        "tab_id": getattr(active_obs, "tab_id", ""),
                        "browser_session_id": getattr(active_obs, "browser_session_id", ""),
                    },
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
                retryable=not _is_internal_programming_error(exc),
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


class BrowserInspectSessionTool(BaseTool):
    """
    Read-only inspection of available browser instances, SAM-managed profiles,
    active CDP connectivity, and open tabs.
    """

    def __init__(self, lifecycle_manager: Optional[Any] = None) -> None:
        self._lifecycle_manager = lifecycle_manager
        schema = ToolSchema(
            name="browser.inspect_session",
            description="Inspect managed browser sessions, Chrome CDP readiness, profiles, and open tabs.",
            parameters={
                "browser_session_id": ToolParameter(
                    name="browser_session_id",
                    type_name="string",
                    description="Optional specific browser session ID to inspect.",
                    required=False,
                    default="",
                ),
            },
        )
        output_schema = ToolSchema(
            name="browser.inspect_session.output",
            description="Browser session environment inspection payload",
            parameters={
                "connected": ToolParameter(name="connected", type_name="boolean", description="Whether controller has live CDP page", required=True),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Active browser session ID", required=False),
                "profiles": ToolParameter(name="profiles", type_name="array", description="Available SAM browser profiles", required=True),
                "tabs": ToolParameter(name="tabs", type_name="array", description="Open browser tabs", required=False),
            },
        )
        super().__init__(
            name="browser.inspect_session",
            description="Inspect active browser session, Chrome CDP readiness, and available profiles.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=[],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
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
        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Inspection cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )
        try:
            from capabilities.browser.drivers.browser_lifecycle import BrowserLifecycleManager
            from capabilities.browser.drivers.controller import BrowserController
            from capabilities.browser.generic_engine import get_generic_browser_engine

            mgr = self._lifecycle_manager or BrowserLifecycleManager.get_instance()
            env_report = mgr.inspect_environment()
            ctrl = BrowserController.get()
            connected = ctrl.is_connected()
            tabs = []
            try:
                tabs = get_generic_browser_engine().list_tabs() if connected else []
            except Exception:
                tabs = []
            profiles = [p.to_dict() for p in mgr.profile_store.list_profiles()]
            preferred = mgr.profile_store.get_preferred_profile_id()
            sess_id = getattr(ctrl, "_active_session_id", "") or ""
            requested_sess = str(params.get("browser_session_id") or "").strip()
            if requested_sess and sess_id and requested_sess != sess_id:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Browser session '{requested_sess}' is not active (active='{sess_id}').",
                    error_type="SESSION_MISMATCH",
                )
            return ActionResult.execution_success(
                action=self.name,
                message="Inspected browser environment and managed sessions.",
                data={
                    "connected": connected,
                    "browser_session_id": sess_id,
                    "chrome_version": env_report.chrome_version,
                    "user_chrome_running": env_report.user_chrome_running,
                    "chrome_136_default_profile_blocked": env_report.chrome_136_default_profile_blocked,
                    "preferred_profile_id": preferred,
                    "profiles": profiles,
                    "managed_instances": [inst.to_dict() for inst in env_report.managed_instances],
                    "cdp_probes": [pr.to_dict() for pr in env_report.cdp_probes],
                    "tabs": tabs,
                },
                verified=True,
                verification_status=VerificationStatus.VERIFIED.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Session inspection failed: {exc}",
                error_type=type(exc).__name__,
                retryable=not _is_internal_programming_error(exc),
            )

    def verify(self, params: Dict[str, Any], result: ActionResult, context: Optional[Any] = None) -> ActionResult:
        if result.success and isinstance(result.data, dict) and "profiles" in result.data:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class BrowserObserveTool(BaseTool):
    """
    Bounded read-only DOM/accessibility/frame/shadow-DOM observation tool with optional screenshot capture.
    """

    def __init__(self, engine: Optional[Any] = None) -> None:
        self._engine = engine
        schema = ToolSchema(
            name="browser.observe",
            description="Observe bounded interactive DOM elements, accessibility roles, URL/title, forms, dialogs, shadow DOM, and frames.",
            parameters={
                "max_elements": ToolParameter(name="max_elements", type_name="integer", description="Max interactive elements to return.", required=False, default=80),
                "max_text_chars": ToolParameter(name="max_text_chars", type_name="integer", description="Max visible text characters to return.", required=False, default=1500),
                "include_screenshot": ToolParameter(name="include_screenshot", type_name="boolean", description="Also capture screenshot bytes/path.", required=False, default=False),
                "screenshot_path": ToolParameter(name="screenshot_path", type_name="string", description="Optional file path to save screenshot.", required=False, default=""),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Optional expected browser session ID.", required=False, default=""),
            },
        )
        output_schema = ToolSchema(
            name="browser.observe.output",
            description="Structured bounded DOM observation",
            parameters={
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Observation ID", required=True),
                "document_id": ToolParameter(name="document_id", type_name="string", description="Document identity ID", required=True),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Active tab ID", required=False),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Browser session ID", required=False),
                "url": ToolParameter(name="url", type_name="string", description="Current page URL", required=True),
                "title": ToolParameter(name="title", type_name="string", description="Current page title", required=True),
                "elements_count": ToolParameter(name="elements_count", type_name="integer", description="Count of discovered elements", required=True),
            },
        )
        super().__init__(
            name="browser.observe",
            description="Capture a bounded DOM & accessibility observation of the active browser page.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.READ_ONLY,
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
        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Observation cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )
        try:
            from capabilities.browser.generic_engine import get_generic_browser_engine
            from capabilities.browser.task_manager import BrowserTaskManager
            from capabilities.browser.context_builder import (
                assess_browser_privacy,
                redact_browser_text,
                redact_url_secrets,
            )

            engine = self._engine or get_generic_browser_engine()
            max_elements = int(params.get("max_elements") or 80)
            max_text_chars = int(params.get("max_text_chars") or 1500)
            obs = engine.observe_rich(max_elements=max_elements, max_text_chars=max_text_chars)

            btm = BrowserTaskManager.get_instance()
            req_sess = str(params.get("browser_session_id") or "").strip()
            active_ctx = btm.get_active_context()
            known_sess = str(getattr(obs, "browser_session_id", "") or (getattr(active_ctx, "browser_session_id", "") if active_ctx else "") or "").strip()
            if req_sess and known_sess and req_sess != known_sess:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Session mismatch: expected '{req_sess}', active '{known_sess}'.",
                    error_type="SESSION_MISMATCH",
                )

            is_priv, priv_reason = assess_browser_privacy(
                url=obs.url,
                title=obs.title,
                visible_text=obs.visible_text_summary,
                elements=obs.interactive_elements,
            )
            screenshot_info: Dict[str, Any] = {}
            if bool(params.get("include_screenshot")):
                # P1-D0 §7: check privacy BEFORE acquiring screenshot (prevent disk/external bypass on sensitive pages)
                if is_priv and (params.get("screenshot_path") or priv_reason == "restricted_scheme_or_path"):
                    screenshot_info = {"blocked": True, "reason": f"PRIVACY_BLOCKED:{priv_reason}"}
                else:
                    shot_res = engine.screenshot(path=(None if is_priv else (str(params.get("screenshot_path") or "").strip() or None)))
                    if shot_res.success:
                        raw_sd = dict(shot_res.extracted_data or {})
                        screenshot_info = {k: v for k, v in raw_sd.items() if k not in ("bytes_b64", "png_bytes")}

            if active_ctx is not None:
                btm.set_active_observation(obs, context=active_ctx)

            payload = obs.to_prompt_context()
            payload["url"] = redact_url_secrets(str(payload.get("url") or obs.url))
            payload["title"] = redact_browser_text(str(payload.get("title") or obs.title))
            payload["visible_text_summary"] = redact_browser_text(str(payload.get("visible_text_summary") or ""))
            payload["privacy_sensitive"] = is_priv
            if priv_reason:
                payload["privacy_reason"] = priv_reason
            payload["elements_count"] = len(obs.interactive_elements)
            payload["shadow_dom_elements_count"] = obs.shadow_dom_elements_count
            payload["frames_count"] = len(obs.frames)
            if screenshot_info:
                payload["screenshot"] = {k: v for k, v in screenshot_info.items() if k != "bytes_b64"}
                if "size_bytes" in screenshot_info:
                    payload["screenshot_size_bytes"] = screenshot_info["size_bytes"]

            return ActionResult.execution_success(
                action=self.name,
                message=f"Observed '{redact_browser_text(obs.title) or payload['url']}' ({len(obs.interactive_elements)} elements).",
                data=payload,
                verified=True,
                verification_status=VerificationStatus.VERIFIED.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser observe failed: {exc}",
                error_type=type(exc).__name__,
                retryable=not _is_internal_programming_error(exc),
            )

    def verify(self, params: Dict[str, Any], result: ActionResult, context: Optional[Any] = None) -> ActionResult:
        if result.success and isinstance(result.data, dict) and result.data.get("observation_id"):
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class BrowserTabTool(BaseTool):
    """
    Trusted browser tab management tool: list, create, switch, or close tabs
    within an authorized SAM-managed browser context.
    """

    def __init__(self, engine: Optional[Any] = None) -> None:
        self._engine = engine
        schema = ToolSchema(
            name="browser.tab",
            description="List, create, switch, or close browser tabs inside the authorized session.",
            parameters={
                "operation": ToolParameter(
                    name="operation",
                    type_name="string",
                    description="Tab operation: 'list', 'create', 'switch', or 'close'.",
                    required=True,
                    enum_values=["list", "create", "switch", "close"],
                ),
                "tab_id": ToolParameter(name="tab_id", type_name="string", description="Target tab ID for switch/close.", required=False, default=""),
                "index": ToolParameter(name="index", type_name="integer", description="Target tab index (0-based) for switch/close.", required=False),
                "url": ToolParameter(name="url", type_name="string", description="Optional URL for create.", required=False, default=""),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound browser session ID.", required=False, default=""),
            },
        )
        output_schema = ToolSchema(
            name="browser.tab.output",
            description="Browser tab operation result",
            parameters={
                "operation": ToolParameter(name="operation", type_name="string", description="Executed operation", required=True),
                "active_tab_id": ToolParameter(name="active_tab_id", type_name="string", description="Active tab ID", required=False),
                "tabs": ToolParameter(name="tabs", type_name="array", description="Current tabs list", required=False),
            },
        )
        super().__init__(
            name="browser.tab",
            description="List, create, switch, or close tabs in the managed browser session.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        p = params or {}
        if bool(p.get("irreversible")) or str(p.get("risk_unknown") or "").lower() in ("1", "true", "yes"):
            return PermissionLevel.CONFIRMATION_REQUIRED
        op = str(p.get("operation") or "").strip().lower()
        if op == "list":
            return PermissionLevel.READ_ONLY
        if op == "close" and bool(p.get("confirm_close")):
            return PermissionLevel.CONFIRMATION_REQUIRED
        return PermissionLevel.SAFE_WRITE

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Tab operation cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )
        op = str(params.get("operation") or "").strip().lower()
        if op not in ("list", "create", "switch", "close"):
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Unsupported browser.tab operation '{op}'.",
                error_type="InvalidArgumentsError",
            )
        try:
            from capabilities.browser.generic_engine import get_generic_browser_engine
            engine = self._engine or get_generic_browser_engine()
            if op == "list":
                tabs = engine.list_tabs()
                active = next((t.get("tab_id", "") for t in tabs if t.get("active")), "")
                return ActionResult.execution_success(
                    action=self.name,
                    message=f"Listed {len(tabs)} browser tabs.",
                    data={"operation": "list", "tabs": tabs, "active_tab_id": active},
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            if op == "create":
                url = str(params.get("url") or "").strip() or "about:blank"
                res = engine.create_tab(url=url)
                if isinstance(res, dict):
                    ok = bool(res.get("success", bool(res.get("tab_id"))))
                    err = str(res.get("error") or "Tab create failed")
                    extra_data = dict(res)
                    msg = f"Created tab {res.get('tab_id', '')}".strip()
                    ver = ok
                else:
                    ok = bool(getattr(res, "success", res))
                    err = str(getattr(res, "error", None) or "Tab create failed")
                    extra_data = dict(getattr(res, "data", None) or {})
                    msg = str(getattr(res, "message", None) or "Created tab")
                    ver = bool(getattr(res, "verified", ok))
                if not ok:
                    return ActionResult.execution_failure(action=self.name, error=err, error_type="BrowserTabError")
                try:
                    from capabilities.browser.task_manager import BrowserTaskManager
                    BrowserTaskManager.get_instance().invalidate_observation(reason="tab_create")
                except Exception:
                    pass
                tabs = engine.list_tabs()
                return ActionResult.execution_success(
                    action=self.name,
                    message=msg,
                    data={"operation": "create", **extra_data, "tabs": tabs},
                    verified=ver,
                    verification_status=VerificationStatus.VERIFIED.value if ver else VerificationStatus.UNAVAILABLE.value,
                )
            tab_ref = str(params.get("tab_id") or "").strip() or params.get("index")
            if tab_ref is None or tab_ref == "":
                return ActionResult.execution_failure(action=self.name, error=f"'tab_id' or 'index' is required for '{op}'.", error_type="InvalidArgumentsError")
            res = engine.switch_to_tab(tab_ref) if op == "switch" else engine.close_tab(tab_ref)
            if isinstance(res, dict):
                ok = bool(res.get("success", False))
                err = str(res.get("error") or f"Tab {op} failed")
                extra_data = dict(res)
                msg = f"Tab {op} succeeded"
                ver = ok
            elif isinstance(res, bool):
                ok = res
                err = f"Tab {op} failed"
                extra_data = {"tab_id": str(tab_ref)}
                msg = f"Tab {op} succeeded"
                ver = ok
            else:
                ok = bool(getattr(res, "success", False))
                err = str(getattr(res, "error", None) or f"Tab {op} failed")
                extra_data = dict(getattr(res, "data", None) or {})
                msg = str(getattr(res, "message", None) or f"Tab {op} succeeded")
                ver = bool(getattr(res, "verified", ok))
            if not ok:
                return ActionResult.execution_failure(action=self.name, error=err, error_type="BrowserTabError")
            try:
                from capabilities.browser.task_manager import BrowserTaskManager
                BrowserTaskManager.get_instance().invalidate_observation(reason=f"tab_{op}")
            except Exception:
                pass
            tabs = engine.list_tabs()
            return ActionResult.execution_success(
                action=self.name,
                message=msg,
                data={"operation": op, **extra_data, "tabs": tabs},
                verified=ver,
                verification_status=VerificationStatus.VERIFIED.value if ver else VerificationStatus.UNAVAILABLE.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser tab exception: {exc}",
                error_type=type(exc).__name__,
                retryable=not _is_internal_programming_error(exc),
            )

    def verify(self, params: Dict[str, Any], result: ActionResult, context: Optional[Any] = None) -> ActionResult:
        if result.success:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class BrowserScrollTool(BaseTool):
    """
    Bounded browser scrolling primitive with session/observation validation.
    """

    def __init__(self, engine: Optional[Any] = None) -> None:
        self._engine = engine
        schema = ToolSchema(
            name="browser.scroll",
            description="Scroll the active browser page down, up, to bottom, or to top.",
            parameters={
                "direction": ToolParameter(
                    name="direction",
                    type_name="string",
                    description="Scroll direction: 'down', 'up', 'bottom', or 'top'.",
                    required=False,
                    default="down",
                    enum_values=["down", "up", "bottom", "top"],
                ),
                "amount": ToolParameter(name="amount", type_name="integer", description="Pixel distance for up/down scroll.", required=False, default=600),
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation_id.", required=False, default=""),
                "browser_session_id": ToolParameter(name="browser_session_id", type_name="string", description="Bound browser_session_id.", required=False, default=""),
            },
        )
        output_schema = ToolSchema(
            name="browser.scroll.output",
            description="Structured scroll output",
            parameters={
                "direction": ToolParameter(name="direction", type_name="string", description="Scroll direction", required=True),
                "amount": ToolParameter(name="amount", type_name="integer", description="Pixels scrolled", required=True),
                "observation_id": ToolParameter(name="observation_id", type_name="string", description="Bound observation ID", required=False),
            },
        )
        super().__init__(
            name="browser.scroll",
            description="Scroll the active browser page.",
            input_schema=schema,
            output_schema=output_schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["BROWSER"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        p = params or {}
        if bool(p.get("irreversible")) or str(p.get("risk_unknown") or "").lower() in ("1", "true", "yes"):
            return PermissionLevel.CONFIRMATION_REQUIRED
        return PermissionLevel.SAFE_WRITE

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(action=self.name, error=f"Scroll cancelled: {cancellation_token.cancellation_reason}", error_type="CancelledError")
        direction = str(params.get("direction") or "down").strip().lower()
        amount = int(params.get("amount") or 600)
        if direction not in ("down", "up", "bottom", "top"):
            return ActionResult.execution_failure(action=self.name, error=f"Invalid scroll direction '{direction}'.", error_type="InvalidArgumentsError")
        try:
            from capabilities.browser.generic_engine import get_generic_browser_engine
            from capabilities.browser.task_manager import BrowserTaskManager

            btm = BrowserTaskManager.get_instance()
            active_obs = btm.get_active_observation()
            obs_id = str(params.get("observation_id") or "").strip()
            if obs_id and active_obs is not None and active_obs.observation_id and obs_id != active_obs.observation_id:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Stale observation_id '{obs_id}'; active is '{active_obs.observation_id}'.",
                    error_type="STALE_OBSERVATION",
                )

            engine = self._engine or get_generic_browser_engine()
            target_arg = direction if direction in ("bottom", "top") else ""
            res = engine.scroll(target=target_arg, amount=amount if direction != "up" else -abs(amount))
            if res.success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=res.message or f"Scrolled {direction}",
                    data={
                        "direction": direction,
                        "amount": amount,
                        "observation_id": getattr(active_obs, "observation_id", "") if active_obs else "",
                    },
                    verified=res.verified,
                    verification_status=VerificationStatus.VERIFIED.value if res.verified else VerificationStatus.UNAVAILABLE.value,
                )
            return ActionResult.execution_failure(action=self.name, error=res.error or "Scroll failed", error_type="BrowserScrollError")
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Browser scroll exception: {exc}",
                error_type=type(exc).__name__,
                retryable=not _is_internal_programming_error(exc),
            )

    def verify(self, params: Dict[str, Any], result: ActionResult, context: Optional[Any] = None) -> ActionResult:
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
    "BrowserInspectSessionTool",
    "BrowserObserveTool",
    "BrowserTabTool",
    "BrowserScrollTool",
    "normalize_browser_url",
]
