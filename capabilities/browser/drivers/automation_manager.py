"""
Browser Automation Manager for sam Phase 2.
Central coordinator implementing the full Browser Automation Subsystem:
  BrowserAutomationManager
  ├── BrowserSessionManager (chrome_session_manager.py)
  ├── ChromeProfileManager (chrome_profile_manager.py)
  ├── BrowserNavigationManager (browser_navigation_manager.py)
  ├── BrowserInteractionManager (browser_interaction_manager.py)
  ├── WebsiteAdapterRegistry (website_adapters/registry.py)
  ├── BrowserVerificationManager (browser_verification_manager.py)
  ├── BrowserResultExtractor (browser_result_extractor.py)
  ├── BrowserTaskPlanner (browser_task_planner.py)
  └── BrowserCapability (browser_capability.py)
"""

from __future__ import annotations

import time
from typing import Optional, Dict, Any, List, Tuple
from logs.logger import logger
from contracts.action_result import ActionResult
from capabilities.browser.state import (
    BrowserState,
    BrowserTask,
    BrowserTaskType,
    BrowserTaskLifecycleState,
    BrowserVerificationStatus,
)
from capabilities.browser.drivers.chrome_session import ChromeSessionManager
from capabilities.browser.drivers.chrome_profile import ChromeProfileManager
from capabilities.browser.drivers.navigation_manager import BrowserNavigationManager
from capabilities.browser.drivers.interaction_manager import BrowserInteractionManager
from capabilities.browser.adapters.registry import WebsiteAdapterRegistry
from capabilities.browser.verification_manager import BrowserVerificationManager
from capabilities.browser.drivers.result_extractor import BrowserResultExtractor
from capabilities.browser.task_planner import BrowserTaskPlanner
from capabilities.browser.base import BrowserCapability


class BrowserAutomationManager:
    """Master controller for all browser automation in sam."""

    _instance: Optional["BrowserAutomationManager"] = None

    def __init__(self) -> None:
        self.session_manager = ChromeSessionManager.get()
        self.profile_manager = ChromeProfileManager.get()
        self.navigation_manager = BrowserNavigationManager.get()
        self.interaction_manager = BrowserInteractionManager.get()
        self.adapter_registry = WebsiteAdapterRegistry()
        self.verification_manager = BrowserVerificationManager.get()
        self.result_extractor = BrowserResultExtractor.get()
        self.task_planner = BrowserTaskPlanner()
        self.capability = BrowserCapability()

        self.state = BrowserState()
        self.last_task: Optional[BrowserTask] = None
        self.last_action_result: Optional[ActionResult] = None

    @classmethod
    def get(cls) -> "BrowserAutomationManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def execute_task(self, task: BrowserTask) -> ActionResult:
        """
        Executes a structured BrowserTask through the strict lifecycle state machine:
          RECEIVED -> CLASSIFIED -> RESOLVE_WEBSITE -> ENSURE_BROWSER ->
          RESOLVE_PROFILE -> FOCUS_BROWSER -> NAVIGATE -> VERIFY_PAGE ->
          INTERACT -> WAIT_FOR_STATE -> VERIFY_RESULT -> COMPLETED
        """
        self.last_task = task
        start_time = time.time()
        logger.info(f"[BROWSER][SESSION] Starting task: type={task.task_type.value} target='{task.target_site}'")

        # Step 1: RESOLVE_WEBSITE
        task.state = BrowserTaskLifecycleState.RESOLVE_WEBSITE
        site_id, conf = self.adapter_registry.resolve_website(task.target_site)
        adapter = self.adapter_registry.get_adapter(site_id or task.target_site)

        # Step 2: ENSURE_BROWSER & RESOLVE_PROFILE
        task.state = BrowserTaskLifecycleState.ENSURE_BROWSER
        req_profile = task.parameters.get("profile")
        is_ready, b_state, msg = self.session_manager.ensure_chrome_session(
            target_url=task.url,
            requested_profile=req_profile
        )
        if not is_ready:
            task.state = BrowserTaskLifecycleState.NAVIGATION_FAILED
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=False,
                action=task.task_type.value.lower(),
                message=f"Browser session could not be established ({msg}).",
                duration_ms=duration_ms,
                verified=False,
                verification_status=BrowserVerificationStatus.ACTION_FAILED.value,
                error_type=msg
            )

        self.state = b_state

        # Check for profile chooser screen
        if self.profile_manager.is_profile_chooser_visible(b_state.hwnd):
            task.state = BrowserTaskLifecycleState.PROFILE_AMBIGUOUS
            prof, is_ambig, prompt = self.profile_manager.resolve_profile_decision(
                requested_profile=req_profile,
                is_chooser_open=True
            )
            if is_ambig:
                duration_ms = (time.time() - start_time) * 1000
                return ActionResult(
                    success=True,
                    action="chrome_profile_chooser",
                    message=prompt,
                    data={"ambiguous": True, "prompt": prompt},
                    duration_ms=duration_ms,
                    verified=False,
                    verification_status=BrowserVerificationStatus.AMBIGUOUS_RESULT.value
                )

        # Step 3: FOCUS_BROWSER
        task.state = BrowserTaskLifecycleState.FOCUS_BROWSER
        self.session_manager.focus_browser(b_state.hwnd)

        # Step 4: Dispatch based on Task Type
        res: ActionResult

        if task.task_type == BrowserTaskType.OPEN_WEBSITE:
            task.state = BrowserTaskLifecycleState.NAVIGATE
            if adapter:
                res = adapter.open_site()
            else:
                site_def = self.adapter_registry.get_definition(task.target_site)
                target_url = site_def.default_url if site_def else f"https://www.{task.target_site}.com"
                res = self.navigation_manager.navigate(target_url)

        elif task.task_type == BrowserTaskType.NAVIGATE_URL:
            task.state = BrowserTaskLifecycleState.NAVIGATE
            url = task.url or task.parameters.get("url", "")
            res = self.navigation_manager.navigate(url)

        elif task.task_type == BrowserTaskType.SEARCH_SITE:
            task.state = BrowserTaskLifecycleState.INTERACT
            workflow = task.parameters.get("workflow")
            if workflow == "bus_search" and adapter:
                # AbhiBus / bus search workflow
                res = adapter.search(
                    query=task.query or "",
                    origin=task.parameters.get("origin", ""),
                    destination=task.parameters.get("destination", ""),
                    travel_date=task.parameters.get("travel_date", "today")
                )
            elif workflow == "repository_search" and adapter and hasattr(adapter, "search_repository"):
                # GitHub repository search
                res = adapter.search_repository(task.parameters.get("repository") or task.query or "")
            elif adapter:
                res = adapter.search(task.query or "")
            else:
                # Fallback to general address-bar search for that site
                query_enc = task.query or ""
                res = self.navigation_manager.navigate(f"https://www.google.com/search?q=site:{task.target_site}+{query_enc}")

        elif task.task_type == BrowserTaskType.SEARCH_WEB:
            task.state = BrowserTaskLifecycleState.INTERACT
            query = task.query or task.parameters.get("query", "")
            res = self.navigation_manager.navigate(f"https://www.google.com/search?q={query}")

        elif task.task_type == BrowserTaskType.NAVIGATE_SECTION:
            task.state = BrowserTaskLifecycleState.NAVIGATE
            section = task.destination_section or task.parameters.get("section", "")
            if adapter:
                res = adapter.navigate_section(section)
            else:
                res = self.navigation_manager.navigate(f"https://www.{task.target_site}.com/{section}")

        else:
            res = ActionResult(
                success=False,
                action=task.task_type.value.lower(),
                message=f"Browser task type '{task.task_type.value}' is not implemented.",
                verified=False,
                verification_status=BrowserVerificationStatus.ACTION_FAILED.value
            )

        # Step 5: VERIFY_RESULT & STATE UPDATE
        task.state = BrowserTaskLifecycleState.COMPLETED if res.success else BrowserTaskLifecycleState.INTERACTION_FAILED
        self.state.last_action = task.task_type.value
        self.state.last_action_success = res.success
        self.state.verification_status = res.verification_status
        self.last_action_result = res

        logger.info(
            f"[BROWSER][RESULT] Finished task: success={res.success} verified={res.verified} "
            f"status={res.verification_status} message='{res.message}'"
        )
        return res

    def open_url(self, url: str, requested_profile: Optional[str] = None) -> ActionResult:
        """Standard browser_open endpoint."""
        logger.info(f"[BROWSER][NAVIGATION] open_url requested: '{url}' (profile={requested_profile})")
        task = BrowserTask(
            task_type=BrowserTaskType.NAVIGATE_URL,
            url=url,
            parameters={"url": url, "profile": requested_profile}
        )
        return self.execute_task(task)

    def search(self, query: str, site: Optional[str] = None, **kwargs) -> ActionResult:
        """Website or web search endpoint."""
        if site and site.lower() != "google":
            task = BrowserTask(
                task_type=BrowserTaskType.SEARCH_SITE,
                target_site=site,
                query=query,
                parameters={"query": query, "site": site, **kwargs}
            )
        else:
            task = BrowserTask(
                task_type=BrowserTaskType.SEARCH_WEB,
                target_site="google",
                query=query,
                parameters={"query": query, "engine": "google", **kwargs}
            )
        return self.execute_task(task)

    def retry_last_task(self) -> Tuple[bool, str, Optional[ActionResult]]:
        """
        Intelligent 'try again' handling:
        1. If the previous task actually SUCCEEDED (e.g. YouTube open), do NOT repeat it blindly.
           Return (False, 'Previous action already succeeded.', None).
        2. If the previous task FAILED or was unfinished, retry that specific task.
        """
        if not self.last_task:
            return False, "No previous browser task to retry.", None

        if self.last_action_result and self.last_action_result.success:
            logger.info("[BROWSER][SESSION] 'try again' requested, but previous browser action succeeded. Acknowledging completion.")
            msg = f"The previous action ('{self.last_action_result.message}') already completed successfully."
            return True, msg, self.last_action_result

        logger.info(f"[BROWSER][SESSION] Retrying last failed browser task: {self.last_task.task_type.value}")
        self.last_task.retry_count += 1
        res = self.execute_task(self.last_task)
        return True, f"Retried {self.last_task.task_type.value}: {res.message}", res

    def get_state(self) -> BrowserState:
        """Returns the structured real-time browser state."""
        return self.state

    def focus_browser(self) -> bool:
        """Brings the active browser window to the foreground."""
        return self.session_manager.focus_browser(self.state.hwnd)
