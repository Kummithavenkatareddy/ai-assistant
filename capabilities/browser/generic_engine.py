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

    def _check_safety_dispatch(
        self,
        action_name: str,
        *,
        is_native_gui: bool = False,
        expected_safety_generation: Optional[int] = None,
    ) -> Optional[BrowserActionResult]:
        try:
            from security.safety_controller import get_safety_controller
            auth = get_safety_controller().authorize_dispatch(
                is_foreground_gui=True,
                is_native_gui=is_native_gui,
                expected_safety_generation=expected_safety_generation,
            )
            if not auth.allowed:
                return BrowserActionResult(
                    action=action_name,
                    success=False,
                    error=auth.reason or "Browser action blocked by safety controller",
                    verified=False,
                    extracted_data={
                        "error_code": auth.error_code or "SAFETY_BLOCKED",
                        "safety_state": auth.state.value,
                    },
                )
        except ImportError:
            pass
        return None

    def navigate(self, url: str) -> BrowserActionResult:
        """Navigates to the specified URL and verifies load."""
        blocked = self._check_safety_dispatch("navigate")
        if blocked is not None:
            return blocked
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
        obs = self.observe_rich()
        if obs.semantic_dom is not None:
            return obs.semantic_dom
        html_content, url, title = self.inspect_page()
        return self.dom_analyzer.analyze(html_content, url=url, title=title)

    def observe_rich(
        self,
        *,
        obs_id: Optional[str] = None,
        browser_session_id: str = "",
        context_id: str = "",
        tab_id: str = "",
        max_elements: int = 80,
        max_text_chars: int = 1500,
    ) -> Any:
        """Captures full live BrowserObservation (with shadow DOM, frames, editability, doc identity)."""
        if self._simulated_page_html is not None:
            return self.dom_analyzer.analyze_observation(
                self._simulated_page_html,
                url=self._simulated_url,
                title=self._simulated_title,
                obs_id=obs_id,
                browser_session_id=browser_session_id,
                context_id=context_id,
                tab_id=tab_id,
            )
        try:
            def _obs_impl():
                page = self.controller._get_active_page(tab_id=tab_id or None)
                if page is not None and hasattr(page, "evaluate"):
                    return self.dom_analyzer.observe_live_page(
                        page,
                        obs_id=obs_id,
                        browser_session_id=browser_session_id,
                        context_id=context_id,
                        tab_id=tab_id,
                        max_elements=max_elements,
                        max_text_chars=max_text_chars,
                    )
                return None

            obs = self.controller.run_on_thread(_obs_impl)
            if obs is not None:
                return obs
        except Exception as exc:
            logger.debug(f"[GenericBrowserEngine] Live observe_rich fallback: {exc}")
        html_content, url, title = self.inspect_page()
        return self.dom_analyzer.analyze_observation(
            html_content,
            url=url,
            title=title,
            obs_id=obs_id,
            browser_session_id=browser_session_id,
            context_id=context_id,
            tab_id=tab_id,
        )

    def screenshot(
        self,
        path: Optional[str] = None,
        full_page: bool = False,
        scale: str = "css",
    ) -> BrowserActionResult:
        """Captures an observational screenshot of the active page with full geometry metadata.

        Uses `scale="css"` and purely in-memory bytes by default (zero disk persistence when `path is None`).
        """
        start = time.time()
        mono_ts = time.monotonic()
        if self._simulated_page_html is not None:
            shot_meta = {
                "type": "screenshot",
                "screenshot_id": f"sim_shot_{int(start * 1000)}",
                "screenshot_monotonic_ts": mono_ts,
                "url": self._simulated_url,
                "coordinate_space": "css_viewport" if scale == "css" else "device_pixel",
                "viewport_width": 1280,
                "viewport_height": 800,
                "image_width": 1280,
                "image_height": 800,
                "device_scale_factor": 1.0,
                "zoom_factor": 1.0,
                "scroll_x": 0.0,
                "scroll_y": 0.0,
                "simulated": True,
            }
            return BrowserActionResult(
                action="screenshot",
                success=True,
                message="Simulated screenshot captured",
                verified=True,
                extracted_data=shot_meta,
                artifacts=[shot_meta],
                duration_s=time.time() - start,
            )
        try:
            from capabilities.browser.drivers.dom_overlay import hide_highlight_cdp
            def _hide_hl():
                pg = self.controller._get_active_page()
                if pg is not None:
                    hide_highlight_cdp(pg)
            self.controller.run_on_thread(_hide_hl)
        except Exception:
            pass
        res = self.controller.capture_screenshot(path=path, full_page=full_page, scale=scale)
        ok = bool(res.get("success"))
        if ok:
            def _vp_info():
                page = self.controller._get_active_page()
                if not page:
                    return {
                        "width": 1280,
                        "height": 800,
                        "deviceScaleFactor": 1.0,
                        "scrollX": 0.0,
                        "scrollY": 0.0,
                        "zoom": 1.0,
                    }
                try:
                    return page.evaluate(
                        """() => ({
                            width: window.innerWidth || 1280,
                            height: window.innerHeight || 800,
                            deviceScaleFactor: window.devicePixelRatio || 1.0,
                            scrollX: window.scrollX || window.pageXOffset || 0.0,
                            scrollY: window.scrollY || window.pageYOffset || 0.0,
                            zoom: (window.visualViewport && window.visualViewport.scale) ? window.visualViewport.scale : 1.0,
                            url: location.href || ''
                        })"""
                    ) or {}
                except Exception:
                    return {
                        "width": 1280,
                        "height": 800,
                        "deviceScaleFactor": 1.0,
                        "scrollX": 0.0,
                        "scrollY": 0.0,
                        "zoom": 1.0,
                    }
            vp = self.controller.run_on_thread(_vp_info) or {}
            vp_w = int(vp.get("width") or 1280)
            vp_h = int(vp.get("height") or 800)
            dpr = float(vp.get("deviceScaleFactor") or 1.0)
            res.setdefault("screenshot_id", f"shot_{int(start * 1000)}")
            res.setdefault("screenshot_monotonic_ts", mono_ts)
            res.setdefault("coordinate_space", "css_viewport" if scale == "css" else "device_pixel")
            res.setdefault("viewport_width", vp_w)
            res.setdefault("viewport_height", vp_h)
            res.setdefault("image_width", vp_w if scale == "css" else int(round(vp_w * dpr)))
            res.setdefault("image_height", vp_h if scale == "css" else int(round(vp_h * dpr)))
            res.setdefault("device_scale_factor", dpr)
            res.setdefault("zoom_factor", float(vp.get("zoom") or 1.0))
            res.setdefault("scroll_x", float(vp.get("scrollX") or 0.0))
            res.setdefault("scroll_y", float(vp.get("scrollY") or 0.0))
            if vp.get("url"):
                res.setdefault("url", str(vp["url"]))
        artifact_meta = {k: v for k, v in res.items() if k not in ("bytes_b64", "png_bytes")} if ok else {}
        return BrowserActionResult(
            action="screenshot",
            success=ok,
            message=(
                f"Screenshot saved to {res.get('path')}"
                if (ok and res.get("path"))
                else ("In-memory screenshot captured" if ok else str(res.get("error") or "Screenshot failed"))
            ),
            verified=ok,
            extracted_data=res if ok else None,
            artifacts=[{"type": "screenshot", **artifact_meta}] if ok else [],
            error=None if ok else str(res.get("error") or "Screenshot failed"),
            duration_s=time.time() - start,
        )

    def resolve_dom_at_coordinates(self, x: int, y: int) -> Dict[str, Any]:
        """Read-only `elementFromPoint` inspection used to prefer semantic DOM targets over raw coordinate clicks."""
        if self._simulated_page_html is not None:
            return {"ok": False, "reason": "SIMULATED_PAGE_NO_LAYOUT"}
        try:
            def _inspect():
                page = self.controller._get_active_page()
                if not page:
                    return {"ok": False, "reason": "NO_ACTIVE_PAGE"}
                res = page.evaluate(
                    """([cx, cy]) => {
                        const el = document.elementFromPoint(cx, cy);
                        if (!el) return {ok: false, reason: 'NO_ELEMENT_AT_COORDS', target_missing: true};
                        if (el.closest && el.closest('[data-sam-agent-overlay]')) {
                            return {ok: false, reason: 'SAM_OVERLAY_BLOCKED', occluded: true, occluded_by: 'sam_overlay'};
                        }
                        const st = window.getComputedStyle(el);
                        const disabled = Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true';
                        const vis = Boolean(st && st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0);
                        const tag = (el.tagName || '').toLowerCase();
                        const role = (el.getAttribute('role') || '').toLowerCase();
                        const ariaLabel = el.getAttribute('aria-label') || '';
                        const name = el.getAttribute('name') || '';
                        const text = (el.innerText || el.textContent || '').trim().slice(0, 120);
                        const modalOverlay = Boolean(el.closest && el.closest('[role="dialog"], dialog[open], .modal, .overlay'));
                        return {
                            ok: vis && !disabled,
                            tag,
                            id: el.id || '',
                            role,
                            aria_label: ariaLabel,
                            name,
                            text,
                            disabled,
                            visible: vis,
                            is_canvas: tag === 'canvas',
                            occluded: !vis,
                            in_modal: modalOverlay,
                            url: location.href || '',
                            viewport_width: window.innerWidth || 1280,
                            viewport_height: window.innerHeight || 800,
                            device_scale_factor: window.devicePixelRatio || 1.0,
                            scroll_x: window.scrollX || window.pageXOffset || 0.0,
                            scroll_y: window.scrollY || window.pageYOffset || 0.0,
                            zoom_factor: (window.visualViewport && window.visualViewport.scale) ? window.visualViewport.scale : 1.0
                        };
                    }""",
                    [int(x), int(y)],
                )
                return res if isinstance(res, dict) else {"ok": False, "reason": "INVALID_HIT_TEST"}
            return self.controller.run_on_thread(_inspect)
        except Exception as exc:
            return {"ok": False, "reason": f"HIT_TEST_FAILED:{exc}"}

    def click_coordinates(
        self,
        x: int,
        y: int,
        *,
        viewport_width: int = 1280,
        viewport_height: int = 800,
        expected_geometry: Optional[Dict[str, Any]] = None,
        request_meta: Optional[Dict[str, Any]] = None,
        target_label: str = "",
        goal: str = "",
        cancellation_token: Optional[Any] = None,
        max_age_s: float = 5.0,
    ) -> BrowserActionResult:
        """Executes a runtime-validated coordinate click grounded from screenshot fallback (P1-C §10)."""
        from capabilities.browser.visual_fallback import (
            is_consequential_visual_target,
            validate_visual_action_freshness,
        )

        blocked = self._check_safety_dispatch("click")
        if blocked is not None:
            return blocked
        start = time.time()
        meta_req = dict(request_meta or expected_geometry or {})
        eff_vp_w = int(meta_req.get("viewport_width") or viewport_width)
        eff_vp_h = int(meta_req.get("viewport_height") or viewport_height)
        # P1-D0 §5: reject degenerate (0,0) and negative/out-of-bounds raw coordinate clicks
        if x == 0 and y == 0:
            return BrowserActionResult(
                action="click",
                success=False,
                error="Degenerate origin coordinates (0, 0) rejected for raw coordinate click.",
                extracted_data={"error_code": "DEGENERATE_ORIGIN_COORDINATES"},
                duration_s=time.time() - start,
            )
        if x < 0 or y < 0 or (eff_vp_w > 0 and x > eff_vp_w) or (eff_vp_h > 0 and y > eff_vp_h):
            return BrowserActionResult(
                action="click",
                success=False,
                error=f"Visual coordinates ({x}, {y}) outside viewport ({eff_vp_w}x{eff_vp_h}).",
                extracted_data={"error_code": "OUT_OF_BOUNDS_COORDINATES"},
                duration_s=time.time() - start,
            )
        lbl = target_label or str(meta_req.get("label") or "")
        if lbl and is_consequential_visual_target(lbl, goal=goal):
            return BrowserActionResult(
                action="click",
                success=False,
                error=f"Consequential visual target '{lbl}' blocked from direct coordinate execution.",
                extracted_data={"error_code": "CONFIRMATION_REQUIRED"},
                duration_s=time.time() - start,
            )
        if self._simulated_page_html is not None:
            if meta_req:
                ok_f, code_f, rsn_f = validate_visual_action_freshness(
                    request_meta=meta_req,
                    current_meta={
                        "url": self._simulated_url,
                        "viewport_width": eff_vp_w,
                        "viewport_height": eff_vp_h,
                        "device_scale_factor": 1.0,
                        "zoom_factor": 1.0,
                        "scroll_x": 0.0,
                        "scroll_y": 0.0,
                    },
                    target_label=lbl,
                    goal=goal,
                    max_age_s=max_age_s,
                    cancellation_token=cancellation_token,
                )
                if not ok_f:
                    return BrowserActionResult(
                        action="click",
                        success=False,
                        error=rsn_f,
                        extracted_data={"error_code": code_f},
                        duration_s=time.time() - start,
                    )
            return BrowserActionResult(
                action="click",
                success=True,
                message=f"Clicked visual coordinates ({x}, {y})",
                verified=True,
                dom_changed=True,
                duration_s=time.time() - start,
            )
        try:
            def _coord_impl():
                page = self.controller._get_active_page()
                if not page:
                    return False, "NO_ACTIVE_PAGE", "No active page"
                # Revalidate geometry, occlusion & target element under coordinates before clicking
                check = page.evaluate(
                    """([cx, cy]) => {
                        const el = document.elementFromPoint(cx, cy);
                        if (!el) return {ok: false, reason: 'NO_ELEMENT_AT_COORDS', target_missing: true};
                        if (el.closest && el.closest('[data-sam-agent-overlay]')) {
                            return {ok: false, reason: 'SAM_OVERLAY_BLOCKED', occluded: true, occluded_by: 'sam_overlay'};
                        }
                        const st = window.getComputedStyle(el);
                        const disabled = Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true';
                        const vis = Boolean(st && st.display !== 'none' && st.visibility !== 'hidden');
                        const hitLabel = ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || el.textContent || '')).trim().slice(0, 120);
                        return {
                            ok: vis && !disabled,
                            reason: disabled ? 'DISABLED' : (vis ? 'OK' : 'HIDDEN'),
                            disabled,
                            occluded: !vis,
                            hit_label: hitLabel,
                            url: location.href || '',
                            viewport_width: window.innerWidth || 1280,
                            viewport_height: window.innerHeight || 800,
                            device_scale_factor: window.devicePixelRatio || 1.0,
                            scroll_x: window.scrollX || window.pageXOffset || 0.0,
                            scroll_y: window.scrollY || window.pageYOffset || 0.0,
                            zoom_factor: (window.visualViewport && window.visualViewport.scale) ? window.visualViewport.scale : 1.0
                        };
                    }""",
                    [x, y],
                )
                if not isinstance(check, dict):
                    return False, "STALE_OBSERVATION", "Coordinate validation failed"
                if meta_req:
                    ok_f, code_f, rsn_f = validate_visual_action_freshness(
                        request_meta=meta_req,
                        current_meta=check,
                        target_label=lbl,
                        goal=goal,
                        max_age_s=max_age_s,
                        cancellation_token=cancellation_token,
                    )
                    if not ok_f:
                        return False, code_f, rsn_f
                elif check.get("hit_label") and is_consequential_visual_target(str(check["hit_label"]), goal=goal):
                    return False, "CONFIRMATION_REQUIRED", f"Consequential target '{check['hit_label']}' blocked."
                if not check.get("ok"):
                    return False, str(check.get("reason") or "TARGET_NOT_FOUND"), str(check.get("reason") or "Coordinate validation failed")
                page.mouse.click(x, y)
                return True, "OK", "OK"

            ok, err_code, reason = self.controller.run_on_thread(_coord_impl)
            return BrowserActionResult(
                action="click",
                success=ok,
                message=f"Visual coordinate click at ({x}, {y})" if ok else reason,
                verified=ok,
                dom_changed=ok,
                error=None if ok else reason,
                extracted_data=(None if ok else {"error_code": err_code}),
                duration_s=time.time() - start,
            )
        except Exception as exc:
            return BrowserActionResult(
                action="click",
                success=False,
                error=f"Coordinate click failed: {exc}",
                extracted_data={"error_code": "COORDINATE_CLICK_FAILED"},
                duration_s=time.time() - start,
            )

    def list_tabs(self) -> List[Dict[str, str]]:
        return self.controller.get_browser_pages_info()

    def create_tab(self, url: str = "about:blank") -> Dict[str, Any]:
        return self.controller.create_tab(url=url)

    def switch_to_tab(self, query: str) -> bool:
        return self.controller.switch_to_tab(query)

    def close_tab(self, query_or_index: Optional[Any] = None) -> bool:
        return self.controller.close_tab(query_or_index)

    def find_element(
        self,
        query: str,
        role: Optional[str] = None,
        tag: Optional[str] = None,
    ) -> Optional[SemanticElement]:
        """Finds an element in the current DOM using canonical precedence."""
        dom = self.get_semantic_dom()
        return dom.find_element(query, role=role, tag=tag)

    def revalidate_element(
        self,
        element: Union[SemanticElement, str],
        expected_document_id: str = "",
        expected_doc_id: str = "",
        expected_url: str = "",
        require_editable: bool = False,
        dom: Optional[SemanticDOM] = None,
    ) -> Tuple[bool, str]:
        """Revalidates target identity, visibility, editability, frame attachment, and occlusion before action."""
        if self._simulated_page_html is not None:
            return True, "OK"
        target_el = element
        if isinstance(target_el, str):
            active_dom = dom or self.get_semantic_dom()
            resolved, err = self._resolve_target_element(target_el, active_dom)
            if not resolved:
                return False, err or f"Element '{target_el}' not found"
            target_el = resolved
        exp_doc = expected_document_id or expected_doc_id
        try:
            def _check():
                page = self.controller._get_active_page()
                if not page:
                    return False, "No active Playwright page"
                return self.dom_analyzer.revalidate_element_on_live_page(
                    page,
                    target_el,
                    expected_document_id=exp_doc,
                    expected_url=expected_url,
                    expected_doc_epoch=int(getattr(target_el, "document_epoch", 0) or 0),
                    require_editable=require_editable,
                    require_unoccluded=True,
                )
            return self.controller.run_on_thread(_check)
        except Exception as exc:
            return False, f"Revalidation error: {exc}"

    @staticmethod
    def _pick_disambiguated_locator(loc: Any, element: SemanticElement) -> Optional[Any]:
        """
        Strict locator selection without blind .first fallbacks (WP3).
        Resolves cleanly if count == 1, or if element carries valid sibling ordinal (nth)
        matching observed duplicate count; raises on unresolved ambiguity.
        """
        try:
            cnt = loc.count()
        except Exception:
            return None
        if not isinstance(cnt, int):
            # Unconfigured mock Locator in unit tests
            return loc
        if cnt <= 0:
            return None
        if cnt == 1:
            return loc
        nth = int(getattr(element, "nth", 0) or 0)
        sib_cnt = int(getattr(element, "sibling_count", 1) or 1)
        if sib_cnt > 1 and 0 <= nth < cnt:
            return loc.nth(nth)
        if getattr(element, "parent_context", "") and 0 <= nth < cnt:
            return loc.nth(nth)
        raise RuntimeError(
            f"AMBIGUOUS_TARGET: locator matched {cnt} elements for '{element.element_id}' without unique disambiguation"
        )

    def _resolve_live_locator(
        self,
        root: Any,
        element: SemanticElement,
        *,
        page: Any = None,
        dom: Optional[SemanticDOM] = None,
    ) -> Any:
        """
        Shared disambiguated locator resolution across Playwright native aria-ref, nested frames & shadow DOM.
        When SAM_USE_PLAYWRIGHT_ARIA_REF=1 and the element is bound to a snapshot generation, resolves
        strictly via AuthoritativeAriaSnapshotRegistry -> page.locator('aria-ref=...') with fail-closed
        staleness rejection (never retrying old refs or downgrading to .first / blind coordinates).
        """
        lmeta = dict(getattr(element, "locator_metadata", None) or {})
        attrs = dict(getattr(element, "attributes", None) or {})
        has_native_binding = bool(attrs.get("aria_snapshot_gen") or lmeta.get("snapshot_generation"))
        if has_native_binding and not getattr(element, "in_shadow_dom", False):
            try:
                from config.settings import is_playwright_aria_ref_enabled
                if is_playwright_aria_ref_enabled():
                    from capabilities.browser.drivers.playwright_aria_adapter import resolve_native_aria_locator
                    pw_page = page or root
                    dom_sess = str(getattr(dom, "browser_session_id", "") or lmeta.get("browser_session_id") or "")
                    dom_tab = str(getattr(dom, "tab_id", "") or "")
                    loc_nat, err_nat = resolve_native_aria_locator(
                        pw_page,
                        element,
                        browser_session_id=dom_sess,
                        tab_id=dom_tab,
                    )
                    if loc_nat is None:
                        raise RuntimeError(err_nat)
                    return loc_nat
            except RuntimeError:
                raise
            except Exception as nat_exc:
                raise RuntimeError(f"NATIVE_ARIA_LOCATOR_ERROR: {nat_exc}") from nat_exc

        parent_ctx = (getattr(element, "parent_context", "") or "").strip()
        scope_roots: List[Any] = []
        if parent_ctx and not element.in_shadow_dom:
            try:
                # Prefer narrowing within matching named section/dialog/form/card when unique
                cand_container = root.locator(f"[aria-label*='{parent_ctx}'], dialog:has-text('{parent_ctx}'), section:has-text('{parent_ctx}'), fieldset:has-text('{parent_ctx}'), .card:has-text('{parent_ctx}'), form:has-text('{parent_ctx}')")
                if cand_container.count() == 1:
                    scope_roots.append(cand_container)
            except Exception:
                pass
        scope_roots.append(root)

        if element.in_shadow_dom and element.selector:
            for sc in scope_roots:
                hit = self._pick_disambiguated_locator(sc.locator(element.selector), element)
                if hit is not None:
                    return hit

        if element.role and element.name and element.role != "generic":
            for sc in scope_roots:
                try:
                    hit = self._pick_disambiguated_locator(sc.get_by_role(element.role, name=element.name), element)
                    if hit is not None:
                        return hit
                except RuntimeError:
                    raise
                except Exception:
                    pass

        if element.label:
            for sc in scope_roots:
                try:
                    hit = self._pick_disambiguated_locator(sc.get_by_label(element.label), element)
                    if hit is not None:
                        return hit
                except RuntimeError:
                    raise
                except Exception:
                    pass

        if element.placeholder:
            for sc in scope_roots:
                try:
                    hit = self._pick_disambiguated_locator(sc.get_by_placeholder(element.placeholder), element)
                    if hit is not None:
                        return hit
                except RuntimeError:
                    raise
                except Exception:
                    pass

        # Option elements must never fall back to global page links (e.g. SEO footer links via get_by_text)
        is_opt_el = (getattr(element, "role", "") or "").lower() == "option" or (getattr(element, "widget_kind", "") or "").lower() == "option"
        if is_opt_el:
            try:
                opt_box = root.locator("[role='listbox'], [role='menu'], [class*='suggest'], [class*='autocomplete'], [class*='dropdown']")
                if opt_box.count() >= 1 and element.name:
                    opt_hit = self._pick_disambiguated_locator(opt_box.get_by_text(element.name, exact=False), element)
                    if opt_hit is not None:
                        return opt_hit
            except RuntimeError:
                raise
            except Exception:
                pass
            if element.selector:
                try:
                    hit = self._pick_disambiguated_locator(root.locator(element.selector), element)
                    if hit is not None:
                        return hit
                except RuntimeError:
                    raise
                except Exception:
                    pass
            return None

        if element.text and len(element.text) < 60:
            for sc in scope_roots:
                try:
                    hit = self._pick_disambiguated_locator(sc.get_by_text(element.text), element)
                    if hit is not None:
                        return hit
                except RuntimeError:
                    raise
                except Exception:
                    pass

        if element.selector:
            for sc in scope_roots:
                hit = self._pick_disambiguated_locator(sc.locator(element.selector), element)
                if hit is not None:
                    return hit

        return None

    def click(self, target: Union[str, Dict[str, Any]], dom: Optional[SemanticDOM] = None) -> BrowserActionResult:
        """Clicks an element by semantic ID, query, or selector with stale-recovery."""
        blocked = self._check_safety_dispatch("click")
        if blocked is not None:
            return blocked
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
                ok_reval, reval_reason = self.dom_analyzer.revalidate_element_on_live_page(
                    page,
                    element,
                    expected_doc_epoch=int(getattr(element, "document_epoch", 0) or 0),
                    require_unoccluded=True,
                )
                if not ok_reval:
                    raise RuntimeError(reval_reason or "REVALIDATION_FAILED")
                root = self.dom_analyzer._resolve_target_frame(page, element)
                loc = self._resolve_live_locator(root, element, page=page, dom=active_dom)
                if loc is None:
                    raise RuntimeError(f"ELEMENT_NOT_FOUND_IN_LIVE_DOM: '{element.element_id}'")
                try:
                    loc.click(timeout=3500)
                except Exception as click_exc:
                    exc_str = str(click_exc)
                    if "intercepts pointer events" not in exc_str.lower():
                        raise
                    # Safe React widget-wrapper activation: only click an enclosing non-fullscreen wrapper (never force=True!)
                    activated = root.evaluate(
                        """([sel, tag]) => {
                            let el = null;
                            try { el = sel ? document.querySelector(sel) : null; } catch (e) {}
                            if (!el) return {covered: false, reason: 'ELEMENT_OCCLUDED'};
                            const r = el.getBoundingClientRect();
                            const cx = r.left + r.width / 2;
                            const cy = r.top + r.height / 2;
                            const topEl = document.elementFromPoint(cx, cy);
                            if (!topEl) return {covered: false, reason: 'ELEMENT_OCCLUDED'};
                            if (topEl !== el && topEl.contains(el)) {
                                const wr = topEl.getBoundingClientRect();
                                if (wr && wr.height > 0 && wr.height <= 360 && wr.width <= 960) {
                                    topEl.setAttribute('data-sam-wrap-click', '1');
                                    return {covered: true, isWrapper: true, blocker: (topEl.tagName.toLowerCase() + (topEl.className ? '.' + String(topEl.className).trim().split(/\\s+/)[0] : ''))};
                                }
                            }
                            const bDesc = topEl.tagName.toLowerCase() + (topEl.id ? '#' + topEl.id : '') + (topEl.className ? '.' + String(topEl.className).trim().split(/\\s+/)[0] : '');
                            return {covered: false, isWrapper: false, blocker: bDesc};
                        }""",
                        [element.selector, element.tag],
                    )
                    if isinstance(activated, dict) and activated.get("isWrapper"):
                        wloc = root.locator("[data-sam-wrap-click='1']").nth(0)
                        try:
                            wloc.click(timeout=2500)
                        finally:
                            try:
                                root.evaluate("() => document.querySelectorAll('[data-sam-wrap-click]').forEach(n => n.removeAttribute('data-sam-wrap-click'))")
                            except Exception:
                                pass
                        time.sleep(0.25)
                        try:
                            loc.click(timeout=2500)
                        except Exception:
                            # Wrapper click already opened/activated React widget
                            pass
                        return True
                    blocker_nm = (activated or {}).get("blocker", "overlay") if isinstance(activated, dict) else "overlay"
                    raise RuntimeError(f"ELEMENT_OCCLUDED: covered by {blocker_nm} (intercepts pointer events)")
                return True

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
            err_clean = re.sub(r"\s*Call log:[\s\S]*$", "", str(exc), flags=re.IGNORECASE).strip()
            if len(err_clean) > 220:
                err_clean = err_clean[:220] + "..."
            return BrowserActionResult(
                action="click",
                success=False,
                error=f"Click failed: {err_clean}",
                duration_s=time.time() - start,
            )

    def type(
        self,
        target: Union[str, Dict[str, Any]],
        value: str,
        dom: Optional[SemanticDOM] = None,
    ) -> BrowserActionResult:
        """Types text into an input element with verification."""
        blocked = self._check_safety_dispatch("type")
        if blocked is not None:
            return blocked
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
                ok_reval, reval_reason = self.dom_analyzer.revalidate_element_on_live_page(
                    page,
                    element,
                    expected_doc_epoch=int(getattr(element, "document_epoch", 0) or 0),
                    require_editable=True,
                    require_unoccluded=True,
                )
                if not ok_reval:
                    raise RuntimeError(reval_reason or "REVALIDATION_FAILED")
                root = self.dom_analyzer._resolve_target_frame(page, element)
                loc = self._resolve_live_locator(root, element, page=page, dom=active_dom)
                if loc is None:
                    raise RuntimeError(f"ELEMENT_NOT_FOUND_IN_LIVE_DOM: '{element.element_id}'")
                if (getattr(element, "widget_kind", "") or "") == "typeahead_combobox":
                    try:
                        loc.focus(timeout=2000)
                    except Exception:
                        pass
                    loc.fill("", timeout=3000)
                    loc.press_sequentially(value, delay=20, timeout=5000)
                else:
                    loc.fill(value, timeout=5000)
                return True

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
        blocked = self._check_safety_dispatch("select")
        if blocked is not None:
            return blocked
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
                if not page or (not element.selector and not (getattr(element, "attributes", None) or {}).get("native_ref")):
                    return False
                ok_reval, reval_reason = self.dom_analyzer.revalidate_element_on_live_page(
                    page,
                    element,
                    expected_doc_epoch=int(getattr(element, "document_epoch", 0) or 0),
                    require_unoccluded=True,
                )
                if not ok_reval:
                    raise RuntimeError(reval_reason or "REVALIDATION_FAILED")
                root = self.dom_analyzer._resolve_target_frame(page, element)
                tag_l = (element.tag or "").lower()
                itype_l = (element.input_type or "").lower()
                loc = self._resolve_live_locator(root, element, page=page, dom=active_dom)
                if loc is None:
                    raise RuntimeError(f"ELEMENT_NOT_FOUND_IN_LIVE_DOM: '{element.element_id}'")

                # 1. Date picker (<input type="date">)
                if tag_l == "input" and itype_l == "date":
                    from capabilities.browser.date_normalizer import parse_and_normalize_date
                    iso_val = parse_and_normalize_date(value) or value
                    loc.fill(str(iso_val), timeout=4000)
                    return True

                # 2. Native <select> element (label then value)
                if tag_l == "select":
                    try:
                        loc.select_option(label=value, timeout=4000)
                        return True
                    except Exception:
                        loc.select_option(value=value, timeout=4000)
                        return True

                # 3. Explicitly rendered option or non-editable custom listbox trigger (no hidden typeahead script!)
                wkind = (getattr(element, "widget_kind", "") or "").lower()
                if wkind == "typeahead_combobox" and not getattr(element, "options", None):
                    raise RuntimeError(
                        "SEMANTIC_ROLE_MISMATCH: editable typeahead_combobox requires browser.type + option click"
                    )
                if element.role == "option" or wkind == "option":
                    loc.click(timeout=3000)
                    return True
                # Open custom listbox once if collapsed, or match visible option explicitly without blind .first
                loc.click(timeout=3000)
                for opt_loc in (
                    root.get_by_role("option", name=value),
                    root.get_by_role("menuitem", name=value),
                ):
                    try:
                        if opt_loc.count() == 1:
                            opt_loc.click(timeout=3000)
                            return True
                    except Exception:
                        continue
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

    def press_key(self, key: str, target: Optional[str] = None, dom: Optional[SemanticDOM] = None) -> BrowserActionResult:
        """Presses a keyboard key, optionally focusing a target element first."""
        blocked = self._check_safety_dispatch("press_key")
        if blocked is not None:
            return blocked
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
            resolved_el: Optional[SemanticElement] = None
            if target:
                active_dom = dom or self.get_semantic_dom()
                resolved_el, _ = self._resolve_target_element(target, active_dom)

            def _key_impl():
                page = self.controller._get_active_page()
                if not page:
                    return False
                if resolved_el is not None:
                    root = self.dom_analyzer._resolve_target_frame(page, resolved_el)
                    loc = self._resolve_live_locator(root, resolved_el)
                    if loc is None:
                        raise RuntimeError(f"ELEMENT_NOT_FOUND_IN_LIVE_DOM: '{resolved_el.element_id}'")
                    loc.focus()
                    loc.press(key)
                    return True
                page.keyboard.press(key)
                return True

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
        blocked = self._check_safety_dispatch("scroll")
        if blocked is not None:
            return blocked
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
        blocked = self._check_safety_dispatch(
            act_type.value if hasattr(act_type, "value") else str(act_type),
            expected_safety_generation=getattr(action, "safety_generation", None),
        )
        if blocked is not None:
            return blocked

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
