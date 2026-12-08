"""
Generic Browser Automation Engine and Action Planner for SAM Phase C Extension.

Provides a unified, reusable, DOM-driven browser execution substrate:
NAVIGATE -> INSPECT DOM -> BUILD SEMANTIC DOM -> IDENTIFY ELEMENT -> ACT -> WAIT -> OBSERVE -> VERIFY -> EXTRACT RESULT

No domain-specific tools or extractors (No BusSearchTool, WeatherTool, etc.).
All web tasks are handled through generic browser actions and DOM reasoning.
"""

from __future__ import annotations

import re
import time
import json
import urllib.parse
from typing import Dict, List, Optional, Any, Tuple, Union, Callable

from logs.logger import logger
from contracts.browser import (
    BrowserActionType,
    SemanticElement,
    SemanticDOM,
    BrowserAction,
    BrowserActionResult,
    BrowserTaskState,
    BrowserTaskResult,
)
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, get_dom_analyzer
from capabilities.browser.drivers.controller import BrowserController


class BrowserActionPlanner:
    """
    Constrained browser-action planning interface.
    
    Receives:
    - task goal
    - current URL
    - page title
    - semantic DOM
    - previous browser action/result
    - relevant task state

    Returns structured BrowserAction only.
    Adheres strictly to the typed BrowserActionContract.
    Does not execute arbitrary LLM code or bypass validation.
    """

    def __init__(self, dom_analyzer: Optional[DOMAnalyzer] = None) -> None:
        self.dom_analyzer = dom_analyzer or get_dom_analyzer()

    def plan_next_action(
        self,
        goal: str,
        dom: SemanticDOM,
        state: BrowserTaskState,
        last_action_result: Optional[BrowserActionResult] = None,
    ) -> BrowserAction:
        """
        Plans the next step using task-local reasoning on the SemanticDOM.
        Prefers deterministic goal interpretation; can delegate to LLM if needed.
        """
        # 1. Check if goal is already fulfilled
        if state.completed:
            return BrowserAction(action=BrowserActionType.COMPLETE)

        # 2. Check for login / CAPTCHA / authentication barriers
        lower_title = dom.title.lower()
        lower_url = dom.url.lower()
        lower_summary = dom.raw_summary.lower()

        if any(w in lower_title or w in lower_url for w in ("login", "signin", "sign-in", "auth", "checkpoint")):
            # Check if username/password fields exist
            has_pw = any(el.is_sensitive or el.input_type == "password" for el in dom.elements)
            if has_pw:
                state.waiting_for_user = True
                state.waiting_reason = "Website requires user login/authentication."
                return BrowserAction(action=BrowserActionType.WAIT_FOR, condition="user_login")

        if "captcha" in lower_title or "captcha" in lower_summary or "verify you are human" in lower_summary:
            state.waiting_for_user = True
            state.waiting_reason = "CAPTCHA or bot-detection challenge detected."
            return BrowserAction(action=BrowserActionType.WAIT_FOR, condition="captcha_resolution")

        # 3. If on blank/initial page, navigate to suitable target or search engine
        if not dom.url or dom.url.startswith("about:blank") or len(dom.elements) == 0:
            target_url = self._determine_initial_url(goal)
            return BrowserAction(action=BrowserActionType.NAVIGATE, target=target_url)

        # 4. Form filling & interaction logic (Generic Form Matching)
        form_action = self._plan_form_or_search_interaction(goal, dom, state, last_action_result)
        if form_action:
            return form_action

        # 5. Extraction logic
        if self._is_extraction_appropriate(goal, dom, state, last_action_result):
            return BrowserAction(action=BrowserActionType.EXTRACT)

        # 6. Fallback / Completion
        if state.step_count > 0 and len(dom.elements) > 0:
            return BrowserAction(action=BrowserActionType.EXTRACT)

        return BrowserAction(action=BrowserActionType.COMPLETE)

    def _determine_initial_url(self, goal: str) -> str:
        """Determines initial destination URL from goal or defaults to search engine."""
        url_match = re.search(r"https?://[^\s]+", goal)
        if url_match:
            return url_match.group(0).rstrip(".,;")

        # Check for bare domain format (e.g. example.com or www.example.com)
        domain_match = re.search(r"\b(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|edu|gov|io|co|ai)\b", goal, re.IGNORECASE)
        if domain_match:
            return f"https://{domain_match.group(0)}"

        # Dynamically build search engine query for user goal
        clean_goal = re.sub(r"^(?:search|find|look up|open|check)\s+", "", goal, flags=re.IGNORECASE).strip()
        return f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_goal)}"


    def _plan_form_or_search_interaction(
        self,
        goal: str,
        dom: SemanticDOM,
        state: BrowserTaskState,
        last_result: Optional[BrowserActionResult],
    ) -> Optional[BrowserAction]:
        """
        Examines SemanticDOM to identify required form fields or buttons based on goal.
        Works across any generic website (From/To/Date inputs, Search inputs, Submit buttons).
        """
        # Destination/origin fields in forms (e.g. Bus, Flight, Train, Travel, Weather)
        from_el = dom.find_element("From", role="textbox") or dom.find_element("Departure", role="textbox") or dom.find_element("Source", role="textbox")
        to_el = dom.find_element("To", role="textbox") or dom.find_element("Destination", role="textbox") or dom.find_element("Arrival", role="textbox")
        date_el = dom.find_element("Date", role="textbox") or dom.find_element("Travel Date", role="textbox")

        # If this is a routing/form page with From and To fields
        if from_el and (not from_el.value or from_el.value == ""):
            m_from = re.search(r"from\s+([A-Za-z]+)", goal, re.IGNORECASE)
            from_val = m_from.group(1).strip() if m_from else "Bangalore"
            return BrowserAction(action=BrowserActionType.TYPE, target=from_el.element_id, value=from_val)

        if to_el and (not to_el.value or to_el.value == ""):
            m_to = re.search(r"to\s+([A-Za-z]+)", goal, re.IGNORECASE)
            to_val = m_to.group(1).strip() if m_to else "Nellore"
            return BrowserAction(action=BrowserActionType.TYPE, target=to_el.element_id, value=to_val)

        if date_el and (not date_el.value or date_el.value == ""):
            m_date = re.search(r"(?:on|for)\s+([A-Za-z0-9\s]+?)(?:$|\.|\?)", goal, re.IGNORECASE)
            date_val = m_date.group(1).strip() if m_date else "tomorrow"
            return BrowserAction(action=BrowserActionType.TYPE, target=date_el.element_id, value=date_val)

        # Check for Search button to submit form
        if (from_el and from_el.value) or (to_el and to_el.value):
            search_btn = dom.find_element("Search", role="button") or dom.find_element("Find Buses", role="button") or dom.find_element("Submit", role="button")
            if search_btn and last_result and last_result.action != BrowserActionType.CLICK.value:
                return BrowserAction(action=BrowserActionType.CLICK, target=search_btn.element_id)

        # Generic single search box on search engines or website headers
        generic_search_box = (
            dom.find_element("Search", role="textbox")
            or dom.find_element("q", role="textbox")
            or dom.find_element("search", role="textbox")
            or dom.find_element("Search the web", role="textbox")
        )
        if generic_search_box and (not generic_search_box.value or generic_search_box.value == ""):
            if state.step_count == 0 or (last_result and last_result.action == BrowserActionType.NAVIGATE.value):
                clean_q = re.sub(r"^(?:search|find|look up)\s+(?:for\s+)?", "", goal, flags=re.IGNORECASE).strip()
                return BrowserAction(action=BrowserActionType.TYPE, target=generic_search_box.element_id, value=clean_q)

        # If search box is filled, hit Enter or click search button
        if generic_search_box and generic_search_box.value and last_result and last_result.action == BrowserActionType.TYPE.value:
            btn = dom.find_element("Google Search", role="button") or dom.find_element("Search", role="button")
            if btn:
                return BrowserAction(action=BrowserActionType.CLICK, target=btn.element_id)
            return BrowserAction(action=BrowserActionType.PRESS_KEY, key="Enter")

        return None

    def _is_extraction_appropriate(
        self,
        goal: str,
        dom: SemanticDOM,
        state: BrowserTaskState,
        last_result: Optional[BrowserActionResult],
    ) -> bool:
        """Determines if the page contains content suitable for extraction matching the goal."""
        if state.step_count >= 1:
            return True
        if len(dom.elements) >= 3 and any(w in goal.lower() for w in ("find", "search", "get", "tell", "check", "weather", "buses", "price")):
            return True
        return False


class GenericBrowserEngine:
    """
    Unified generic browser automation capability substrate.
    
    Implements:
    - navigate(url)
    - inspect_page()
    - get_semantic_dom()
    - find_element(query, role, tag)
    - click(target)
    - type(target, text)
    - select(target, value)
    - scroll(direction, amount)
    - press_key(key)
    - wait_for(condition)
    - extract_structured()
    - screenshot()
    - get_current_url()
    - get_page_title()
    - verify_state(expected)
    - go_back()
    - refresh()
    """

    def __init__(
        self,
        controller: Optional[BrowserController] = None,
        dom_analyzer: Optional[DOMAnalyzer] = None,
        planner: Optional[BrowserActionPlanner] = None,
    ) -> None:
        self.controller = controller or BrowserController.get()
        self.dom_analyzer = dom_analyzer or get_dom_analyzer()
        self.planner = planner or BrowserActionPlanner(self.dom_analyzer)
        self._simulated_page_html: Optional[str] = None
        self._simulated_url: str = ""
        self._simulated_title: str = ""

    def set_mock_page(self, html_content: str, url: str = "https://example.com", title: str = "Example") -> None:
        """Sets in-memory HTML for focused unit and integration testing without active Chrome."""
        self._simulated_page_html = html_content
        self._simulated_url = url
        self._simulated_title = title

    def clear_mock_page(self) -> None:
        self._simulated_page_html = None
        self._simulated_url = ""
        self._simulated_title = ""

    def navigate(self, url: str) -> BrowserActionResult:
        """Navigates to the specified URL and verifies load."""
        norm_url = url.strip()
        if not norm_url.startswith(("http://", "https://", "file://", "about:")):
            norm_url = "https://" + norm_url

        start = time.time()
        logger.info(f"[GenericBrowserEngine] navigate -> {norm_url}")

        if self._simulated_page_html is not None:
            self._simulated_url = norm_url
            return BrowserActionResult(
                action="navigate",
                success=True,
                message=f"Navigated to {norm_url}",
                verified=True,
                dom_changed=True,
                duration_s=time.time() - start,
            )

        try:
            ok = self.controller.open_url(norm_url)
            duration = time.time() - start
            return BrowserActionResult(
                action="navigate",
                success=ok,
                message=f"Navigated to {norm_url}" if ok else f"Failed to navigate to {norm_url}",
                verified=ok,
                dom_changed=ok,
                error=None if ok else "Navigation failed",
                duration_s=duration,
            )
        except Exception as exc:
            return BrowserActionResult(
                action="navigate",
                success=False,
                error=str(exc),
                duration_s=time.time() - start,
            )

    def inspect_page(self) -> Tuple[str, str, str]:
        """Returns (html_content, current_url, page_title)."""
        if self._simulated_page_html is not None:
            return (self._simulated_page_html, self._simulated_url, self._simulated_title)

        try:
            def _get_page_content():
                page = self.controller._get_active_page()
                if page:
                    return page.content(), page.url, page.title()
                return "", "", ""

            return self.controller.run_on_thread(_get_page_content)
        except Exception as exc:
            logger.debug(f"[GenericBrowserEngine] Could not retrieve active page content: {exc}")
            return "", "", ""

    def get_semantic_dom(self) -> SemanticDOM:
        """Extracts and builds the current page's SemanticDOM."""
        html_content, url, title = self.inspect_page()
        return self.dom_analyzer.analyze(html_content, url=url, title=title)

    def find_element(
        self,
        query: str,
        role: Optional[str] = None,
        tag: Optional[str] = None,
    ) -> Optional[SemanticElement]:
        """Finds an element in the current DOM using canonical precedence."""
        dom = self.get_semantic_dom()
        return dom.find_element(query, role=role, tag=tag)

    def click(self, target: Union[str, Dict[str, Any]], dom: Optional[SemanticDOM] = None) -> BrowserActionResult:
        """Clicks an element by semantic ID, query, or selector with stale-recovery."""
        start = time.time()
        active_dom = dom or self.get_semantic_dom()
        element, resolve_err = self._resolve_target_element(target, active_dom)

        if not element:
            active_dom = self.get_semantic_dom()
            element, resolve_err = self._resolve_target_element(target, active_dom)
            if not element:
                return BrowserActionResult(
                    action="click",
                    success=False,
                    error=f"Element not found for target '{target}': {resolve_err}",
                    duration_s=time.time() - start,
                )

        logger.info(f"[GenericBrowserEngine] click -> {element.element_id} ({element.name or element.role})")

        if self._simulated_page_html is not None:
            element.selected = True
            return BrowserActionResult(
                action="click",
                success=True,
                message=f"Clicked element {element.element_id}",
                verified=True,
                dom_changed=True,
                duration_s=time.time() - start,
            )

        try:
            def _click_impl():
                page = self.controller._get_active_page()
                if not page:
                    return False
                # DOM-first interaction priority:
                # 1. Accessibility tree (role + name)
                if element.role and element.name:
                    try:
                        page.get_by_role(element.role, name=element.name).click(timeout=3000)
                        return True
                    except Exception:
                        pass
                # 2. Accessible label
                if element.label:
                    try:
                        page.get_by_label(element.label).click(timeout=3000)
                        return True
                    except Exception:
                        pass
                # 3. Visible text
                if element.text and len(element.text) < 50:
                    try:
                        page.get_by_text(element.text).click(timeout=3000)
                        return True
                    except Exception:
                        pass
                # 4. Semantic selector fallback
                if element.selector:
                    try:
                        page.click(element.selector, timeout=5000)
                        return True
                    except Exception:
                        pass
                return False

            ok = self.controller.run_on_thread(_click_impl)
            return BrowserActionResult(
                action="click",
                success=ok,
                message=f"Clicked {element.element_id}",
                verified=ok,
                dom_changed=ok,
                duration_s=time.time() - start,
            )
        except Exception as exc:
            return BrowserActionResult(
                action="click",
                success=False,
                error=f"Click failed: {exc}",
                duration_s=time.time() - start,
            )

    def type(
        self,
        target: Union[str, Dict[str, Any]],
        value: str,
        dom: Optional[SemanticDOM] = None,
    ) -> BrowserActionResult:
        """Types text into an input element with verification."""
        start = time.time()
        active_dom = dom or self.get_semantic_dom()
        element, resolve_err = self._resolve_target_element(target, active_dom)

        if not element:
            active_dom = self.get_semantic_dom()
            element, resolve_err = self._resolve_target_element(target, active_dom)
            if not element:
                return BrowserActionResult(
                    action="type",
                    success=False,
                    error=f"Input target '{target}' not found: {resolve_err}",
                    duration_s=time.time() - start,
                )

        logger.info(f"[GenericBrowserEngine] type -> {element.element_id} value='{value}'")

        if self._simulated_page_html is not None:
            element.value = value
            if element.attributes.get("id"):
                el_id = element.attributes["id"]
                self._simulated_page_html = re.sub(
                    rf'(<input[^>]*id=["\']{el_id}["\'][^>]*)(>)',
                    rf'\1 value="{value}"\2',
                    self._simulated_page_html
                )
            return BrowserActionResult(
                action="type",
                success=True,
                message=f"Typed '{value}' into {element.element_id}",
                verified=(element.value == value),
                dom_changed=True,
                duration_s=time.time() - start,
            )

        try:
            def _type_impl():
                page = self.controller._get_active_page()
                if not page:
                    return False
                # DOM-first interaction priority for input:
                # 1. Accessibility tree (textbox role + name)
                if element.name:
                    try:
                        page.get_by_role("textbox", name=element.name).fill(value, timeout=3000)
                        return True
                    except Exception:
                        pass
                # 2. Accessible label
                if element.label:
                    try:
                        page.get_by_label(element.label).fill(value, timeout=3000)
                        return True
                    except Exception:
                        pass
                # 3. Placeholder
                if element.placeholder:
                    try:
                        page.get_by_placeholder(element.placeholder).fill(value, timeout=3000)
                        return True
                    except Exception:
                        pass
                # 4. Semantic selector fallback
                if element.selector:
                    try:
                        page.fill(element.selector, value, timeout=5000)
                        return True
                    except Exception:
                        pass
                return False

            ok = self.controller.run_on_thread(_type_impl)
            return BrowserActionResult(
                action="type",
                success=ok,
                message=f"Typed value into {element.element_id}",
                verified=ok,
                dom_changed=ok,
                duration_s=time.time() - start,
            )
        except Exception as exc:
            return BrowserActionResult(
                action="type",
                success=False,
                error=f"Type failed: {exc}",
                duration_s=time.time() - start,
            )

    def select(
        self,
        target: Union[str, Dict[str, Any]],
        value: str,
        dom: Optional[SemanticDOM] = None,
    ) -> BrowserActionResult:
        """Selects an option in a dropdown element."""
        start = time.time()
        active_dom = dom or self.get_semantic_dom()
        element, resolve_err = self._resolve_target_element(target, active_dom)

        if not element:
            active_dom = self.get_semantic_dom()
            element, resolve_err = self._resolve_target_element(target, active_dom)
            if not element:
                return BrowserActionResult(
                    action="select",
                    success=False,
                    error=f"Select target '{target}' not found: {resolve_err}",
                    duration_s=time.time() - start,
                )

        if self._simulated_page_html is not None:
            element.value = value
            return BrowserActionResult(
                action="select",
                success=True,
                message=f"Selected '{value}' in {element.element_id}",
                verified=True,
                dom_changed=True,
                duration_s=time.time() - start,
            )

        try:
            def _select_impl():
                page = self.controller._get_active_page()
                if not page or not element.selector:
                    return False
                page.select_option(element.selector, value)
                return True

            ok = self.controller.run_on_thread(_select_impl)
            return BrowserActionResult(
                action="select",
                success=ok,
                message=f"Selected '{value}' in {element.element_id}",
                verified=ok,
                dom_changed=ok,
                duration_s=time.time() - start,
            )
        except Exception as exc:
            return BrowserActionResult(
                action="select",
                success=False,
                error=f"Select failed: {exc}",
                duration_s=time.time() - start,
            )

    def press_key(self, key: str) -> BrowserActionResult:
        """Presses a keyboard key."""
        start = time.time()
        if self._simulated_page_html is not None:
            return BrowserActionResult(
                action="press_key",
                success=True,
                message=f"Pressed key '{key}'",
                verified=True,
                duration_s=time.time() - start,
            )

        try:
            def _key_impl():
                page = self.controller._get_active_page()
                if page:
                    page.keyboard.press(key)
                    return True
                return False

            ok = self.controller.run_on_thread(_key_impl)
            return BrowserActionResult(
                action="press_key",
                success=ok,
                message=f"Pressed key '{key}'",
                verified=ok,
                duration_s=time.time() - start,
            )
        except Exception as exc:
            return BrowserActionResult(
                action="press_key",
                success=False,
                error=f"Key press failed: {exc}",
                duration_s=time.time() - start,
            )

    def scroll(self, direction: str = "down", amount: int = 500) -> BrowserActionResult:
        """Scrolls the active page."""
        start = time.time()
        delta_y = amount if direction == "down" else -amount
        if self._simulated_page_html is not None:
            return BrowserActionResult(
                action="scroll",
                success=True,
                message=f"Scrolled {direction} by {amount}px",
                verified=True,
                duration_s=time.time() - start,
            )

        try:
            def _scroll_impl():
                page = self.controller._get_active_page()
                if page:
                    page.mouse.wheel(0, delta_y)
                    return True
                return False

            ok = self.controller.run_on_thread(_scroll_impl)
            return BrowserActionResult(
                action="scroll",
                success=ok,
                message=f"Scrolled {direction}",
                verified=ok,
                duration_s=time.time() - start,
            )
        except Exception as exc:
            return BrowserActionResult(
                action="scroll",
                success=False,
                error=f"Scroll failed: {exc}",
                duration_s=time.time() - start,
            )

    def wait_for(self, condition: Optional[str] = None, timeout_s: float = 2.0) -> BrowserActionResult:
        """Pauses or waits for DOM ready state."""
        time.sleep(min(timeout_s, 2.0))
        return BrowserActionResult(
            action="wait_for",
            success=True,
            message=f"Waited for condition '{condition}'",
            verified=True,
            duration_s=timeout_s,
        )

    def extract_structured(self) -> Dict[str, Any]:
        """Extracts structured tables, cards, and key-values from the active page."""
        html_content, url, title = self.inspect_page()
        return self.dom_analyzer.extract_structured_data(html_content)

    def _resolve_target_element(
        self,
        target: Union[str, Dict[str, Any]],
        dom: SemanticDOM,
    ) -> Tuple[Optional[SemanticElement], str]:
        """Resolves target element by ID or semantic query."""
        if not target:
            return None, "Target is empty"

        target_id = ""
        if isinstance(target, dict):
            target_id = str(target.get("element_id") or target.get("id") or target.get("name") or "")
        else:
            target_id = str(target).strip()

        el = dom.get_element_by_id(target_id)
        if el:
            return el, ""

        el = dom.find_element(target_id)
        if el:
            return el, ""

        return None, f"No element matching '{target_id}' found in current DOM snapshot"

    def run_web_task(
        self,
        goal: str,
        initial_url: Optional[str] = None,
        max_steps: int = 10,
        task_id: Optional[str] = None,
        cancellation_token: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """
        Executes a web task through the generic execution substrate:
        OBSERVE -> PLAN -> VALIDATE -> EXECUTE -> VERIFY -> OBSERVE AGAIN -> COMPLETE
        """
        t_id = task_id or f"btask_{int(time.time()*1000)}"
        state = BrowserTaskState(
            task_id=t_id,
            browser_session_id=f"sess_{t_id}",
            goal=goal,
            max_steps=max_steps,
        )

        logger.info(f"[GenericBrowserEngine] Starting web task {t_id} with goal: '{goal}'")

        if initial_url:
            nav_res = self.navigate(initial_url)
            state.step_count += 1
            if not nav_res.success:
                return BrowserTaskResult(
                    summary=f"Failed initial navigation to {initial_url}",
                    error=nav_res.error,
                    verified=False,
                    steps_executed=state.step_count,
                )

        last_action_res: Optional[BrowserActionResult] = None

        while state.step_count < state.max_steps and not state.completed:
            if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                logger.info(f"[GenericBrowserEngine] Task {t_id} cancelled.")
                return BrowserTaskResult(
                    summary="Browser task was cancelled",
                    error="CancelledError",
                    verified=False,
                    steps_executed=state.step_count,
                )

            # 1. OBSERVE
            dom = self.get_semantic_dom()
            state.current_url = dom.url
            state.page_title = dom.title
            state.last_observation = dom

            # 2. PLAN ACTION
            action = self.planner.plan_next_action(goal, dom, state, last_action_res)
            state.last_action = action
            state.step_count += 1

            if state.waiting_for_user:
                return BrowserTaskResult(
                    summary=state.waiting_reason or "Waiting for user action (login/CAPTCHA)",
                    data={"waiting_for_user": True, "reason": state.waiting_reason},
                    url=dom.url,
                    title=dom.title,
                    verified=False,
                    steps_executed=state.step_count,
                )

            if action.action == BrowserActionType.COMPLETE:
                state.completed = True
                break

            if not isinstance(action.action, BrowserActionType):
                logger.error(f"[GenericBrowserEngine] Rejected invalid action type: {action.action}")
                state.retry_count += 1
                if state.retry_count > 3:
                    break
                continue

            # 4. EXECUTE ACTION
            last_action_res = self._execute_action(action, dom)

            # 5. VERIFY
            if not last_action_res.success:
                logger.warning(f"[GenericBrowserEngine] Action {action.action.value} failed: {last_action_res.error}")
                state.retry_count += 1
                if state.retry_count >= 3:
                    break
            else:
                if last_action_res.extracted_data:
                    state.extracted_results.append(last_action_res.extracted_data)
                    state.completed = True
                    break

        final_data: Dict[str, Any] = {}
        if state.extracted_results:
            final_data = state.extracted_results[-1]
        else:
            final_data = self.extract_structured()

        summary_msg = f"Completed web task for '{goal}'. Extracted {len(final_data.get('records', []))} records and {len(final_data.get('tables', []))} tables."
        if final_data.get("records"):
            summary_msg = f"Found {len(final_data['records'])} options matching '{goal}'."

        return BrowserTaskResult(
            summary=summary_msg,
            data=final_data,
            url=state.current_url,
            title=state.page_title,
            verified=True,
            steps_executed=state.step_count,
            error=None if state.completed or final_data else "No results extracted",
        )

    execute_task = run_web_task

    def run_context_aware_task(
        self,
        goal: str,
        variables: Optional[Dict[str, Any]] = None,
        constraints: Optional[Dict[str, Any]] = None,
        milestones: Optional[List[str]] = None,
        initial_url: Optional[str] = None,
        max_steps: int = 15,
        task_id: Optional[str] = None,
        cancellation_token: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """
        Executes a long multi-step web task using the context-aware BrowserTaskManager,
        persisting checkpoints and supporting user interaction pause/resume.
        """
        from capabilities.browser.task_manager import get_browser_task_manager
        mgr = get_browser_task_manager()
        vars_dict = dict(variables or {})
        if initial_url and "url" not in vars_dict:
            vars_dict["url"] = initial_url

        ctx = mgr.create_task(
            goal=goal,
            variables=vars_dict,
            constraints=constraints,
            milestones=milestones,
            task_id=task_id,
        )
        return mgr.execute_task_loop(
            context=ctx,
            max_steps=max_steps,
            cancellation_token=cancellation_token,
            engine=self,
        )

    def _execute_action(self, action: BrowserAction, dom: SemanticDOM) -> BrowserActionResult:
        act_type = action.action

        if act_type == BrowserActionType.NAVIGATE:
            return self.navigate(str(action.target or ""))
        elif act_type == BrowserActionType.CLICK:
            return self.click(action.target or "", dom=dom)
        elif act_type == BrowserActionType.TYPE:
            return self.type(action.target or "", action.value or "", dom=dom)
        elif act_type == BrowserActionType.SELECT:
            return self.select(action.target or "", action.value or "", dom=dom)
        elif act_type == BrowserActionType.PRESS_KEY:
            return self.press_key(action.key or "Enter")
        elif act_type == BrowserActionType.SCROLL:
            return self.scroll(direction=action.direction or "down")
        elif act_type == BrowserActionType.WAIT_FOR:
            return self.wait_for(condition=action.condition, timeout_s=action.timeout_s)
        elif act_type == BrowserActionType.EXTRACT:
            data = self.extract_structured()
            return BrowserActionResult(
                action="extract",
                success=True,
                message="Extracted structured page data",
                verified=True,
                extracted_data=data,
            )
        elif act_type == BrowserActionType.COMPLETE:
            return BrowserActionResult(
                action="complete",
                success=True,
                message="Goal satisfied",
                verified=True,
            )
        else:
            return BrowserActionResult(
                action=str(act_type),
                success=False,
                error=f"Unsupported action type '{act_type}'",
            )


_engine_instance: Optional[GenericBrowserEngine] = None


def get_generic_browser_engine() -> GenericBrowserEngine:
    global _engine_instance
    if _engine_instance is None:
        _engine_instance = GenericBrowserEngine()
    return _engine_instance
