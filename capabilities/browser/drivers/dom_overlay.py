"""
DOM Agent Overlay for Browser Automation Sessions.
execution/drivers/browser/dom_overlay.py

Injects a visually-clear, isolated overlay into the active webpage
to communicate SAM's automation status to the user.

Design constraints:
- Uses Shadow DOM for isolation.
- Marked with data-sam-agent-overlay="true" (excluded from DOMAnalyzer).
- Never blocks automation clicks/events.
- Not part of form data or submission.
- Re-injected automatically after page navigation.
- Removed cleanly on task completion.
"""

from __future__ import annotations

import asyncio
from enum import Enum
from typing import Optional, Any

from logs.logger import logger


# ---------------------------------------------------------------------------
# Overlay States
# ---------------------------------------------------------------------------

class OverlayState(str, Enum):
    ACTIVE           = "ACTIVE"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    VERIFYING        = "VERIFYING"
    COMPLETED        = "COMPLETED"
    FAILED           = "FAILED"
    REMOVED          = "REMOVED"


# ---------------------------------------------------------------------------
# Overlay text for each state
# ---------------------------------------------------------------------------

_OVERLAY_CONTENT: dict[str, tuple[str, str]] = {
    # state -> (title, subtitle)
    OverlayState.ACTIVE: (
        "\u25cf SAM \u2014 Agent DOM is working",
        "Please don't interrupt while I complete this task.",
    ),
    OverlayState.WAITING_FOR_USER: (
        "\u25cf SAM needs your input",
        "Please complete the requested action, then tell SAM when you're done.",
    ),
    OverlayState.VERIFYING: (
        "\u25cf SAM \u2014 Verifying the page\u2026",
        "",
    ),
    OverlayState.COMPLETED: (
        "\u2713 SAM \u2014 Task completed",
        "",
    ),
    OverlayState.FAILED: (
        "\u26a0 SAM \u2014 Task paused",
        "Please check the SAM window.",
    ),
}

# How long COMPLETED/FAILED overlay stays before auto-removal (ms)
_AUTO_REMOVE_MS = 3000


def _build_overlay_js(state: OverlayState) -> str:
    """
    Returns JavaScript that injects (or updates) the SAM overlay.

    The overlay is:
    - A fixed-position <div> in a Shadow DOM root on document.body.
    - data-sam-agent-overlay="true" — excluded from DOMAnalyzer.
    - pointer-events: none — does NOT block user or automation clicks.
    - z-index: 2147483646 — above normal page content.
    """
    title, subtitle = _OVERLAY_CONTENT.get(state, ("SAM is working", ""))

    # Escape for JS string literals
    title_js    = title.replace('"', '\\"').replace("\n", "\\n")
    subtitle_js = subtitle.replace('"', '\\"').replace("\n", "\\n")
    state_val   = state.value

    return f"""
(function() {{
    const SAM_ATTR = 'data-sam-agent-overlay';
    const SHADOW_HOST_ID = '__sam_agent_overlay_host__';

    // Find or create the shadow host
    let host = document.getElementById(SHADOW_HOST_ID);
    let shadowRoot;

    if (!host) {{
        host = document.createElement('div');
        host.id = SHADOW_HOST_ID;
        host.setAttribute(SAM_ATTR, 'true');
        // Completely non-interactive: pointer-events none
        host.style.cssText = [
            'position:fixed',
            'top:14px',
            'right:14px',
            'z-index:2147483646',
            'pointer-events:none',
            'all:initial'
        ].join(';');
        document.body.appendChild(host);
        shadowRoot = host.attachShadow({{mode: 'closed'}});
        host._samShadow = shadowRoot;
    }} else {{
        shadowRoot = host._samShadow;
    }}

    // Build overlay HTML
    const title    = "{title_js}";
    const subtitle = "{subtitle_js}";
    const state    = "{state_val}";

    const bgColor = (state === 'COMPLETED')        ? '#1a7f4f' :
                    (state === 'FAILED')            ? '#7f1a1a' :
                    (state === 'WAITING_FOR_USER')  ? '#7f6000' :
                    (state === 'VERIFYING')         ? '#1a4a7f' :
                                                     '#1e2a3a';

    shadowRoot.innerHTML = `
        <style>
            :host {{ all: initial; }}
            #_sam_overlay {{
                font-family: system-ui, -apple-system, 'Segoe UI', sans-serif;
                background: ${{bgColor}};
                color: #f0f4f8;
                border-radius: 8px;
                padding: 10px 16px;
                box-shadow: 0 4px 16px rgba(0,0,0,0.45);
                min-width: 220px;
                max-width: 380px;
                pointer-events: none;
                user-select: none;
            }}
            #_sam_overlay_title {{
                font-size: 13px;
                font-weight: 600;
                margin-bottom: ${{subtitle ? '4px' : '0'}};
                letter-spacing: 0.01em;
            }}
            #_sam_overlay_sub {{
                font-size: 11px;
                opacity: 0.82;
                line-height: 1.4;
            }}
        </style>
        <div id="_sam_overlay" data-sam-agent-overlay="true">
            <div id="_sam_overlay_title">${{title}}</div>
            ${{subtitle ? `<div id="_sam_overlay_sub">${{subtitle}}</div>` : ''}}
        </div>
    `;
    return true;
}})();
"""


def _remove_overlay_js() -> str:
    """Returns JavaScript that removes the SAM overlay completely."""
    return """
(function() {
    const host = document.getElementById('__sam_agent_overlay_host__');
    if (host && host.parentNode) {
        host.parentNode.removeChild(host);
        return true;
    }
    return false;
})();
"""


# ---------------------------------------------------------------------------
# BrowserDOMOverlay — manages overlay lifecycle on a Playwright Page
# ---------------------------------------------------------------------------

class BrowserDOMOverlay:
    """
    Manages the SAM agent overlay on a single Playwright page.

    Lifecycle:
        overlay.attach(page)
        await overlay.set_state(OverlayState.ACTIVE)
        # ... automation ...
        await overlay.set_state(OverlayState.COMPLETED)
        await overlay.remove()

    Navigation handling:
        Call await overlay.on_navigation() after page.goto() or after
        detecting a new URL, to re-inject the overlay on the new document.
    """

    def __init__(self) -> None:
        self._page:          Optional[Any] = None
        self._current_state: Optional[OverlayState] = None

    def attach(self, page: Any) -> None:
        """Attaches this overlay manager to a Playwright page."""
        self._page = page

    def detach(self) -> None:
        """Detaches from the current page."""
        self._page = None
        self._current_state = None

    async def set_state(self, state: OverlayState) -> bool:
        """
        Injects or updates the overlay on the current page.
        Returns True on success.
        """
        if self._page is None:
            return False

        try:
            js = _build_overlay_js(state)
            await self._page.evaluate(js)
            self._current_state = state
            logger.info(f"[BROWSER_DOM] overlay={state.value}")

            # Auto-remove after a short delay for terminal states
            if state in (OverlayState.COMPLETED, OverlayState.FAILED):
                asyncio.ensure_future(self._auto_remove(_AUTO_REMOVE_MS))

            return True
        except Exception as exc:
            logger.debug(f"[BROWSER_DOM] Overlay injection warning: {exc}")
            return False

    async def remove(self) -> bool:
        """
        Explicitly removes the overlay from the page.
        Safe to call even if the page has navigated.
        """
        if self._page is None:
            return False
        try:
            await self._page.evaluate(_remove_overlay_js())
            self._current_state = OverlayState.REMOVED
            logger.info("[BROWSER_DOM] overlay=REMOVED")
            return True
        except Exception as exc:
            logger.debug(f"[BROWSER_DOM] Overlay removal warning: {exc}")
            return False

    async def on_navigation(self) -> bool:
        """
        Re-injects the overlay after page navigation.
        Called by BrowserAutomationSession after any page.goto() or detected URL change.
        """
        if self._current_state is None or self._current_state == OverlayState.REMOVED:
            return True
        # Re-inject with the same state on the new document
        return await self.set_state(self._current_state)

    async def _auto_remove(self, delay_ms: int) -> None:
        """Removes the overlay after delay_ms milliseconds."""
        await asyncio.sleep(delay_ms / 1000.0)
        await self.remove()

    @property
    def current_state(self) -> Optional[OverlayState]:
        return self._current_state


# ---------------------------------------------------------------------------
# Module-level singleton helper
# ---------------------------------------------------------------------------

_global_overlay: Optional[BrowserDOMOverlay] = None


def get_dom_overlay() -> BrowserDOMOverlay:
    """Returns the global BrowserDOMOverlay instance."""
    global _global_overlay
    if _global_overlay is None:
        _global_overlay = BrowserDOMOverlay()
    return _global_overlay


def highlight_rect_cdp(
    page: Any,
    rect: dict[str, Any],
    *,
    color: Optional[dict[str, Any]] = None,
    outline_color: Optional[dict[str, Any]] = None,
    hide_before_screenshot: bool = False,
) -> bool:
    """
    Out-of-DOM visual highlighting via Chromium DevTools Protocol ``Overlay.highlightRect``
    (zero page DOM mutation). Optionally hides highlight before clean capture.
    """
    if page is None or not isinstance(rect, dict):
        return False
    try:
        x = int(round(float(rect.get("x", 0))))
        y = int(round(float(rect.get("y", 0))))
        w = max(1, int(round(float(rect.get("width", rect.get("w", 1))))))
        h = max(1, int(round(float(rect.get("height", rect.get("h", 1))))))
        cdp = page.context.new_cdp_session(page)
        cdp.send("Overlay.enable")
        cdp.send(
            "Overlay.highlightRect",
            {
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "color": color or {"r": 255, "g": 115, "b": 0, "a": 0.25},
                "outlineColor": outline_color or {"r": 255, "g": 115, "b": 0, "a": 0.95},
            },
        )
        if hide_before_screenshot:
            cdp.send("Overlay.hideHighlight")
        return True
    except Exception as exc:
        logger.debug(f"[BROWSER_DOM] CDP Overlay.highlightRect unavailable: {exc}")
        return False


def hide_highlight_cdp(page: Any) -> bool:
    """Clears active CDP out-of-DOM highlights before screenshot capture or exit."""
    if page is None:
        return False
    try:
        cdp = page.context.new_cdp_session(page)
        cdp.send("Overlay.hideHighlight")
        return True
    except Exception:
        return False


__all__ = [
    "OverlayState",
    "BrowserDOMOverlay",
    "get_dom_overlay",
    "highlight_rect_cdp",
    "hide_highlight_cdp",
]
