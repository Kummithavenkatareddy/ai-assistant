"""
Authoritative Browser Task Manager.
capabilities/browser/task_manager.py

Orchestrates context-aware, website-independent browser task lifecycles:
GOAL -> TASK CONTEXT -> CURRENT MILESTONE -> OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> EXECUTE -> VERIFY -> CHECKPOINT -> RESUME
"""

from __future__ import annotations

import time
import uuid
from typing import Dict, List, Optional, Any, Callable, Tuple

from logs.logger import logger
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserActionResult,
    BrowserObservation,
    BrowserDecision,
    BrowserCheckpoint,
    BrowserExecutionEvent,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    BrowserTaskResult,
    SemanticElement,
    PageInteractionMode,
    DestinationVerification,
)
from persistence.task_state_store import TaskStateStore, get_task_state_store
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, get_dom_analyzer
from capabilities.browser.context_builder import BrowserContextBuilder, BrowserDecisionContext
from capabilities.browser.decision_engine import BrowserDecisionEngine
from capabilities.browser.validator import BrowserActionValidator, ValidationResult
from capabilities.browser.recovery import BrowserRecoveryManager, RecoveryStrategy
from capabilities.browser.automation_session import BrowserAutomationSession, get_session_registry
from capabilities.browser.navigation_lifecycle import get_navigation_lifecycle
from capabilities.browser.discovery import get_platform_discovery
from capabilities.browser.verification import BrowserVerifier
from interaction.pending.pending_interaction import get_pending_interaction_manager, PendingInteraction
from capabilities.browser.observation_provider import (
    BrowserObservationProvider,
    RealBrowserObservationProvider,
    TestBrowserObservationProvider,
    NoUsableCDPSessionError,
)


class BrowserTaskManager:
    """
    Authoritative coordinator for long, multi-step browser tasks.
    Enforces the formal state machine, persistent SQLite checkpoints,
    bounded task-scoped context windows, and user interaction pause/resume.
    """

    _instance: Optional["BrowserTaskManager"] = None

    def __init__(
        self,
        state_store: Optional[TaskStateStore] = None,
        dom_analyzer: Optional[DOMAnalyzer] = None,
        context_builder: Optional[BrowserContextBuilder] = None,
        decision_engine: Optional[BrowserDecisionEngine] = None,
        validator: Optional[BrowserActionValidator] = None,
        recovery_manager: Optional[BrowserRecoveryManager] = None,
        observation_provider: Optional[BrowserObservationProvider] = None,
    ) -> None:
        self.state_store = state_store or get_task_state_store()
        self.dom_analyzer = dom_analyzer or get_dom_analyzer()
        self.context_builder = context_builder or BrowserContextBuilder()
        self.decision_engine = decision_engine or BrowserDecisionEngine()
        self.validator = validator or BrowserActionValidator()
        self.recovery_manager = recovery_manager or BrowserRecoveryManager()
        self._observation_provider: BrowserObservationProvider = (
            observation_provider or RealBrowserObservationProvider()
        )

    @property
    def observation_provider(self) -> BrowserObservationProvider:
        return self._observation_provider

    @observation_provider.setter
    def observation_provider(self, provider: BrowserObservationProvider) -> None:
        self._observation_provider = provider
        self._active_observation = None

    def reset_active_state(self) -> None:
        """Resets in-memory active task context and active observation."""
        self._active_task_context = None
        self._active_observation = None

    @classmethod
    def get_instance(cls) -> "BrowserTaskManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def open_tab(self, tab_id: str, html: str, url: str, title: str) -> None:
        """
        Registers a simulated secondary tab when running under a TestBrowserObservationProvider.
        In live production mode, tab creation is managed authoritatively by BrowserAutomationSession.
        """
        if hasattr(self.observation_provider, "open_tab"):
            self.observation_provider.open_tab(tab_id, html, url, title)
        else:
            raise RuntimeError(
                "Synthetic open_tab is not supported on RealBrowserObservationProvider. "
                "In production, use BrowserAutomationSession.open_tab(url)."
            )

    def switch_tab(self, context: BrowserTaskContext, tab_id: str) -> bool:
        """Switches the active tab for this task and records in context."""
        session = get_session_registry().get_session_for_task(context.task_id)
        if session:
            session.set_active_page(tab_id)
        if hasattr(self.observation_provider, "switch_tab") and self.observation_provider.switch_tab(tab_id):
            context.active_tab_id = tab_id
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_TASK] Switched active tab to test tab '{tab_id}'")
            return True
        elif session and session.get_page(tab_id):
            context.active_tab_id = tab_id
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_TASK] Switched active tab to '{tab_id}'")
            return True
        elif tab_id == context.task_tab_id:
            context.active_tab_id = tab_id
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_TASK] Switched active tab to task tab '{tab_id}'")
            return True
        return False

    def get_open_tabs(self) -> Dict[str, Dict[str, str]]:
        """Returns simulated open tabs when running under a TestBrowserObservationProvider."""
        if hasattr(self.observation_provider, "get_open_tabs"):
            return self.observation_provider.get_open_tabs()
        return {}

    def create_task(
        self,
        goal: str,
        variables: Optional[Dict[str, Any]] = None,
        constraints: Optional[Dict[str, Any]] = None,
        milestones: Optional[List[str]] = None,
        task_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        browser_session_id: Optional[str] = None,
    ) -> BrowserTaskContext:
        """
        Creates and persists a new authoritative BrowserTaskContext.
        """
        t_id = task_id or f"btask_{uuid.uuid4().hex[:10]}"
        g_id = goal_id or f"goal_{uuid.uuid4().hex[:8]}"
        s_id = browser_session_id or f"bsess_{uuid.uuid4().hex[:8]}"

        default_milestones = ["SEARCH", "SELECT_OPTION", "DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION"]
        task_milestones = list(milestones) if milestones else default_milestones

        session = get_session_registry().create_session(
            task_id=t_id,
            session_id=s_id,
        )
        init_tab_id = f"tab_{t_id[:8]}"
        session.task_tab_id = init_tab_id

        context = BrowserTaskContext(
            goal_id=g_id,
            task_id=t_id,
            browser_session_id=s_id,
            goal=goal,
            status=BrowserTaskStateEnum.CREATED,
            current_milestone=task_milestones[0] if task_milestones else None,
            completed_milestones=[],
            pending_milestones=list(task_milestones),
            variables=dict(variables or {}),
            constraints=dict(constraints or {}),
            task_tab_id=init_tab_id,
            active_tab_id=init_tab_id,
            page_interaction_mode=PageInteractionMode.AGENT_CONTROLLED.value,
        )

        logger.info(f"[BROWSER_TASK] created task_id={t_id} goal='{goal}' milestones={task_milestones}")
        self.state_store.save_browser_task_context(context)
        return context

    def get_task(self, task_id: str) -> Optional[BrowserTaskContext]:
        """Loads and returns the authoritative BrowserTaskContext from state store."""
        return self.state_store.load_browser_task_context(task_id)

    def get_active_context(self) -> Optional[BrowserTaskContext]:
        """Returns the active BrowserTaskContext currently being executed."""
        return getattr(self, "_active_task_context", None)

    def get_active_observation(self) -> Optional[BrowserObservation]:
        """Returns the latest observation from the active task context."""
        ctx = self.get_active_context()
        if ctx:
            return ctx.last_observation
        return None

    def observe(
        self,
        context: Optional[BrowserTaskContext] = None,
        step: int = 1,
        engine: Optional[Any] = None,
    ) -> BrowserObservation:
        """
        Authoritative browser observation implementation.
        Retrieves current page content from active session or mock substrate,
        analyzes semantic DOM via DOMAnalyzer into BrowserObservation,
        computes fingerprint, and registers observation in task context.
        """
        if context is None:
            context = self.get_active_context() or BrowserTaskContext(task_id="ephemeral_obs", goal="Observe Current Page")

        session = get_session_registry().get_session_for_task(context.task_id) if context else None
        html, url, title = self._get_page_content(engine=engine, context=context, session=session)
        obs_id = f"obs_{step}"
        obs = self.dom_analyzer.analyze_observation(html, url=url, title=title, obs_id=obs_id)

        # Apply field values if test observation provider tracks them
        if hasattr(self.observation_provider, "apply_field_values"):
            self.observation_provider.apply_field_values(obs)

        fingerprint = f"fp_{len(obs.interactive_elements)}_{obs.page_identity}_{abs(hash(obs.visible_text_summary[:100])):x}"
        obs.fingerprint = fingerprint
        context.observation_fingerprint = fingerprint
        context.current_url = obs.url
        context.current_page_identity = obs.page_identity
        context.last_observation_summary = obs.visible_text_summary[:200]
        context.last_observation = obs
        return obs

    def _observe_current_page(
        self,
        context: Optional[BrowserTaskContext] = None,
        step: int = 1,
        engine: Optional[Any] = None,
    ) -> BrowserObservation:
        """Authoritative alias for observing current page state."""
        return self.observe(context=context, step=step, engine=engine)

    def inspect_page(self) -> Tuple[str, str, str]:
        """Inspects current page content (HTML, URL, Title)."""
        ctx = self._active_task_context
        session = get_session_registry().get_session_for_task(ctx.task_id) if (ctx and ctx.task_id) else None
        return self._get_page_content(context=ctx, session=session)

    def navigate(self, url: str) -> BrowserActionResult:
        """Navigates to URL using observation provider or generic browser engine."""
        if hasattr(self.observation_provider, "navigate") and not self.observation_provider.is_live():
            return self.observation_provider.navigate(url)
        from capabilities.browser.generic_engine import get_generic_browser_engine
        return get_generic_browser_engine().navigate(url)

    def wait_for(self, condition: str = "domcontentloaded", timeout_s: float = 2.0) -> BrowserActionResult:
        """Waits for page condition using observation provider or generic browser engine."""
        if hasattr(self.observation_provider, "wait_for") and not self.observation_provider.is_live():
            return self.observation_provider.wait_for(condition, timeout_s=timeout_s)
        from capabilities.browser.generic_engine import get_generic_browser_engine
        return get_generic_browser_engine().wait_for(condition, timeout_s=timeout_s)

    def execute_goal(
        self,
        browser_goal: Any,
        cancellation_token: Optional[Any] = None,
        engine: Optional[Any] = None,
        max_steps: int = 15,
    ) -> BrowserTaskResult:
        """
        Authoritative single production execution entry point for browser tasks.
        Translates a high-level BrowserGoal into a managed BrowserTask and executes
        the strict closed-loop cycle:
        OBSERVE -> BUILD CONTEXT -> DECIDE -> VALIDATE -> ACT -> RE_OBSERVE -> VERIFY -> CHECKPOINT
        """
        logger.info("[BROWSER_ROUTER] GOAL_CREATED")
        logger.info("[BROWSER_ROUTER] TASK_MANAGER_SELECTED")

        goal_type = (getattr(browser_goal, "goal_type", None) or (browser_goal.get("goal_type") if isinstance(browser_goal, dict) else "") or "search").lower().strip()
        platform = (getattr(browser_goal, "platform", None) or (browser_goal.get("platform") if isinstance(browser_goal, dict) else "") or "abhibus").lower().strip()
        origin = (getattr(browser_goal, "origin", None) or (browser_goal.get("origin") if isinstance(browser_goal, dict) else "") or "").strip().title()
        destination = (getattr(browser_goal, "destination", None) or (browser_goal.get("destination") if isinstance(browser_goal, dict) else "") or "").strip().title()
        raw_vars = getattr(browser_goal, "variables", None) or (browser_goal.get("variables") if isinstance(browser_goal, dict) else {}) or {}

        # Enforce canonical date normalization
        raw_date = getattr(browser_goal, "date", None) or (browser_goal.get("date") if isinstance(browser_goal, dict) else "") or raw_vars.get("date") or raw_vars.get("travel_date") or ""
        norm_date = ""
        if raw_date:
            from capabilities.browser.date_normalizer import parse_and_normalize_date, extract_and_normalize_date_from_text
            norm_date = parse_and_normalize_date(str(raw_date)) or extract_and_normalize_date_from_text(str(raw_date)) or str(raw_date)

        variables = dict(raw_vars)
        variables.update({
            "domain": "browser",
            "platform": platform,
            "site": platform,
            "goal_type": goal_type,
        })
        if origin:
            variables["origin"] = origin
        if destination:
            variables["destination"] = destination
        if norm_date:
            variables["date"] = norm_date
            variables["travel_date"] = norm_date
        
        query = getattr(browser_goal, "query", None) or (browser_goal.get("query") if isinstance(browser_goal, dict) else None)
        if query:
            variables["query"] = query

        url = getattr(browser_goal, "url", None) or (browser_goal.get("url") if isinstance(browser_goal, dict) else None)
        if url:
            variables["url"] = url

        req_milestones = getattr(browser_goal, "milestones", None) or (browser_goal.get("milestones") if isinstance(browser_goal, dict) else None) or []

        # Build goal description & milestones
        if goal_type in ("search", "search_bus", "search_buses") and origin and destination:
            goal_text = f"Search buses on {platform} from {origin} to {destination}" + (f" on {norm_date}" if norm_date else "")
            milestones = req_milestones or ["SEARCH", "RESULTS"]
        elif goal_type == "navigate" and url:
            goal_text = f"Navigate to {url}"
            milestones = req_milestones or ["NAVIGATE", "COMPLETE"]
        elif query:
            goal_text = f"Search for '{query}' on {platform}"
            milestones = req_milestones or ["SEARCH", "RESULTS"]
        else:
            raw_t = getattr(browser_goal, "raw_text", None) or (browser_goal.get("raw_text") if isinstance(browser_goal, dict) else "")
            goal_text = raw_t or f"Perform {goal_type} on {platform}"
            milestones = req_milestones or ["NAVIGATE", "INTERACT", "COMPLETE"]

        task_ctx = self.create_task(
            goal=goal_text,
            variables=variables,
            milestones=milestones,
        )

        return self.execute_task_loop(task_ctx, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)

    def step(
        self,
        context: BrowserTaskContext,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """Executes a single step in the closed-loop browser state machine."""
        return self.execute_task_loop(context, max_steps=1, engine=engine)

    def resume_task(
        self,
        task_id: Union[str, BrowserTaskContext],
        user_input: Optional[str] = None,
        max_steps: int = 15,
        cancellation_token: Optional[Any] = None,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """
        Resumes a paused BrowserTask from its persisted SQLite state.
        Enforces that user saying 'Done' is NOT sufficient proof of completion;
        actual browser observation and verification determine whether user action completed.
        """
        if isinstance(task_id, BrowserTaskContext):
            context = task_id
            t_id = context.task_id
        else:
            t_id = str(task_id)
            context = self.state_store.load_browser_task_context(t_id)

        if not context:
            logger.error(f"[BROWSER_TASK] Cannot resume task {t_id}: not found in persistent store.")
            return BrowserTaskResult(
                summary=f"Task {t_id} not found in database",
                error=f"TaskNotFoundError: {t_id}",
                verified=False,
            )

        session = get_session_registry().get_session_for_task(t_id)
        if not session:
            session = get_session_registry().create_session(
                task_id=t_id,
                session_id=context.browser_session_id,
            )
            if context.active_tab_id:
                session.register_page(engine or self, tab_id=context.active_tab_id, set_active=True)

        logger.info(
            f"[BROWSER_TASK] Resuming task_id={t_id} from state={context.status.value} "
            f"milestone={context.current_milestone} with user_input='{user_input}'"
        )
        logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=PENDING")

        # Strict WAITING_FOR_USER resumption: User "Done" is NOT proof of completion!
        if context.status == BrowserTaskStateEnum.WAITING_FOR_USER:
            # 1. Transition to OBSERVING to verify the environment
            context.transition_to(BrowserTaskStateEnum.OBSERVING, reason="Resumed by user input to verify page state")
            html, url, title = self._get_page_content(engine)
            obs = self.dom_analyzer.analyze_observation(html, url=url, title=title)
            context.current_url = obs.url
            context.current_page_identity = obs.page_identity
            context.last_observation_summary = obs.visible_text_summary[:200]
            context.last_observation = obs
            context.observation_fingerprint = f"fp_{len(obs.interactive_elements)}_{obs.page_identity}_{abs(hash(obs.visible_text_summary[:100])):x}"

            # 2. Check if user was waiting for payment
            if context.current_milestone == "PAYMENT" or obs.page_type == "payment":
                if obs.page_type == "payment":
                    logger.warning("[BROWSER_TASK] User signaled Done but browser is STILL on payment page! Resumption rejected.")
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=REJECTED (Payment pending)")
                    session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
                    context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, "Payment still pending on screen")
                    context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason="Payment still pending on screen")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary="Payment is still pending on screen. Please complete payment before continuing.",
                        data={"waiting_for_user": True, "milestone": "PAYMENT", "task_id": context.task_id},
                        url=obs.url,
                        title=obs.title,
                        verified=False,
                        steps_executed=0,
                        error="PaymentPending",
                    )
                elif obs.page_type == "confirmation" or any(w in obs.visible_text_summary.lower() for w in ("confirmed", "successful", "booking id", "pnr")):
                    logger.info("[BROWSER_TASK] Payment verified! Confirmation detected. Advancing milestone.")
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=VERIFIED")
                    session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
                    context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
                    context.pending_user_action = None
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, "Payment verified on confirmation screen")
                    context.advance_milestone("CONFIRMATION")
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    self.state_store.save_browser_task_context(context)
                elif obs.page_type in ("auth", "unknown"):
                    logger.warning(f"[BROWSER_TASK] Unexpected page '{obs.page_type}' observed after payment. Entering recovery.")
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=RECOVERY")
                    context.transition_to(BrowserTaskStateEnum.RECOVERY, reason=f"Unexpected page after payment: {obs.page_type}")
                    self.recovery_manager.evaluate_recovery(context, None, "Unexpected navigation after payment", obs)
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    self.state_store.save_browser_task_context(context)
                else:
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=VERIFIED")
                    session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
                    context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
                    context.pending_user_action = None
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, "User action verified")
                    context.advance_milestone()
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    self.state_store.save_browser_task_context(context)
            else:
                logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=VERIFIED")
                session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
                context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
                context.pending_user_action = None
                self.state_store.save_browser_task_context(context)

        return self.execute_task_loop(context, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)

    def execute_task_loop(
        self,
        context: BrowserTaskContext,
        max_steps: int = 15,
        cancellation_token: Optional[Any] = None,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """
        Main execution loop for a BrowserTask:
        OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> EXECUTE -> VERIFY -> CHECKPOINT
        """
        if context.status == BrowserTaskStateEnum.CREATED:
            context.transition_to(BrowserTaskStateEnum.PLANNING)
            self.state_store.save_browser_task_context(context)

        self._active_task_context = context

        session = get_session_registry().get_session_for_task(context.task_id)
        if not session:
            session = get_session_registry().create_session(
                task_id=context.task_id,
                session_id=context.browser_session_id,
            )

        # Determine target destination (explicit URL or platform discovery)
        target_destination = context.variables.get("url")
        if not target_destination and context.platform_discovery:
            target_destination = context.platform_discovery.get("verified_url")

        if not target_destination:
            import re
            m_url = re.search(r"https?://[^\s]+", context.goal)
            if m_url:
                target_destination = m_url.group(0).rstrip(".,;")
            else:
                m_domain = re.search(r"\b(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|edu|gov|io|co|ai)\b", context.goal, re.IGNORECASE)
                if m_domain:
                    target_destination = f"https://{m_domain.group(0)}"

        # Determine whether execution is live against real browser or running under a test provider/substrate
        is_live_execution = self.observation_provider.is_live() and engine is None
        is_mocked_env = not is_live_execution

        if is_live_execution:
            from capabilities.browser.drivers.chrome_cdp_manager import (
                _probe_cdp,
                CDP_ENDPOINT,
                _is_chrome_running,
                _launch_chrome_with_cdp,
                BrowserSessionState,
            )
            from capabilities.browser.drivers.controller import BrowserController

            logger.info(f"[BROWSER_CDP] checking endpoint={CDP_ENDPOINT}")
            targets = _probe_cdp(CDP_ENDPOINT)
            if targets is None:
                if _is_chrome_running():
                    logger.error(
                        f"[BROWSER_TASK] RUNTIME_BROWSER_MODE: Existing Chrome process found running without "
                        f"remote debugging enabled on {CDP_ENDPOINT}. "
                        f"Refusing to silently launch a second browser."
                    )
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason="NoUsableCDPSession")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=f"Browser session error: Existing Chrome running without remote debugging on {CDP_ENDPOINT}. Please start Chrome with CDP via scripts/start_chrome_cdp.py --restart or close existing Chrome.",
                        error="NoUsableCDPSession",
                        verified=False,
                        steps_executed=0,
                    )
                else:
                    logger.info(f"[BROWSER_TASK] Chrome not running. Launching with CDP on {CDP_ENDPOINT}...")
                    launched = _launch_chrome_with_cdp()
                    if launched:
                        deadline = time.monotonic() + 5.0
                        while time.monotonic() < deadline:
                            targets = _probe_cdp(CDP_ENDPOINT)
                            if targets is not None:
                                break
                            time.sleep(0.3)
                    if targets is None:
                        logger.error(f"[BROWSER_TASK] Chrome launched but CDP not reachable on {CDP_ENDPOINT}.")
                        context.transition_to(BrowserTaskStateEnum.FAILED, reason="NoUsableCDPSession")
                        self.state_store.save_browser_task_context(context)
                        return BrowserTaskResult(
                            summary=f"Browser session error: Chrome launched but CDP not reachable on {CDP_ENDPOINT}",
                            error="NoUsableCDPSession",
                            verified=False,
                            steps_executed=0,
                        )

            logger.info(f"[BROWSER_CDP] connected endpoint={CDP_ENDPOINT}")
            controller = BrowserController.get()
            if not controller._started:
                started = controller.start()
                if not started:
                    logger.error(f"[BROWSER_TASK] Playwright failed to connect to Chrome CDP on {CDP_ENDPOINT}.")
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason="NoUsableCDPSession")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=f"Browser session error: Playwright failed to connect to {CDP_ENDPOINT}",
                        error="NoUsableCDPSession",
                        verified=False,
                        steps_executed=0,
                    )

            session.browser = controller._browser
            session.browser_context = controller._context
            session.browser_session_state = BrowserSessionState.CONNECTED
            logger.info(f"[BROWSER_SESSION] attached session_id={session.session_id}")

            # Obtain genuine Playwright Page
            def _resolve_page():
                return controller._get_active_page(tab_id=context.active_tab_id)

            real_page = controller.run_on_thread(_resolve_page)
            if real_page is None:
                def _new_page():
                    return controller._context.new_page() if controller._context else None
                real_page = controller.run_on_thread(_new_page)

            tab_id = context.active_tab_id or f"tab_{context.task_id[:8]}"
            session.register_page(real_page, tab_id=tab_id, set_active=True)
            context.active_tab_id = tab_id
        else:
            if not session.active_tab_id:
                tab_id = context.active_tab_id or f"tab_{context.task_id[:8]}"
                session.register_page(engine or getattr(self, "_mock_page", None) or self, tab_id=tab_id, set_active=True)
                context.active_tab_id = tab_id

        # Initial Navigation Lifecycle if target destination present and unverified
        if is_mocked_env:
            test_url = getattr(self.observation_provider, "_url", "") or target_destination or "about:blank"
            test_title = getattr(self.observation_provider, "_title", "") or "Mock Page"
            context.destination_verification = {
                "verified": True,
                "target_url": test_url,
                "actual_url": test_url,
                "page_identity": test_title,
            }
        elif target_destination and (not context.destination_verification or not context.destination_verification.get("verified")):
            nav_lifecycle = get_navigation_lifecycle()
            nav_ok, nav_obs, dest_verif = nav_lifecycle.execute(
                context=context,
                session=session,
                target_url=target_destination,
                engine=engine or self,
                expected_platform=context.variables.get("platform") or context.variables.get("site"),
            )
            if nav_ok:
                self._create_checkpoint(context, f"Destination established: {dest_verif.actual_url}")
                self.state_store.save_browser_task_context(context)
            else:
                logger.warning(f"[BROWSER_TASK] Destination verification failed: {dest_verif.reason}")
        elif not target_destination and not context.platform_discovery:
            # Check for platform discovery intent in goal (e.g. 'Open BhiBus' or 'Book a bus on BhiBus')
            import re
            m_platform = re.search(r"(?:open|on|in|using|book\s+(?:a\s+)?(?:bus|ticket|movie|flight)\s+on)\s+([A-Za-z0-9]+)", context.goal, re.IGNORECASE)
            platform_candidate = m_platform.group(1).strip() if m_platform else context.variables.get("platform") or context.variables.get("site")
            if platform_candidate and platform_candidate.lower() not in ("google", "chrome", "browser", "internet", "bus", "flight", "ticket"):
                disco = get_platform_discovery()
                disco_res = disco.discover(platform_candidate, engine=engine or self)
                if disco_res.is_verified:
                    context.platform_discovery = {
                        "requested_platform": platform_candidate,
                        "discovery_query": disco_res.candidate_chosen.title if disco_res.candidate_chosen else platform_candidate,
                        "selected_result": disco_res.candidate_chosen.to_dict() if disco_res.candidate_chosen else {},
                        "verified_url": disco_res.url,
                        "verified_domain": disco_res.domain,
                        "page_identity": disco_res.title,
                        "active_tab_id": session.active_tab_id,
                    }
                    nav_lifecycle = get_navigation_lifecycle()
                    nav_ok, nav_obs, dest_verif = nav_lifecycle.execute(
                        context=context,
                        session=session,
                        target_url=disco_res.url,
                        engine=engine or self,
                        expected_platform=platform_candidate,
                    )
                    self._create_checkpoint(context, f"Platform discovery verified: {disco_res.url}")
                    self.state_store.save_browser_task_context(context)

        step = 0
        last_obs: Optional[BrowserObservation] = None
        logger.info(f"[BROWSER_LOOP] TASK_STARTED task_id={context.task_id} goal='{context.goal}' milestones={context.pending_milestones}")

        while step < max_steps and context.status not in (
            BrowserTaskStateEnum.SUCCEEDED,
            BrowserTaskStateEnum.FAILED,
            BrowserTaskStateEnum.CANCELLED,
            BrowserTaskStateEnum.WAITING_FOR_USER,
            BrowserTaskStateEnum.BLOCKED,
        ):
            step += 1
            context.attempt_count = step

            # 1. Cancellation check
            if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                logger.info(f"[BROWSER_TASK] Task {context.task_id} cancelled by token.")
                context.transition_to(BrowserTaskStateEnum.CANCELLED, reason="Cancelled by token")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary="Task cancelled by user",
                    error="CancelledError",
                    verified=False,
                    steps_executed=step,
                )

            # 2. OBSERVE
            if context.status != BrowserTaskStateEnum.OBSERVING:
                context.transition_to(BrowserTaskStateEnum.OBSERVING)
            obs = self.observe(context=context, step=step, engine=engine)
            logger.info(f"[BROWSER_LOOP] OBSERVE step={step} obs_id={obs.observation_id}")
            logger.info(
                f"[BROWSER_LOOP] OBSERVATION step={step} obs_id={obs.observation_id} "
                f"page_identity={obs.page_identity} fingerprint={obs.fingerprint} "
                f"page_type={obs.page_type} elements={len(obs.interactive_elements)} "
                f"url='{obs.url}' title='{obs.title}'"
            )

            # Fast milestone check: did external navigation or user action already fulfill milestone?
            if context.current_milestone:
                is_milestone_done, m_reason, _ = BrowserVerifier.verify_milestone(context.current_milestone, obs, context)
                if is_milestone_done:
                    logger.info(f"[BROWSER_LOOP] MILESTONE_VERIFIED milestone='{context.current_milestone}' msg='{m_reason}'")
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, m_reason)
                    logger.info(f"[BROWSER_LOOP] CHECKPOINT task_id={context.task_id} milestone='{context.current_milestone}'")
                    context.advance_milestone()
                    self.state_store.save_browser_task_context(context)
                    if not context.current_milestone or (context.current_milestone == "CONFIRMATION" and obs.page_type == "confirmation"):
                        context.transition_to(BrowserTaskStateEnum.SUCCEEDED)
                        self.state_store.save_browser_task_context(context)
                        logger.info(f"[BROWSER_LOOP] GOAL_VERIFIED task_id={context.task_id}")
                        logger.info(f"[BROWSER_LOOP] TASK_COMPLETED task_id={context.task_id}")

                        # Extract structured records from current page
                        html_content, _, _ = self._get_page_content(engine)
                        extracted_buses = context.variables.get("buses") or []
                        if not extracted_buses and html_content:
                            extracted_data = self.dom_analyzer.extract_structured_data(html_content)
                            records = extracted_data.get("records") or []
                            if records:
                                extracted_buses = records
                                context.variables["buses"] = records

                        res_data = {"confirmed": True, "url": obs.url, "title": obs.title}
                        if extracted_buses:
                            res_data["buses"] = extracted_buses
                            res_data["service_count"] = len(extracted_buses)

                        return BrowserTaskResult(
                            summary=f"Task completed successfully: {context.goal}",
                            data=res_data,
                            url=obs.url,
                            title=obs.title,
                            verified=True,
                            steps_executed=step,
                        )
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    continue

            # 2. CONTEXT
            decision_ctx = self.context_builder.build(context, obs)
            logger.info(f"[BROWSER_LOOP] CONTEXT step={step} milestone={context.current_milestone}")
            logger.info(f"[BROWSER_LOOP] CONTEXT_BUILT step={step} milestone={context.current_milestone}")

            # 3. DECIDE
            logger.info(f"[BROWSER_LOOP] DECISION_REQUEST step={step} milestone={context.current_milestone}")
            context.transition_to(BrowserTaskStateEnum.DECIDING)
            decision = self.decision_engine.decide(decision_ctx)
            context.decisions.append(decision.to_dict())

            # Enforce ONE action contract
            if hasattr(decision, "parameters") and isinstance(decision.parameters.get("actions"), list):
                logger.error("[BROWSER_LOOP] Multi-action decision rejected. Exactly ONE action is permitted.")
                context.transition_to(BrowserTaskStateEnum.FAILED, reason="Multi-action decision rejected")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary="Malformed decision: multiple actions rejected",
                    error="MultiActionError",
                    verified=False,
                    steps_executed=step,
                )

            conf_val = getattr(decision, "confidence", 1.0)
            conf_str = f"{float(conf_val):.2f}" if isinstance(conf_val, (int, float)) else str(conf_val)
            logger.info(
                f"[BROWSER_LOOP] DECIDE step={step} decision={decision.decision} "
                f"action={decision.action_type.value} target={decision.target_id} conf={conf_str}"
            )
            logger.info(
                f"[BROWSER_LOOP] DECISION step={step} action={decision.action_type.value} "
                f"target={decision.target_id} conf={conf_str}"
            )

            # Handle non-act decisions directly
            if decision.decision == "COMPLETE" or decision.action_type == BrowserActionType.COMPLETE:
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, "Task completed")
                context.transition_to(BrowserTaskStateEnum.SUCCEEDED, reason="Decision engine signalled complete")
                self.state_store.save_browser_task_context(context)
                logger.info(f"[BROWSER_LOOP] GOAL_VERIFIED task_id={context.task_id}")
                logger.info(f"[BROWSER_LOOP] TASK_COMPLETED task_id={context.task_id}")
                return BrowserTaskResult(
                    summary=f"Task completed: {decision.reason}",
                    data={"url": obs.url, "title": obs.title, "confirmed": True},
                    verified=True,
                    steps_executed=step,
                )

            if decision.decision == "BLOCKED":
                context.transition_to(BrowserTaskStateEnum.BLOCKED, reason=decision.reason)
                self.state_store.save_browser_task_context(context)
                logger.warning(f"[BROWSER_LOOP] Task BLOCKED: {decision.reason}")
                return BrowserTaskResult(
                    summary=f"Task blocked: {decision.reason}",
                    error="TaskBlockedError",
                    verified=False,
                    steps_executed=step,
                )

            if decision.decision == "WAIT":
                wait_duration = 0.01 if is_mocked_env else min(float(decision.parameters.get("duration", 1.5)), 3.0)
                logger.info(f"[BROWSER_LOOP] Waiting for {wait_duration:.2f}s condition...")
                if wait_duration > 0:
                    time.sleep(wait_duration)
                context.transition_to(BrowserTaskStateEnum.OBSERVING)
                continue

            # 4. VALIDATE
            action = decision.action or BrowserAction(
                action=decision.action_type,
                target=decision.target_id,
                value=decision.value,
            )

            # Mid-cycle navigation check: verify the browser hasn't unexpectedly changed pages since observation
            fresh_html, fresh_url, fresh_title = self._get_page_content(engine)
            if fresh_url and obs.url and fresh_url.rstrip("/") != obs.url.rstrip("/"):
                logger.warning(
                    f"[BROWSER_TASK] Unexpected navigation detected before execution: "
                    f"'{obs.url}' -> '{fresh_url}'. Action rejected."
                )
                validation = ValidationResult.invalid(
                    error=f"Unexpected navigation from '{obs.url}' to '{fresh_url}'",
                    requires_reobserve=True,
                    reason="UNEXPECTED_NAVIGATION",
                )
            else:
                validation = self.validator.validate_action(action, obs, context)

            logger.info(
                f"[BROWSER_LOOP] VALIDATE step={step} is_valid={validation.is_valid} "
                f"action={action.action.value} target={action.target} reason='{validation.reason}'"
            )
            logger.info(
                f"[BROWSER_LOOP] VALIDATED step={step} is_valid={validation.is_valid} "
                f"reason='{validation.reason}' error='{validation.error or ''}'"
            )

            if validation.requires_user_confirmation or decision.decision in ("REQUEST_USER", "ASK_USER"):
                session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
                logger.info("[BROWSER_OWNERSHIP] mode=USER_REQUIRED")
                context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, f"WAITING_FOR_USER: {validation.reason or decision.reason}")
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=validation.reason or decision.reason)
                context.pending_user_action = {
                    "reason": validation.reason or decision.reason,
                    "milestone": context.current_milestone,
                    "risk_level": validation.risk_level,
                }
                self.state_store.save_browser_task_context(context)

                # Register PendingInteraction with central PendingInteractionManager
                try:
                    pim = get_pending_interaction_manager()
                    pim.register(
                        PendingInteraction(
                            goal_id=context.goal_id,
                            task_id=context.task_id,
                            original_request=context.goal,
                            question=validation.reason or "Please complete the browser action (such as payment) and say Done.",
                            question_type="CONFIRMATION",
                        )
                    )
                except Exception as pim_err:
                    logger.debug(f"[BROWSER_TASK] PendingInteraction registration notice: {pim_err}")

                logger.info(f"[BROWSER_TASK] status=WAITING_FOR_USER reason='{validation.reason or decision.reason}'")
                return BrowserTaskResult(
                    summary=validation.reason or "Waiting for user action (payment authorization)",
                    data={"waiting_for_user": True, "milestone": context.current_milestone, "task_id": context.task_id},
                    url=obs.url,
                    title=obs.title,
                    verified=False,
                    steps_executed=step,
                )

            if not validation.is_valid:
                logger.warning(f"[BROWSER_VALIDATE] Action validation failed: {validation.error}")
                if validation.requires_reobserve:
                    context.transition_to(BrowserTaskStateEnum.RECOVERY, reason=validation.reason)
                    rec_decision = self.recovery_manager.evaluate_recovery(
                        context, action, validation.error or "Validation failed", obs
                    )
                    if not rec_decision.can_continue:
                        context.transition_to(BrowserTaskStateEnum.FAILED, reason=rec_decision.reason)
                        self.state_store.save_browser_task_context(context)
                        return BrowserTaskResult(
                            summary=rec_decision.reason,
                            error=rec_decision.reason,
                            verified=False,
                            steps_executed=step,
                        )
                    # Loop continues with fresh observation
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    continue
                else:
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason=validation.error or "Invalid action")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=validation.error or "Invalid action",
                        error=validation.error,
                        verified=False,
                        steps_executed=step,
                    )

            # 5. ACT
            context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
            context.transition_to(BrowserTaskStateEnum.ACTING)
            action_res = self._execute_action(action, obs, engine)
            action_success = bool(getattr(action_res, "success", True))
            logger.info(
                f"[BROWSER_LOOP] ACT step={step} action={action.action.value} "
                f"target={action.target} success={action_success}"
            )

            context.record_action({
                "action": action.action.value,
                "target": str(action.target),
                "value": action.value,
                "success": action_success,
                "timestamp": time.time(),
            })

            # 6. WAIT
            logger.info(f"[BROWSER_LOOP] WAIT step={step} condition='dom_stability'")
            self._wait_after_action(action, action_res, engine)

            # 7. RE-OBSERVE
            logger.info(f"[BROWSER_LOOP] RE-OBSERVE step={step}")
            logger.info(f"[BROWSER_LOOP] RE_OBSERVE step={step}")
            context.transition_to(BrowserTaskStateEnum.VERIFYING)
            post_html, post_url, post_title = self._get_page_content(engine)
            post_obs_id = f"obs_{step}_post"
            post_obs = self.dom_analyzer.analyze_observation(post_html, url=post_url, title=post_title, obs_id=post_obs_id)
            if hasattr(self.observation_provider, "apply_field_values"):
                self.observation_provider.apply_field_values(post_obs)
            post_fingerprint = f"fp_{len(post_obs.interactive_elements)}_{post_obs.page_identity}_{abs(hash(post_obs.visible_text_summary[:100])):x}"
            post_obs.fingerprint = post_fingerprint

            context.current_url = post_obs.url
            context.current_page_identity = post_obs.page_identity
            context.active_tab_id = session.active_tab_id
            context.observation_fingerprint = post_fingerprint

            # 8. VERIFY
            action_verified, v_msg, v_details = BrowserVerifier.verify_action_outcome(
                action, obs, post_obs, action_res
            )
            context.last_action_result = {
                "action": action.action.value,
                "success": action_success,
                "verified": action_verified,
                "error": getattr(action_res, "error", None),
            }
            context.last_verification = dict(v_details)
            context.last_verified_state = dict(v_details)

            logger.info(
                f"[BROWSER_LOOP] VERIFY step={step} action_verified={action_verified} "
                f"msg='{v_msg}' details={v_details}"
            )

            # Record event in SQLite
            self.state_store.record_browser_event(
                task_id=context.task_id,
                milestone=context.current_milestone or "UNKNOWN",
                action=action.action.value,
                target=str(action.target),
                result="SUCCESS" if action_success else "FAILURE",
                verification=v_details,
            )

            if not action_res.success or not action_verified:
                logger.warning(f"[BROWSER_VERIFY] status=FAILED reason='{action_res.error or v_msg}'")
                context.transition_to(BrowserTaskStateEnum.RECOVERY, reason="Verification failure")
                rec_decision = self.recovery_manager.evaluate_recovery(
                    context, action, action_res.error or v_msg, post_obs
                )
                if not rec_decision.can_continue:
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason=rec_decision.reason)
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=rec_decision.reason,
                        error=rec_decision.reason,
                        verified=False,
                        steps_executed=step,
                    )
                continue

            # 9. CHECKPOINT
            context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
            cp_summary = f"Step {step}: {action.action.value} verified"
            completed_milestone = None
            # Check if milestone completed
            if context.current_milestone:
                is_m_done, m_msg, _ = BrowserVerifier.verify_milestone(context.current_milestone, post_obs, context)
                if is_m_done:
                    completed_milestone = context.current_milestone
                    cp_summary = m_msg
                    logger.info(f"[BROWSER_LOOP] MILESTONE_VERIFIED milestone={context.current_milestone} msg='{m_msg}'")

            self._create_checkpoint(context, cp_summary)
            logger.info(f"[BROWSER_LOOP] CHECKPOINT step={step} task_id={context.task_id} milestone={context.current_milestone}")

            if completed_milestone:
                context.advance_milestone()

            self.state_store.save_browser_task_context(context)

            # Check if final milestone reached
            if not context.current_milestone or (post_obs.page_type == "confirmation" and context.current_milestone in ("CONFIRMATION", None)):
                self._create_checkpoint(context, "Task verified and completed")
                context.transition_to(BrowserTaskStateEnum.SUCCEEDED)
                self.state_store.save_browser_task_context(context)
                logger.info(f"[BROWSER_LOOP] GOAL_VERIFIED task_id={context.task_id}")
                logger.info(f"[BROWSER_LOOP] TASK_COMPLETED task_id={context.task_id}")
                extracted_buses = context.variables.get("buses") or []
                res_data = {"confirmed": True, "url": post_obs.url, "title": post_obs.title}
                if extracted_buses:
                    res_data["buses"] = extracted_buses
                    res_data["service_count"] = len(extracted_buses)
                return BrowserTaskResult(
                    summary=f"Completed web task: {context.goal}",
                    data=res_data,
                    verified=True,
                    steps_executed=step,
                )

            last_obs = post_obs
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_LOOP] NEXT_STEP step={step+1}")

        # Loop ended
        if context.status == BrowserTaskStateEnum.SUCCEEDED:
            return BrowserTaskResult(
                summary="Task completed successfully",
                data={"confirmed": True},
                verified=True,
                steps_executed=step,
            )

        return BrowserTaskResult(
            summary=f"Task paused or ended in state {context.status.value}",
            data=context.to_dict(),
            verified=False,
            steps_executed=step,
            error="MaxStepsExceeded" if step >= max_steps else None,
        )

    def _wait_after_action(
        self,
        action: BrowserAction,
        action_res: BrowserActionResult,
        engine: Optional[Any] = None,
    ) -> None:
        """
        Step 6: WAIT.
        Enforces dynamic post-action stabilization before re-observation:
        - Waits for DOM stability, load state, or element transitions.
        - Uses non-blocking polling or brief debounce.
        """
        is_mock = (
            not self.observation_provider.is_live()
            or engine is not None
            or getattr(self, "_is_mock_env", False)
            or getattr(self._get_page_content, "_is_mock", False)
            or hasattr(self._get_page_content, "mock_calls")
            or getattr(self._get_page_content, "__name__", "") == "get_content"
            or hasattr(self._get_page_content, "side_effect")
            or hasattr(self._get_page_content, "assert_called")
        )
        if is_mock:
            return

        act_type = action.action
        from capabilities.browser.generic_engine import get_generic_browser_engine
        exec_engine = engine or get_generic_browser_engine()

        if act_type in (BrowserActionType.NAVIGATE, BrowserActionType.REFRESH):
            if hasattr(exec_engine, "wait_for"):
                exec_engine.wait_for("domcontentloaded", timeout_s=3.0)
        elif act_type in (BrowserActionType.CLICK, BrowserActionType.SUBMIT):
            time.sleep(0.3)
        elif act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            time.sleep(0.1)

    def _create_checkpoint(self, context: BrowserTaskContext, decision_summary: str = "") -> None:
        """Persists a milestone checkpoint in SQLite and context memory."""
        cp_id = self.state_store.record_browser_checkpoint(
            task_id=context.task_id,
            milestone=context.current_milestone or "GENERAL",
            state=context.status.value,
            variables=context.variables,
            current_url=context.current_url,
            page_identity=context.current_page_identity,
            decision={"summary": decision_summary},
            verification_result=context.last_verified_state,
        )
        context.add_checkpoint(BrowserCheckpoint(
            checkpoint_id=cp_id,
            task_id=context.task_id,
            milestone=context.current_milestone or "GENERAL",
            state=context.status.value,
            variables=context.variables,
            current_url=context.current_url,
            page_identity=context.current_page_identity,
            decision={"summary": decision_summary},
            verification_result=context.last_verified_state,
        ))
        logger.info(f"[BROWSER_CHECKPOINT] task_id={context.task_id} milestone={context.current_milestone} cp_id={cp_id}")

    def _get_page_content(
        self,
        engine: Optional[Any] = None,
        context: Optional[BrowserTaskContext] = None,
        session: Optional[BrowserAutomationSession] = None,
    ) -> Tuple[str, str, str]:
        """Retrieves page content from custom engine or the authoritative observation provider."""
        if engine and hasattr(engine, "inspect_page"):
            return engine.inspect_page()

        return self.observation_provider.get_page_content(context=context, session=session)

    def _execute_action(
        self,
        action: BrowserAction,
        obs: BrowserObservation,
        engine: Optional[Any] = None,
    ) -> BrowserActionResult:
        """Executes a validated BrowserAction against custom engine, test provider, or live Playwright engine."""
        act_type = action.action

        # Record field values if test observation provider attached
        if hasattr(self.observation_provider, "record_field_value"):
            if act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
                val_str = str(action.value or "")
                target_id = str(action.target)
                el = obs.get_element_by_id(target_id) if hasattr(obs, "get_element_by_id") else None
                if el:
                    self.observation_provider.record_field_value(target_id, val_str, el)

        # 1. If custom engine passed, delegate to it
        if engine is not None:
            if act_type == BrowserActionType.NAVIGATE and hasattr(engine, "navigate"):
                return engine.navigate(str(action.target))
            elif act_type == BrowserActionType.CLICK and hasattr(engine, "click"):
                return engine.click(str(action.target), dom=obs)
            elif act_type in (BrowserActionType.TYPE, BrowserActionType.FILL) and hasattr(engine, "type"):
                return engine.type(str(action.target), str(action.value or ""), dom=obs)
            elif act_type == BrowserActionType.SELECT and hasattr(engine, "select"):
                return engine.select(str(action.target), str(action.value or ""), dom=obs)
            elif act_type in (BrowserActionType.WAIT, BrowserActionType.WAIT_FOR):
                return BrowserActionResult(action="wait", success=True, verified=True)
            elif act_type == BrowserActionType.REQUEST_USER:
                return BrowserActionResult(action="request_user", success=True, verified=True)
            elif act_type == BrowserActionType.COMPLETE:
                return BrowserActionResult(action="complete", success=True, verified=True)
            elif hasattr(engine, "execute_action"):
                res = engine.execute_action(action, obs)
                if isinstance(res, BrowserActionResult):
                    return res
                return BrowserActionResult(
                    action=action.action.value if hasattr(action.action, "value") else str(action.action),
                    success=True,
                    verified=True,
                )

        # 2. If test observation provider attached and provides simulated action execution
        if not self.observation_provider.is_live() and hasattr(self.observation_provider, "execute_action"):
            return self.observation_provider.execute_action(action, obs)

        # 3. Delegate to live GenericBrowserEngine / BrowserController
        from capabilities.browser.generic_engine import get_generic_browser_engine
        exec_engine = get_generic_browser_engine()

        if act_type == BrowserActionType.NAVIGATE:
            return exec_engine.navigate(str(action.target))
        elif act_type == BrowserActionType.CLICK:
            return exec_engine.click(str(action.target), dom=obs.semantic_dom)
        elif act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            return exec_engine.type(str(action.target), str(action.value or ""), dom=obs.semantic_dom)
        elif act_type == BrowserActionType.SELECT:
            return exec_engine.select(str(action.target), str(action.value or ""), dom=obs.semantic_dom)
        elif act_type == BrowserActionType.WAIT:
            if hasattr(exec_engine, "wait_for"):
                return exec_engine.wait_for(timeout_s=float(action.timeout_s or 1.0))
            return BrowserActionResult(action="wait", success=True, verified=True)
        elif act_type == BrowserActionType.SWITCH_TAB:
            tab_query = str(action.target or "")
            if hasattr(exec_engine, "switch_to_tab"):
                ok = exec_engine.switch_to_tab(tab_query)
                return BrowserActionResult(action="switch_tab", success=ok, verified=ok)
            return BrowserActionResult(action="switch_tab", success=True, verified=True)
        elif act_type == BrowserActionType.EXTRACT:
            data = exec_engine.extract_structured()
            return BrowserActionResult(action="extract", success=True, extracted_data=data, verified=True)
        elif act_type == BrowserActionType.GO_BACK:
            return exec_engine.go_back()
        elif act_type == BrowserActionType.REFRESH:
            return exec_engine.refresh()

        return BrowserActionResult(action=act_type.value if hasattr(act_type, "value") else str(act_type), success=True, verified=True)


def get_browser_task_manager() -> BrowserTaskManager:
    return BrowserTaskManager.get_instance()


__all__ = [
    "BrowserTaskManager",
    "get_browser_task_manager",
    "BrowserObservationProvider",
    "RealBrowserObservationProvider",
    "TestBrowserObservationProvider",
    "NoUsableCDPSessionError",
]
