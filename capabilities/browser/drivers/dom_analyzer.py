"""
Semantic DOM Analyzer for Generic Browser Automation.

Transforms live Playwright/CDP pages or raw HTML into compact, structured SemanticDOM representations.
Extracts interactive elements with stable runtime identifiers (e1, e2, ...).
Enforces security redaction for sensitive fields (passwords, tokens, cards).
Performs generic structured extraction (tables, repeated cards, key-value blocks).
"""

from __future__ import annotations

import re
import html
import html.parser
import time
import hashlib
import threading
from typing import Dict, List, Optional, Any, Tuple, Set

try:
    from bs4 import BeautifulSoup, Tag, NavigableString
    HAS_BS4 = True
except ImportError:
    HAS_BS4 = False
    BeautifulSoup = None
    Tag = None
    NavigableString = None

from logs.logger import logger
from contracts.browser import (
    SemanticElement,
    SemanticDOM,
    BrowserObservation,
)

SENSITIVE_PATTERNS = re.compile(
    r"(password|passwd|pwd|token|secret|cvv|cvc|credit_card|card_num|auth_code)",
    re.IGNORECASE
)

# SAM agent overlay attribute — elements bearing this attribute MUST be excluded
# from all interactive element extraction, accessibility candidates, and semantic matching.
# This prevents SAM from accidentally clicking/typing into its own overlay.
SAM_OVERLAY_ATTR = "data-sam-agent-overlay"


class BrowserEpochTracker:
    """
    SAM runtime-owned document & navigation epoch tracker (WP1).
    Does not trust page-controlled globals (such as mutable window.__sam_doc_id)
    as sole document identity authority.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Dict[str, Dict[str, Any]] = {}

    def record_observation(
        self,
        *,
        session_key: str,
        tab_id: str,
        url: str,
        page_doc_marker: str = "",
        nav_token: str = "",
    ) -> int:
        key = f"{session_key or 'default'}::{tab_id or 'tab_main'}"
        clean_url = (url or "").split("#", 1)[0]
        with self._lock:
            entry = self._state.get(key)
            if not entry:
                self._state[key] = {
                    "epoch": 1,
                    "url": clean_url,
                    "page_doc_marker": page_doc_marker,
                    "nav_token": nav_token,
                }
                return 1
            changed = (
                clean_url != entry.get("url")
                or (page_doc_marker and entry.get("page_doc_marker") and page_doc_marker != entry.get("page_doc_marker"))
                or (nav_token and entry.get("nav_token") and nav_token != entry.get("nav_token"))
            )
            if changed:
                entry["epoch"] = int(entry.get("epoch", 1)) + 1
                entry["url"] = clean_url
                if page_doc_marker:
                    entry["page_doc_marker"] = page_doc_marker
                if nav_token:
                    entry["nav_token"] = nav_token
            elif page_doc_marker and not entry.get("page_doc_marker"):
                entry["page_doc_marker"] = page_doc_marker
            return int(entry["epoch"])

    def bump_epoch(self, *, session_key: str, tab_id: str) -> int:
        key = f"{session_key or 'default'}::{tab_id or 'tab_main'}"
        with self._lock:
            entry = self._state.setdefault(key, {"epoch": 0, "url": "", "page_doc_marker": "", "nav_token": ""})
            entry["epoch"] = int(entry.get("epoch", 0)) + 1
            return int(entry["epoch"])

    def get_epoch(self, *, session_key: str, tab_id: str) -> int:
        key = f"{session_key or 'default'}::{tab_id or 'tab_main'}"
        with self._lock:
            return int((self._state.get(key) or {}).get("epoch", 0))


_epoch_tracker: Optional[BrowserEpochTracker] = None


def get_browser_epoch_tracker() -> BrowserEpochTracker:
    global _epoch_tracker
    if _epoch_tracker is None:
        _epoch_tracker = BrowserEpochTracker()
    return _epoch_tracker


def infer_widget_kind(
    *,
    tag: str,
    role: str,
    input_type: str = "",
    name: str = "",
    label: str = "",
    placeholder: str = "",
    selector: str = "",
    aria_autocomplete: str = "",
    aria_haspopup: str = "",
    aria_controls: str = "",
    list_attr: str = "",
    editable: bool = False,
) -> str:
    """Classifies form controls accurately without conflating native <select> and JS typeahead comboboxes."""
    t = (tag or "").lower().strip()
    r = (role or "").lower().strip()
    it = (input_type or "").lower().strip()
    hint_blob = f"{name} {label} {placeholder} {selector}".lower()

    if r == "option" or t == "option":
        return "option"
    if t == "select" and it not in ("checkbox", "radio"):
        return "native_select"
    if it == "checkbox" or r == "checkbox":
        return "checkbox"
    if it == "radio" or r == "radio":
        return "radio"
    if it in ("date", "datetime-local", "month", "week"):
        return "date_input"
    if any(k in hint_blob for k in ("calendar", "datepicker", "date-picker", "journey_date", "travel_date", "depart_date")) and (
        t in ("button", "div", "span") or r in ("button", "combobox") or not editable
    ):
        return "custom_calendar"
    if t in ("input", "textarea") and not editable and it not in ("button", "submit", "reset", "checkbox", "radio", "hidden", "date", "datetime-local", "month", "week"):
        return "clickable_trigger"
    if t in ("input", "textarea") and editable and (
        r == "combobox"
        or bool(aria_autocomplete)
        or bool(list_attr)
        or (aria_haspopup in ("listbox", "menu", "grid", "tree"))
    ):
        return "typeahead_combobox"
    if r == "combobox" or aria_haspopup in ("listbox", "menu") or r == "listbox":
        return "custom_listbox" if not (t in ("input", "textarea") and editable) else "typeahead_combobox"
    import re as _re_wk
    _TRIG_RE = _re_wk.compile(r"\b(?:from|origin|source|departure|leaving|to|destination|arrival|going|city|station|airport|travel_date|date of journey|journey date|depart|check-in|check-out|guests|passengers|travellers)\b")
    if not editable and t not in ("input", "select", "textarea", "a", "option") and (
        _TRIG_RE.search(hint_blob)
        and not any(s in hint_blob for s in ("search bus", "search train", "search flight", "search hotel", "search for today", "search for tomorrow", "submit", "continue search", "apply", "reset", "clear", "close"))
    ):
        return "clickable_trigger"
    if r == "link" or t == "a":
        return "link"
    if r in ("button", "submit", "menuitem", "tab") or (t == "button") or (t == "input" and it in ("button", "submit", "reset")):
        return "button"
    if t in ("input", "textarea") or r in ("textbox", "searchbox", "spinbutton") or editable:
        return "textbox"
    return r or t or "unknown"


def compute_element_fingerprint(el: SemanticElement) -> str:
    """Deterministic SHA-256 element identity fingerprint (never Python hash())."""
    basis = "|".join([
        el.tag or "",
        el.role or "",
        el.widget_kind or "",
        (el.name or el.label or el.text or "")[:80],
        el.input_type or "",
        str((el.attributes or {}).get("id") or ""),
        str((el.attributes or {}).get("name") or ""),
        el.parent_context or "",
        el.frame_id or "main",
        str(el.nth or 0),
        str(bool(getattr(el, "visible", True))),
    ])
    return hashlib.sha256(basis.encode("utf-8", errors="replace")).hexdigest()[:16]


def compute_page_fingerprint(
    *,
    url: str,
    title: str,
    doc_id: str,
    elements: List[SemanticElement],
    visible_text: str = "",
) -> str:
    """Deterministic SHA-256 page observation fingerprint (WP1)."""
    el_sigs = [
        f"{el.role}:{el.widget_kind}:{el.name[:24]}:{el.value[:20] if not el.is_sensitive else 'RED'}:{el.enabled}:{el.visible}:{el.selected}:{el.nth}"
        for el in elements[:120]
    ]
    norm_txt = re.sub(r"\s+", " ", (visible_text or "")[:240]).strip()
    basis = f"{url}|{title}|{doc_id}|{len(elements)}|{norm_txt}|" + ",".join(el_sigs)
    return hashlib.sha256(basis.encode("utf-8", errors="replace")).hexdigest()[:16]


def _assign_ordinals_and_widgets(elements: List[SemanticElement]) -> None:
    """Computes sibling_count & nth ordinal per (frame_id, role, normalized_label) BEFORE bounding."""
    buckets: Dict[Tuple[str, str, str], List[SemanticElement]] = {}
    for el in elements:
        if not el.widget_kind:
            attrs = el.attributes or {}
            el.widget_kind = infer_widget_kind(
                tag=el.tag,
                role=el.role,
                input_type=el.input_type,
                name=el.name,
                label=el.label,
                placeholder=el.placeholder,
                selector=el.selector,
                aria_autocomplete=str(attrs.get("aria-autocomplete") or ""),
                aria_haspopup=el.aria_haspopup or str(attrs.get("aria-haspopup") or ""),
                aria_controls=el.aria_controls or str(attrs.get("aria-controls") or ""),
                list_attr=str(attrs.get("list") or ""),
                editable=el.editable,
            )
        norm_name = re.sub(r"\s+", " ", (el.name or el.label or el.text or el.placeholder or "").strip().lower())
        key = (el.frame_id or "main", (el.role or el.tag or "generic").lower(), norm_name)
        buckets.setdefault(key, []).append(el)
    for group in buckets.values():
        count = len(group)
        for idx, item in enumerate(group):
            item.nth = idx
            item.sibling_count = count


def _associate_portal_option_owners(elements: List[SemanticElement]) -> None:
    """
    Associates dynamically rendered options / portal listboxes (including overlays appended
    to document.body outside originating <form>) back to their owning field via aria-controls,
    aria-owns, list attribute, listbox container ID, or single active aria-expanded trigger.
    """
    owner_by_box_id: Dict[str, SemanticElement] = {}
    expanded_owners: List[SemanticElement] = []
    for el in elements:
        attrs = el.attributes or {}
        for ref_attr in (el.aria_controls, el.aria_owns, attrs.get("aria-controls"), attrs.get("aria-owns"), attrs.get("list")):
            for box_id in re.split(r"[\s,]+", str(ref_attr or "").strip()):
                if box_id:
                    owner_by_box_id[box_id.lower()] = el
        if el.aria_expanded is True and (el.role or "").lower() != "option":
            expanded_owners.append(el)

    for el in elements:
        wkind = (el.widget_kind or "").lower()
        role_l = (el.role or "").lower()
        if wkind != "option" and role_l != "option":
            continue
        attrs = el.attributes or {}
        lb_id = str(attrs.get("data-sam-listbox-id") or "").strip().lower()
        pctx_l = str(el.parent_context or "").strip().lower()
        owner = owner_by_box_id.get(lb_id) or owner_by_box_id.get(pctx_l)
        if owner is None and len(expanded_owners) == 1:
            owner = expanded_owners[0]
        if owner is not None:
            el.portal_owner_id = owner.element_id
            owner_lbl = (owner.name or owner.label or owner.placeholder or owner.text or "").strip()[:45]
            if owner_lbl:
                cur_pctx = str(el.parent_context or "").strip()
                if not re.search(rf"(?<![a-z0-9]){re.escape(owner_lbl.lower())}(?![a-z0-9])", cur_pctx.lower()):
                    el.parent_context = f"{owner_lbl} | {cur_pctx}".strip(" |")[:60] if cur_pctx else owner_lbl[:60]


def select_relevant_elements(
    elements: List[SemanticElement],
    *,
    goal: str = "",
    variables: Optional[Dict[str, Any]] = None,
    max_elements: int = 100,
) -> Tuple[List[SemanticElement], int]:
    """
    Task-aware element bounding (WP1): avoids blindly truncating elements > max_elements in DOM order.
    Preserves newly surfaced options, form controls, goal-relevant matches, and primary actions
    while retaining relative document order.
    """
    if len(elements) <= max_elements:
        return list(elements), 0

    goal_tokens = {
        tok for tok in re.findall(r"[a-z0-9]{3,}", f"{goal} {' '.join(str(v) for v in (variables or {}).values())}".lower())
        if tok not in {"from", "with", "that", "this", "open", "click", "page", "chrome", "please", "find", "and", "the"}
    }

    scored: List[Tuple[int, int, SemanticElement]] = []
    for idx, el in enumerate(elements):
        score = 0
        is_vis_or_opt = bool(el.visible or el.tag == "option")
        if not is_vis_or_opt:
            score -= 120
        if el.is_new and is_vis_or_opt:
            score += 40
        if (el.widget_kind == "option" or el.role == "option") and is_vis_or_opt:
            score += 36
        if el.visible and el.enabled:
            score += 18
        if (el.editable or el.widget_kind in ("native_select", "typeahead_combobox", "custom_listbox", "date_input", "custom_calendar", "checkbox", "radio", "textbox")) and is_vis_or_opt:
            score += 16
        if el.parent_context and is_vis_or_opt:
            if any(k in el.parent_context.lower() for k in ("dialog", "modal", "listbox", "calendar", "form")):
                score += 15
        blob = f"{el.name} {el.label} {el.placeholder} {el.text} {el.parent_context} {el.selector}".lower()
        hits = sum(1 for tok in goal_tokens if tok in blob)
        score += min(30, hits * 10)
        if el.visible and el.role in ("button", "submit") and any(w in blob for w in ("search", "submit", "continue", "apply", "filter", "confirm", "next", "login", "sign in")):
            score += 16
        if el.visible and idx >= len(elements) - 8 and (el.role in ("button", "submit", "link") or el.editable):
            score += 8  # Preserve trailing/footer submit controls on long pages
        scored.append((score, -idx, el))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    chosen_ids = {id(item[2]) for item in scored[:max_elements]}
    bounded = [el for el in elements if id(el) in chosen_ids]
    return bounded, len(elements) - len(bounded)


def _extract_aria_outline_and_states(page: Any, max_chars: int = 4500) -> Tuple[str, str]:
    """
    Captures bounded Playwright 1.60.0 `aria_snapshot(mode='ai')` hierarchical tree
    and redacts sensitive literal tokens before returning.
    """
    if page is None or not hasattr(page, "aria_snapshot"):
        return "", ""
    try:
        from config.settings import is_playwright_aria_ref_enabled
        if is_playwright_aria_ref_enabled():
            # Do NOT call page.aria_snapshot outside the authoritative native ARIA observer
            return "", ""
    except ImportError:
        pass
    try:
        raw_yaml = page.aria_snapshot(mode="ai", timeout=2000) or ""
    except Exception:
        try:
            raw_yaml = page.aria_snapshot(timeout=2000) or ""
        except Exception:
            return "", ""
    if not raw_yaml:
        return "", ""
    redacted_lines: List[str] = []
    for line in str(raw_yaml).splitlines():
        # Strip Playwright's internal [ref=...] tags so models never confuse them with SAM's obs_N_eK IDs
        line = re.sub(r"\s*\[ref=[a-zA-Z0-9_]+\]", "", line)
        if SENSITIVE_PATTERNS.search(line):
            line = re.sub(r":\s*\"[^\"]+\"", ": \"[REDACTED]\"", line)
        redacted_lines.append(line[:220])
        if sum(len(x) + 1 for x in redacted_lines) >= max_chars:
            redacted_lines.append("  # ... [ARIA_OUTLINE_BOUNDED]")
            break
    bounded = "\n".join(redacted_lines)
    # Build ultra-compact outline keeping interactive / landmark / dialog / heading nodes
    compact_lines: List[str] = []
    for line in redacted_lines:
        stripped = line.lstrip(" -")
        if any(k in stripped.lower() for k in (
            "dialog", "alertdialog", "form", "region", "main", "navigation",
            "heading", "button", "textbox", "combobox", "listbox", "option",
            "checkbox", "radio", "link", "iframe", "searchbox", "tab",
        )):
            compact_lines.append(line)
        if sum(len(x) + 1 for x in compact_lines) >= 2400:
            compact_lines.append("  # ... [OUTLINE_BOUNDED]")
            break
    return bounded, "\n".join(compact_lines)

INTERACTIVE_TAGS = {"input", "button", "select", "textarea", "a"}
INTERACTIVE_ROLES = {
    "button", "textbox", "searchbox", "combobox", "link", "checkbox",
    "radio", "menuitem", "tab", "switch", "option"
}


class _StandardDOMParser(html.parser.HTMLParser):
    """Zero-dependency HTML parser fallback when bs4 is unavailable."""
    def __init__(self) -> None:
        super().__init__()
        self.elements: List[SemanticElement] = []
        self.title: str = ""
        self._in_title = False
        self._in_skip = False
        self._counter = 1

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag_l = tag.lower()
        if tag_l in ("script", "style", "noscript", "svg", "path", "meta", "link"):
            self._in_skip = True
            return
        if tag_l == "title":
            self._in_title = True
            return

        attr_dict = {k: v or "" for k, v in attrs}

        # Exclude SAM agent overlay elements from all processing
        if attr_dict.get(SAM_OVERLAY_ATTR):
            return

        role = attr_dict.get("role", "").lower()
        input_type = attr_dict.get("type", "").lower() if tag_l == "input" else ""
        is_interactive = (
            tag_l in INTERACTIVE_TAGS
            or role in INTERACTIVE_ROLES
            or attr_dict.get("onclick") is not None
            or attr_dict.get("tabindex") in ("0", 0)
        )
        if is_interactive:
            el_id_attr = attr_dict.get("id", "")
            name_attr = attr_dict.get("name", "")
            placeholder = attr_dict.get("placeholder", "").strip()
            aria_label = attr_dict.get("aria-label", "").strip()
            inferred_role = role or ("button" if tag_l == "button" else ("textbox" if tag_l == "input" else tag_l))
            sel = f"#{el_id_attr}" if el_id_attr else (f"[name='{name_attr}']" if name_attr else tag_l)
            is_sens = bool(SENSITIVE_PATTERNS.search(f"{el_id_attr} {name_attr} {placeholder}"))
            val = "[REDACTED]" if is_sens else attr_dict.get("value", "")
            el = SemanticElement(
                element_id=f"e{self._counter}",
                tag=tag_l,
                role=inferred_role,
                name=aria_label or placeholder or name_attr or el_id_attr,
                label="",
                placeholder=placeholder,
                text="",
                value=val,
                selector=sel,
                attributes=attr_dict,
                is_sensitive=is_sens,
            )
            self._counter += 1
            self.elements.append(el)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in ("script", "style", "noscript", "svg", "path", "meta", "link"):
            self._in_skip = False
        elif tag_l == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_skip:
            return
        if self._in_title:
            self.title += data


class DOMAnalyzer:
    """
    Parses live web content or HTML into a clean, compact SemanticDOM.
    Assigns sequential runtime IDs (e1, e2, ...) to interactive and salient elements.
    """

    def __init__(self) -> None:
        self._element_counter = 0

    def analyze(self, html_content: str, url: str = "", title: str = "") -> SemanticDOM:
        """
        Parses HTML and builds a compact SemanticDOM with redaction and element resolution.
        """
        if not html_content:
            return SemanticDOM(url=url, title=title, elements=[], raw_summary="Empty page")

        if not HAS_BS4:
            parser = _StandardDOMParser()
            try:
                parser.feed(html_content)
            except Exception as pe:
                logger.warning(f"[DOMAnalyzer] Standard parser warning: {pe}")
            page_title = title or parser.title.strip()
            return SemanticDOM(
                url=url,
                title=page_title,
                elements=parser.elements,
                raw_summary=f"Page with title '{page_title}' containing {len(parser.elements)} interactive elements.",
            )

        soup = BeautifulSoup(html_content, "html.parser")

        # Strip scripts, styles, iframes, and trackers that clutter DOM
        for tag in soup(["script", "style", "noscript", "svg", "path", "meta", "link"]):
            tag.decompose()

        page_title = title
        if not page_title and soup.title:
            page_title = soup.title.get_text(strip=True)

        semantic_elements: List[SemanticElement] = []
        counter = 1

        # Map labels to input IDs for fast label association
        label_map: Dict[str, str] = {}
        for lbl in soup.find_all("label"):
            for_attr = lbl.get("for")
            lbl_text = lbl.get_text(strip=True)
            if for_attr and lbl_text:
                label_map[for_attr] = lbl_text

        # Find all interactive elements and relevant containers
        for tag in soup.find_all(True):
            if not isinstance(tag, Tag):
                continue

            # Exclude SAM agent overlay elements from all processing
            # (data-sam-agent-overlay="true" marks the overlay host and its children)
            if tag.get(SAM_OVERLAY_ATTR):
                continue
            # Also skip elements whose ancestor has the overlay attribute
            if any(parent.get(SAM_OVERLAY_ATTR) for parent in tag.parents if hasattr(parent, 'get')):
                continue

            tag_name = tag.name.lower()
            role = tag.get("role", "").lower()
            is_heading = tag_name in ("h1", "h2", "h3", "h4", "h5", "h6") and bool(tag.get_text(strip=True))
            is_card = any("card" in c or "result" in c for c in tag.get("class", [])) and tag_name in ("div", "article", "section")

            is_interactive = (
                tag_name in INTERACTIVE_TAGS
                or role in INTERACTIVE_ROLES
                or is_card
                or tag.get("onclick") is not None
                or tag.get("tabindex") in ("0", 0)
                or (tag_name == "div" and "button" in tag.get("class", []))
            )

            if not is_interactive:
                continue

            # Determine element attributes
            el_id_attr = tag.get("id", "")
            name_attr = tag.get("name", "")
            input_type = tag.get("type", "").lower() if tag_name == "input" else ""
            placeholder = tag.get("placeholder", "").strip()
            aria_label = tag.get("aria-label", "").strip()
            text_content = tag.get_text(strip=True)

            # Determine associated label
            associated_label = ""
            if el_id_attr and el_id_attr in label_map:
                associated_label = label_map[el_id_attr]
            elif tag.find_parent("label"):
                parent_lbl = tag.find_parent("label")
                associated_label = parent_lbl.get_text(strip=True)

            # Accessible name resolution
            accessible_name = aria_label or associated_label or text_content or placeholder or name_attr

            # Truncate overly long text
            if len(text_content) > 100:
                text_content = text_content[:97] + "..."

            # Role resolution
            inferred_role = role
            if not inferred_role:
                if tag_name == "button" or (tag_name == "input" and input_type in ("button", "submit", "reset")):
                    inferred_role = "button"
                elif tag_name == "input":
                    if input_type in ("text", "search", "email", "url", "tel", "number", ""):
                        inferred_role = "textbox"
                    elif input_type in ("checkbox", "radio"):
                        inferred_role = input_type
                    elif input_type == "password":
                        inferred_role = "textbox"
                elif tag_name == "textarea":
                    inferred_role = "textbox"
                elif tag_name == "select":
                    inferred_role = "combobox"
                elif tag_name == "a":
                    inferred_role = "link"
                else:
                    inferred_role = "generic"

            # Check sensitivity
            is_sensitive = (
                input_type == "password"
                or bool(SENSITIVE_PATTERNS.search(el_id_attr))
                or bool(SENSITIVE_PATTERNS.search(name_attr))
                or bool(SENSITIVE_PATTERNS.search(placeholder))
                or bool(SENSITIVE_PATTERNS.search(associated_label))
            )

            # Extract value
            val = tag.get("value", "")
            if is_sensitive:
                val = "[REDACTED]"

            # Build unique selector
            selector = self._generate_selector(tag)

            # Enabled & editability state
            disabled = tag.has_attr("disabled") or tag.get("aria-disabled") == "true"
            readonly = tag.has_attr("readonly") or tag.get("aria-readonly") == "true"
            hidden_attr = tag.has_attr("hidden") or tag.get("aria-hidden") == "true" or input_type == "hidden"
            style_str = str(tag.get("style", "") or "").lower()
            is_visible = not (hidden_attr or "display:none" in style_str.replace(" ", "") or "visibility:hidden" in style_str.replace(" ", ""))
            is_editable = (
                not disabled
                and not readonly
                and (
                    (tag_name == "input" and input_type not in ("button", "submit", "reset", "checkbox", "radio", "hidden"))
                    or tag_name in ("textarea", "select")
                    or tag.get("contenteditable") in ("", "true", "plaintext-only")
                )
            )
            selected = tag.has_attr("checked") or tag.has_attr("selected") or tag.get("aria-selected") == "true"
            parent_form = tag.find_parent("form")
            form_id = (parent_form.get("id") or parent_form.get("name") or "") if parent_form else str(tag.get("form") or "")
            parent_ctx_tag = tag.find_parent(["dialog", "section", "fieldset", "tr", "form"])
            if not parent_ctx_tag:
                parent_ctx_tag = tag.find_parent(lambda p: isinstance(p, Tag) and (p.get("role") in ("dialog", "listbox", "group", "region") or any(k in " ".join(p.get("class", [])).lower() for k in ("card", "section", "panel", "modal", "group", "form", "suggest", "autocomplete", "dropdown"))))
            parent_ctx = ""
            if parent_ctx_tag:
                h_tag = parent_ctx_tag.find(["h1", "h2", "h3", "h4", "legend"])
                h_txt = h_tag.get_text(" ", strip=True)[:50] if h_tag else ""
                parent_ctx = (
                    parent_ctx_tag.get("aria-label")
                    or h_txt
                    or parent_ctx_tag.get("id")
                    or parent_ctx_tag.get("role")
                    or parent_ctx_tag.name
                    or ""
                ).strip()[:60]
            opt_labels: List[str] = []
            if tag_name == "select":
                opt_labels = [o.get_text(" ", strip=True)[:60] for o in tag.find_all("option") if o.get_text(" ", strip=True)][:25]
            aria_ac = str(tag.get("aria-autocomplete") or "")
            aria_hp = str(tag.get("aria-haspopup") or "")
            aria_ctrl = str(tag.get("aria-controls") or "")
            aria_ow = str(tag.get("aria-owns") or "")
            aria_exp_raw = tag.get("aria-expanded")
            aria_exp = True if aria_exp_raw == "true" else (False if aria_exp_raw == "false" else None)
            parent_lb = tag.find_parent(lambda p: isinstance(p, Tag) and (p.get("role") in ("listbox", "menu", "dialog") or p.name == "datalist" or any(k in " ".join(p.get("class", [])).lower() for k in ("suggest", "autocomplete", "dropdown"))))
            lb_id_val = str(parent_lb.get("id") or "") if parent_lb else ""
            if (not inferred_role or inferred_role == "generic") and parent_lb and (parent_lb.get("role") == "listbox" or parent_lb.name == "datalist" or any(k in " ".join(parent_lb.get("class", [])).lower() for k in ("suggest", "autocomplete", "dropdown"))):
                if tag_name in ("div", "li", "span", "button", "option") and not tag.find(["input", "select", "textarea", "button", "a"]):
                    inferred_role = "option"
            w_kind = infer_widget_kind(
                tag=tag_name,
                role=inferred_role,
                input_type=input_type,
                name=accessible_name,
                label=associated_label,
                placeholder=placeholder,
                selector=selector,
                aria_autocomplete=aria_ac,
                aria_haspopup=aria_hp,
                aria_controls=aria_ctrl or aria_ow,
                list_attr=str(tag.get("list") or ""),
                editable=is_editable,
            )

            elem_attrs = {
                k: str(v) for k, v in tag.attrs.items()
                if k in ("id", "name", "aria-label", "class", "placeholder", "title", "role", "aria-autocomplete", "aria-haspopup", "aria-controls", "aria-owns", "aria-expanded", "data-testid", "list")
            }
            if lb_id_val:
                elem_attrs["data-sam-listbox-id"] = lb_id_val

            elem = SemanticElement(
                element_id=f"e{counter}",
                tag=tag_name,
                role=inferred_role,
                name=accessible_name,
                label=associated_label,
                placeholder=placeholder,
                text=text_content,
                input_type=input_type,
                value=val,
                enabled=not disabled,
                selected=selected,
                visible=is_visible,
                editable=is_editable,
                href=tag.get("href") if tag_name == "a" else None,
                selector=selector,
                attributes=elem_attrs,
                is_sensitive=is_sensitive,
                parent_context=parent_ctx,
                form_id=form_id,
                widget_kind=w_kind,
                options=opt_labels,
                aria_expanded=aria_exp,
                aria_controls=aria_ctrl,
                aria_owns=aria_ow,
                aria_haspopup=aria_hp,
                aria_autocomplete=aria_ac,
            )

            semantic_elements.append(elem)
            counter += 1

        _assign_ordinals_and_widgets(semantic_elements)

        summary = f"Page with title '{page_title}' containing {len(semantic_elements)} interactive elements."

        return SemanticDOM(
            url=url,
            title=page_title,
            elements=semantic_elements,
            raw_summary=summary,
            timestamp=time.time(),
        )

    def extract_structured_data(self, html_content: str) -> Dict[str, Any]:
        """
        Generic structured data extractor.
        Identifies:
        1. HTML tables -> List[Dict[str, str]]
        2. Repeated card/list containers -> List[Dict[str, Any]]
        3. Key-value definition lists / summary stats
        """
        if not html_content:
            return {"tables": [], "records": [], "key_values": {}}

        soup = BeautifulSoup(html_content, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()

        result: Dict[str, Any] = {
            "tables": [],
            "records": [],
            "key_values": {},
        }

        # 1. Extract HTML tables
        for table in soup.find_all("table"):
            headers = [th.get_text(strip=True) for th in table.find_all("th")]
            rows = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(strip=True) for td in tr.find_all("td")]
                if cells:
                    if headers and len(cells) == len(headers):
                        rows.append(dict(zip(headers, cells)))
                    else:
                        rows.append({f"col_{i}": c for i, c in enumerate(cells)})
            if rows:
                result["tables"].append(rows)

        # 2. Extract repeated result cards / listings
        candidates: List[Tag] = []
        for parent in soup.find_all(["ul", "ol", "div", "section", "main", "body"]):
            children = [c for c in parent.find_all(recursive=False) if isinstance(c, Tag) and len(c.get_text(strip=True)) > 10]
            if len(children) >= 2 and all(c.name in ("li", "div", "article", "section") for c in children[:2]):
                candidates.append(parent)

        # Sort candidate containers by child count and class specificity
        candidates.sort(key=lambda t: (len(t.find_all(recursive=False)), len(list(t.parents))), reverse=True)

        records: List[Dict[str, Any]] = []

        # Helper to parse a card element
        def _parse_card(card_tag: Tag) -> Optional[Dict[str, Any]]:
            r: Dict[str, Any] = {}
            headings = [h.get_text(strip=True) for h in card_tag.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"]) if h.get_text(strip=True)]
            if headings:
                r["title"] = headings[0]
                if len(headings) > 1:
                    r["subtitle"] = headings[1]
            else:
                lines = [ln.strip() for ln in card_tag.get_text("\n", strip=True).splitlines() if ln.strip()]
                if lines:
                    r["title"] = lines[0]

            full_text = card_tag.get_text(" ", strip=True)
            prices = re.findall(r"(?:₹|\$|€|£|INR|USD)\s*[\d,]+(?:\.\d+)?", full_text)
            if prices:
                r["price"] = prices[0]

            times = re.findall(r"\b\d{1,2}:\d{2}(?:\s*(?:AM|PM|am|pm))?\b", full_text)
            if times:
                r["times"] = times

            a_tag = card_tag.find("a", href=True)
            if a_tag:
                r["url"] = a_tag["href"]

            r["raw_text"] = full_text[:200]
            return r if ("title" in r or "price" in r or "times" in r) else None

        for container in candidates:
            container_records: List[Dict[str, Any]] = []
            for child in container.find_all(recursive=False):
                if isinstance(child, Tag):
                    parsed = _parse_card(child)
                    if parsed:
                        container_records.append(parsed)
            if container_records:
                records.extend(container_records)
                break

        # Fallback to direct elements with card/result-like classes if no container matched
        if not records:
            for el in soup.find_all(lambda t: isinstance(t, Tag) and any("card" in c or "result" in c for c in t.get("class", []))):
                parsed = _parse_card(el)
                if parsed:
                    records.append(parsed)

        if records:
            # Deduplicate by title/text
            seen = set()
            unique_records = []
            for r in records:
                key = r.get("title") or r.get("raw_text")
                if key not in seen:
                    seen.add(key)
                    unique_records.append(r)
            result["records"] = unique_records

        # 3. Extract definition lists / key-values
        for dl in soup.find_all("dl"):
            dts = [dt.get_text(strip=True) for dt in dl.find_all("dt")]
            dds = [dd.get_text(strip=True) for dd in dl.find_all("dd")]
            if len(dts) == len(dds):
                result["key_values"].update(dict(zip(dts, dds)))

        return result

    def _generate_selector(self, tag: Tag) -> str:
        """Generates a stable CSS selector for the given element."""
        if tag.get("id"):
            clean_id = tag["id"].strip().replace(":", "\\:").replace(".", "\\.")
            return f"#{clean_id}"

        parts = [tag.name]
        if tag.get("name"):
            parts.append(f"[name='{tag['name']}']")
        elif tag.get("type"):
            parts.append(f"[type='{tag['type']}']")

        classes = tag.get("class", [])
        if classes and isinstance(classes, list):
            valid_classes = [c for c in classes if not c.isdigit() and len(c) < 30]
            if valid_classes:
                parts.append("." + ".".join(valid_classes[:2]))

        return "".join(parts)

    def analyze_observation(
        self,
        html_content: str,
        url: str = "",
        title: str = "",
        obs_id: Optional[str] = None,
        *,
        browser_session_id: str = "",
        context_id: str = "",
        tab_id: str = "",
        document_id: str = "",
        max_elements: int = 100,
        max_text_chars: int = 1600,
        goal: str = "",
        variables: Optional[Dict[str, Any]] = None,
        document_epoch: int = 0,
        previous_fingerprints: Optional[Set[str]] = None,
    ) -> BrowserObservation:
        """
        Parses live web content into a compact, semantic BrowserObservation.
        Infers page_type, extracts forms, selected values, dialogs, errors, and stable fingerprint.
        Optionally scopes interactive elements with an authoritative obs_id.
        """
        dom = self.analyze(html_content, url=url, title=title)
        soup = BeautifulSoup(html_content, "html.parser") if html_content else None

        body_text = soup.get_text(" ", strip=True) if soup else ""
        body_text_lower = body_text.lower()
        title_lower = dom.title.lower()
        url_lower = dom.url.lower()

        # 1. Auth/Login detection
        is_auth = (
            any(w in title_lower or w in url_lower for w in ("login", "signin", "sign-in", "auth"))
            or any(el.is_sensitive or el.input_type == "password" for el in dom.elements)
        )

        # 2. Confirmation detection
        is_confirmation = (
            any(w in body_text_lower or w in title_lower for w in (
                "booking confirmed", "ticket confirmed", "booking successful",
                "payment successful", "congratulations, your ticket", "booking id",
                "pnr number", "pnr:", "reservation confirmed"
            ))
        )

        # 3. Payment detection
        is_payment = (
            not is_confirmation and (
                any(w in url_lower for w in ("payment", "checkout", "pay"))
                or any(w in body_text_lower for w in (
                    "enter upi", "credit card", "debit card", "cvv", "pay now",
                    "proceed to pay", "payment options", "net banking", "order summary"
                ))
            )
        )

        # 4. Review page detection
        is_review = (
            not is_confirmation and not is_payment and (
                any(w in body_text_lower or w in title_lower for w in (
                    "review booking", "booking review", "traveller details summary",
                    "fare summary", "itinerary review", "trip summary"
                ))
                or any("pay" in el.text.lower() or "proceed to payment" in el.text.lower() for el in dom.elements if el.role in ("button", "link"))
            )
        )

        # 5. Search results detection (avoid misclassifying open autocomplete/calendar dialogs on a search form as results)
        structured = self.extract_structured_data(html_content) if html_content else {}
        records = structured.get("records", [])
        tables = structured.get("tables", [])
        has_search_inputs = any(
            any(w in (el.name.lower() + " " + el.label.lower() + " " + el.placeholder.lower()) for w in ("from", "source", "origin", "to", "destination", "date", "depart"))
            for el in dom.elements if el.role in ("textbox", "combobox", "searchbox") or el.tag == "input"
        )
        has_open_ac_or_dlg = any(
            el.role in ("option", "listbox", "dialog", "gridcell") or getattr(el, "widget_kind", "") == "option"
            for el in dom.elements
        )
        explicit_results_hint = (
            any(w in url_lower for w in ("/results", "/search?", "view=results"))
            or any(w in body_text_lower for w in ("available buses", "buses found", "search results"))
        )
        is_search_results = (
            (bool(records or tables) or explicit_results_hint)
            and not (has_search_inputs and has_open_ac_or_dlg and not explicit_results_hint)
            and not is_review and not is_payment and not is_confirmation
        )

        # 6. Search form detection
        is_search = has_search_inputs and not is_search_results and not is_review and not is_payment

        # 7. Details form detection
        is_details = (
            not is_search and not is_search_results and not is_review and not is_payment and not is_confirmation and (
                any(any(w in (el.name.lower() + " " + el.label.lower() + " " + el.placeholder.lower()) for w in (
                    "passenger", "traveller", "full name", "first name", "gender", "age", "mobile", "phone", "email"
                )) for el in dom.elements if el.tag in ("input", "select") or el.role in ("textbox", "combobox"))
            )
        )

        page_type = "generic"
        if is_confirmation:
            page_type = "confirmation"
        elif is_payment:
            page_type = "payment"
        elif is_review:
            page_type = "review"
        elif is_details:
            page_type = "details_form"
        elif is_search_results:
            page_type = "search_results"
        elif is_search:
            page_type = "search"
        elif is_auth:
            page_type = "auth"

        # Forms extraction
        forms: List[Dict[str, Any]] = []
        if soup:
            for form_tag in soup.find_all("form"):
                inputs = []
                for inp in form_tag.find_all(["input", "select", "textarea"]):
                    inp_name = inp.get("name", "")
                    inp_id = inp.get("id", "")
                    is_sens = bool(SENSITIVE_PATTERNS.search(inp_name + " " + inp_id))
                    inputs.append({
                        "name": inp_name,
                        "type": inp.get("type", ""),
                        "id": inp_id,
                        "value": "[REDACTED]" if is_sens else inp.get("value", ""),
                    })
                forms.append({"action": form_tag.get("action", ""), "inputs": inputs})

        # Selected values
        selected_values: Dict[str, Any] = {}
        for el in dom.elements:
            if el.selected or (el.attributes.get("checked") is not None):
                selected_values[el.element_id] = el.name or el.label or el.value or el.text

        # Dialogs / popups
        dialogs: List[Dict[str, Any]] = []
        if soup:
            for dlg in soup.find_all(["dialog", lambda t: isinstance(t, Tag) and t.get("role") == "dialog"]):
                dialogs.append({
                    "text": dlg.get_text(" ", strip=True)[:200],
                    "id": dlg.get("id", ""),
                })

        # Errors / alerts
        errors: List[str] = []
        if soup:
            for alert in soup.find_all(lambda t: isinstance(t, Tag) and (any("error" in c or "alert" in c for c in t.get("class", [])) or t.get("role") == "alert")):
                err_txt = alert.get_text(" ", strip=True)
                if err_txt and len(err_txt) < 300:
                    errors.append(err_txt)

        # Stable SHA-256 identity + task-relevant bounding (WP1)
        resolved_doc_id = document_id or f"doc_{document_epoch}_{hashlib.sha256((url + '|' + title).encode('utf-8')).hexdigest()[:8]}"

        all_elements = list(dom.elements)
        _assign_ordinals_and_widgets(all_elements)
        _associate_portal_option_owners(all_elements)
        new_ids: List[str] = []
        if previous_fingerprints is not None:
            for el in all_elements:
                if compute_element_fingerprint(el) not in previous_fingerprints:
                    el.is_new = True
        bounded_elements, truncated_count = select_relevant_elements(
            all_elements,
            goal=goal,
            variables=variables,
            max_elements=max_elements,
        )

        # Prefix elements with obs_id if provided & bind document/observation identity
        fingerprint = compute_page_fingerprint(
            url=dom.url,
            title=dom.title,
            doc_id=resolved_doc_id,
            elements=bounded_elements,
            visible_text=body_text,
        )
        page_id = f"{page_type}_{fingerprint[:8]}"
        resolved_obs_id = obs_id or f"obs_{fingerprint[:8]}"
        for el in bounded_elements:
            if obs_id and not el.element_id.startswith(f"{obs_id}_"):
                el.element_id = f"{obs_id}_{el.element_id}"
            if obs_id and getattr(el, "portal_owner_id", "") and not str(el.portal_owner_id).startswith(f"{obs_id}_"):
                el.portal_owner_id = f"{obs_id}_{el.portal_owner_id}"
            el.document_id = el.document_id or resolved_doc_id
            el.document_epoch = document_epoch
            el.observation_id = resolved_obs_id
            if el.is_new:
                new_ids.append(el.element_id)

        dom.elements = bounded_elements

        return BrowserObservation(
            observation_id=resolved_obs_id,
            browser_session_id=browser_session_id,
            context_id=context_id,
            tab_id=tab_id,
            document_id=resolved_doc_id,
            document_epoch=document_epoch,
            url=dom.url,
            title=dom.title,
            page_identity=page_id,
            page_type=page_type,
            visible_text_summary=body_text[:max_text_chars] if body_text else dom.raw_summary[:max_text_chars],
            interactive_elements=bounded_elements,
            forms=forms,
            selected_values=selected_values,
            dialogs=dialogs,
            errors=errors,
            loading_state="complete" if html_content else "idle",
            navigation_state="stable",
            truncated_elements_count=truncated_count,
            new_element_ids=new_ids,
            untrusted_content_notice="UNTRUSTED_WEBPAGE_DATA",
            fingerprint=fingerprint,
            timestamp=time.time(),
            semantic_dom=dom,
        )

    def observe_live_page(
        self,
        page: Any,
        *,
        obs_id: Optional[str] = None,
        browser_session_id: str = "",
        context_id: str = "",
        tab_id: str = "",
        max_elements: int = 100,
        max_text_chars: int = 2000,
        goal: str = "",
        variables: Optional[Dict[str, Any]] = None,
        previous_fingerprints: Optional[Set[str]] = None,
    ) -> BrowserObservation:
        """
        Live Playwright ARIA Snapshot + DOM + Shadow DOM + Recursive Iframe observation (Phase 16R-E1 / P1-A).
        When SAM_USE_PLAYWRIGHT_ARIA_REF=1, delegates to the isolated Playwright 1.60.0 native ARIA adapter.
        """
        try:
            from config.settings import is_playwright_aria_ref_enabled
            if is_playwright_aria_ref_enabled():
                from capabilities.browser.drivers.playwright_aria_adapter import observe_with_native_aria
                return observe_with_native_aria(
                    page,
                    analyzer=self,
                    obs_id=obs_id,
                    browser_session_id=browser_session_id,
                    context_id=context_id,
                    tab_id=tab_id,
                    max_elements=max_elements,
                    max_text_chars=max_text_chars,
                    goal=goal,
                    variables=variables,
                    previous_fingerprints=previous_fingerprints,
                )
        except Exception as aria_err:
            logger.warning(f"[DOMAnalyzer] Native ARIA adapter fallback to legacy observer: {aria_err}")
        url = ""
        title = ""
        try:
            url = page.url or ""
        except Exception:
            url = ""
        try:
            title = page.title() or ""
        except Exception:
            title = ""

        js_collector = r"""(maxRawEls) => {
            if (!window.__sam_doc_id) {
                window.__sam_doc_id = 'doc_' + Math.random().toString(16).slice(2, 12);
            }
            const docId = window.__sam_doc_id;
            const readyState = document.readyState || 'complete';
            const interactiveTags = new Set(['INPUT','BUTTON','SELECT','TEXTAREA','A','OPTION']);
            const interactiveRoles = new Set([
                'button','textbox','searchbox','combobox','listbox','link','checkbox',
                'radio','menuitem','tab','switch','option','gridcell'
            ]);
            const out = [];
            const dialogs = [];
            const forms = [];
            let shadowCount = 0;

            function isOverlay(el) {
                let cur = el;
                while (cur && cur.nodeType === 1) {
                    if (cur.hasAttribute && cur.hasAttribute('data-sam-agent-overlay')) return true;
                    cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
                }
                return false;
            }

            function isVisible(el) {
                if (!el || el.nodeType !== 1) return false;
                if (el.hasAttribute('hidden') || el.getAttribute('aria-hidden') === 'true') return false;
                const st = window.getComputedStyle(el);
                if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) return false;
                if (el.tagName === 'OPTION') return true;
                const r = el.getBoundingClientRect();
                return (r.width > 0 && r.height > 0);
            }

            function buildSelector(el) {
                if (el.id) return '#' + CSS.escape(el.id);
                const tag = el.tagName.toLowerCase();
                const testid = el.getAttribute('data-testid');
                if (testid) return tag + "[data-testid='" + testid.replace(/'/g, "\\'") + "']";
                const name = el.getAttribute('name');
                if (name) return tag + "[name='" + name.replace(/'/g, "\\'") + "']";
                const aria = el.getAttribute('aria-label');
                if (aria) return tag + "[aria-label='" + aria.replace(/'/g, "\\'") + "']";
                if (tag === 'a') {
                    const href = el.getAttribute('href');
                    if (href && href.length < 140 && !href.includes("'") && !href.includes('\n')) {
                        const aSel = "a[href='" + href + "']";
                        try {
                            if (document.querySelectorAll(aSel).length === 1) return aSel;
                        } catch (e) {}
                    }
                    const ttl = el.getAttribute('title');
                    if (ttl && ttl.length < 100 && !ttl.includes("'") && !ttl.includes('\n')) {
                        const tSel = "a[title='" + ttl + "']";
                        try {
                            if (document.querySelectorAll(tSel).length === 1) return tSel;
                        } catch (e) {}
                    }
                }
                const cls = Array.from(el.classList || []).filter(c => c.length < 28 && !/^\d+$/.test(c)).slice(0, 2);
                const base = cls.length ? (tag + '.' + cls.join('.')) : tag;
                if (el.parentElement) {
                    const same = Array.from(el.parentElement.children).filter(c => c.tagName === el.tagName);
                    if (same.length > 1) {
                        const idx = same.indexOf(el) + 1;
                        return base + ':nth-of-type(' + idx + ')';
                    }
                }
                return base;
            }

            function getLabel(el) {
                const aria = (el.getAttribute('aria-label') || '').trim();
                if (aria) return aria;
                const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
                if (labelledBy) {
                    const parts = labelledBy.split(/\s+/).map(id => {
                        const ref = document.getElementById(id);
                        return ref ? (ref.innerText || ref.textContent || '').trim() : '';
                    }).filter(Boolean);
                    if (parts.length) return parts.join(' ');
                }
                if (el.id) {
                    const lbl = document.querySelector("label[for='" + CSS.escape(el.id) + "']");
                    if (lbl) return (lbl.innerText || lbl.textContent || '').trim();
                }
                const parentLbl = el.closest && el.closest('label');
                if (parentLbl) return (parentLbl.innerText || parentLbl.textContent || '').trim();
                return '';
            }

            function getParentContext(el) {
                let cur = el.parentElement;
                let hops = 0;
                while (cur && cur.nodeType === 1 && hops < 8) {
                    const t = cur.tagName.toLowerCase();
                    const r = (cur.getAttribute('role') || '').toLowerCase();
                    const cls = (cur.className && typeof cur.className === 'string') ? cur.className.toLowerCase() : '';
                    if (
                        t === 'dialog' || t === 'fieldset' || t === 'section' || t === 'form' || t === 'tr' || t === 'article'
                        || r === 'dialog' || r === 'alertdialog' || r === 'listbox' || r === 'group' || r === 'region' || r === 'tabpanel' || r === 'search'
                        || cls.includes('card') || cls.includes('modal') || cls.includes('section') || cls.includes('panel') || cls.includes('calendar') || cls.includes('dropdown') || cls.includes('suggest') || cls.includes('search') || cls.includes('form')
                    ) {
                        const al = (cur.getAttribute('aria-label') || '').trim();
                        if (al) return al.slice(0, 60);
                        const h = cur.querySelector && cur.querySelector(':scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > legend, :scope > .card-title, :scope > .section-title, :scope > header');
                        if (h) {
                            const ht = (h.innerText || h.textContent || '').replace(/\s+/g, ' ').trim();
                            if (ht) return ht.slice(0, 60);
                        }
                        if (cur.id) return cur.id.slice(0, 60);
                        if (r) return r;
                        return t;
                    }
                    cur = cur.parentElement;
                    hops += 1;
                }
                return '';
            }

            function collectOptions(el, tag, ariaControls, ariaOwns) {
                const opts = [];
                if (tag === 'select' && el.options) {
                    for (const o of el.options) {
                        const t = (o.text || o.label || o.value || '').trim();
                        if (t) opts.push(t.slice(0, 60));
                        if (opts.length >= 25) break;
                    }
                } else {
                    const ids = String((ariaControls || '') + ' ' + (ariaOwns || '')).trim().split(/\s+/).filter(Boolean);
                    for (const cid of ids) {
                        const box = document.getElementById(cid);
                        if (box && isVisible(box)) {
                            for (const o of box.querySelectorAll("[role='option'], li, option")) {
                                const t = (o.innerText || o.textContent || '').trim();
                                if (t) opts.push(t.slice(0, 60));
                                if (opts.length >= 25) break;
                            }
                        }
                    }
                }
                return opts;
            }

            function walk(root, inShadow) {
                if (!root) return;
                const nodes = root.querySelectorAll ? root.querySelectorAll('*') : [];
                for (const el of nodes) {
                    if (isOverlay(el)) continue;
                    const tag = el.tagName.toLowerCase();
                    if (tag === 'dialog' || el.getAttribute('role') === 'dialog' || el.getAttribute('role') === 'alertdialog' || el.getAttribute('aria-modal') === 'true') {
                        const openAttr = (tag === 'dialog') ? Boolean(el.open) : isVisible(el);
                        if (openAttr) {
                            dialogs.push({id: el.id || '', role: el.getAttribute('role') || tag, text: (el.innerText || el.textContent || '').trim().slice(0, 200), open: true});
                        }
                    }
                    if (tag === 'form') {
                        const fInputs = [];
                        for (const inp of el.querySelectorAll('input,select,textarea')) {
                            fInputs.push({name: inp.getAttribute('name') || '', id: inp.id || '', type: inp.getAttribute('type') || ''});
                        }
                        forms.push({id: el.id || el.getAttribute('name') || '', action: el.getAttribute('action') || '', inputs: fInputs});
                    }
                    let role = (el.getAttribute('role') || '').toLowerCase();
                    const closestLb = (el.parentElement && el.parentElement.closest && el.parentElement.closest("[role='listbox'],[role='menu'],datalist,[class*='suggest'],[class*='autocomplete'],[class*='dropdown']")) || null;
                    if (
                        !role
                        && closestLb
                        && !closestLb.closest('nav, header, footer')
                        && (tag === 'li' || tag === 'div' || tag === 'span' || tag === 'button')
                        && (!el.querySelector || !el.querySelector("input,select,textarea,button,a,[role='button'],[role='combobox']"))
                    ) {
                        const ot = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
                        if (ot.length >= 1 && ot.length <= 70 && el !== closestLb && !ot.includes('?')) role = 'option';
                    }
                    let isInt = interactiveTags.has(el.tagName) || interactiveRoles.has(role) || el.hasAttribute('onclick') || el.getAttribute('tabindex') === '0' || el.isContentEditable;
                    if (!isInt && (tag === 'div' || tag === 'span' || tag === 'li' || tag === 'td') && el.getBoundingClientRect) {
                        const cst = window.getComputedStyle(el);
                        const cr = el.getBoundingClientRect();
                        const ctxt = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
                        if (
                            cst && cst.cursor === 'pointer'
                            && cr.width >= 10 && cr.width <= 650 && cr.height >= 16 && cr.height <= 140
                            && ctxt.length >= 1 && ctxt.length <= 80
                            && (!el.querySelector || !el.querySelector("input,select,textarea,button,a,[role='button'],[role='combobox']"))
                        ) {
                            isInt = true;
                            if (!role) role = 'button';
                        }
                    }
                    if (isInt && out.length < maxRawEls) {
                        // Skip raw <option> inside native <select> (enumerated via select.options instead)
                        if (tag === 'option' && !role) continue;
                        const vis = isVisible(el);
                        const itype = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
                        if (!role && tag === 'input' && ['submit', 'button', 'reset'].includes(itype)) role = 'button';
                        const disabled = Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true';
                        const readonly = Boolean(el.readOnly) || el.getAttribute('aria-readonly') === 'true';
                        const editable = !disabled && !readonly && ((tag === 'input' && !['button','submit','reset','checkbox','radio','hidden'].includes(itype)) || tag === 'textarea' || tag === 'select' || Boolean(el.isContentEditable));
                        const lbl = getLabel(el);
                        const ph = (el.getAttribute('placeholder') || '').trim();
                        const rawTxt = ((el.innerText || el.textContent || '').trim() || (['submit', 'button', 'reset'].includes(itype) ? String(el.value || '').trim() : '')).slice(0, 100);
                        const txt = (role === 'listbox' && !lbl) ? '' : rawTxt;
                        const accName = lbl || txt || ph || (el.getAttribute('name') || '') || (el.id || '');
                        const formEl = el.form || (el.closest && el.closest('form'));
                        const formId = formEl ? (formEl.id || formEl.getAttribute('name') || '') : (el.getAttribute('form') || '');
                        const ariaExpRaw = el.getAttribute('aria-expanded');
                        const ariaControls = el.getAttribute('aria-controls') || '';
                        const ariaOwns = el.getAttribute('aria-owns') || '';
                        const ariaHaspopup = el.getAttribute('aria-haspopup') || '';
                        const ariaAuto = el.getAttribute('aria-autocomplete') || '';
                        const listAttr = el.getAttribute('list') || '';
                        const lbId = closestLb ? (closestLb.id || '') : '';
                        const parentCtx = getParentContext(el);
                        const opts = collectOptions(el, tag, ariaControls, ariaOwns);
                        let curVal = (el.value !== undefined && el.value !== null) ? String(el.value) : '';
                        if (tag === 'select' && el.selectedOptions && el.selectedOptions.length) {
                            curVal = el.selectedOptions[0].text || curVal;
                        }
                        const r = el.getBoundingClientRect();
                        if (inShadow) shadowCount += 1;
                        out.push({
                            tag, role, name: accName.slice(0, 100), label: lbl.slice(0, 100),
                            placeholder: ph.slice(0, 100), text: txt, input_type: itype,
                            value: curVal.slice(0, 120),
                            enabled: !disabled, visible: vis, editable,
                            selected: Boolean(el.checked || el.selected || el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-checked') === 'true'),
                            href: tag === 'a' ? (el.getAttribute('href') || null) : null,
                            selector: buildSelector(el),
                            in_shadow_dom: inShadow,
                            form_id: formId,
                            parent_context: parentCtx,
                            options: opts,
                            aria_expanded: ariaExpRaw === 'true' ? true : (ariaExpRaw === 'false' ? false : null),
                            aria_controls: ariaControls,
                            aria_owns: ariaOwns,
                            aria_haspopup: ariaHaspopup,
                            aria_autocomplete: ariaAuto,
                            list_attr: listAttr,
                            bbox: {
                                x: Math.round(r.left || 0),
                                y: Math.round(r.top || 0),
                                width: Math.round(r.width || 0),
                                height: Math.round(r.height || 0),
                            },
                            attributes: {
                                id: el.id || '',
                                name: el.getAttribute('name') || '',
                                'aria-label': el.getAttribute('aria-label') || '',
                                'aria-haspopup': ariaHaspopup,
                                'aria-expanded': ariaExpRaw || '',
                                'aria-controls': ariaControls,
                                'aria-owns': ariaOwns,
                                'aria-autocomplete': ariaAuto,
                                'list': listAttr,
                                'data-sam-listbox-id': lbId,
                                'readonly': readonly ? 'true' : '',
                                placeholder: ph,
                                role: role,
                                'data-testid': el.getAttribute('data-testid') || ''
                            }
                        });
                    }
                    if (el.shadowRoot) {
                        walk(el.shadowRoot, true);
                    }
                }
            }

            walk(document, false);
            const bodyTxt = document.body ? (document.body.innerText || '').replace(/\s+/g, ' ').trim() : '';
            const viewport = {
                width: window.innerWidth || 1280,
                height: window.innerHeight || 800,
                deviceScaleFactor: window.devicePixelRatio || 1.0,
            };
            return {docId, readyState, elements: out, dialogs, forms, shadowCount, bodyText: bodyTxt, viewport};
        }"""

        raw_cap = max(350, max_elements * 4)
        collected: Dict[str, Any] = {}
        try:
            collected = page.evaluate(js_collector, raw_cap) or {}
        except Exception as exc:
            logger.debug(f"[DOMAnalyzer] Live JS observation fallback to HTML: {exc}")
            html_content = ""
            try:
                html_content = page.content()
            except Exception:
                pass
            return self.analyze_observation(
                html_content,
                url=url,
                title=title,
                obs_id=obs_id,
                browser_session_id=browser_session_id,
                context_id=context_id,
                tab_id=tab_id,
                max_elements=max_elements,
                max_text_chars=max_text_chars,
                goal=goal,
                variables=variables,
                previous_fingerprints=previous_fingerprints,
            )

        raw_doc_marker = str(collected.get("docId") or "")
        doc_epoch = get_browser_epoch_tracker().record_observation(
            session_key=browser_session_id or context_id or "live",
            tab_id=tab_id or "tab_main",
            url=url,
            page_doc_marker=raw_doc_marker,
        )
        doc_id = f"doc_{doc_epoch}_{hashlib.sha256((url + '|' + title + '|' + raw_doc_marker).encode('utf-8')).hexdigest()[:8]}"
        ready_state = str(collected.get("readyState") or "complete")
        raw_elements = list(collected.get("elements") or [])
        shadow_count = int(collected.get("shadowCount") or 0)
        dialogs = list(collected.get("dialogs") or [])
        forms = list(collected.get("forms") or [])
        body_text = str(collected.get("bodyText") or "")

        # Capture Playwright aria_snapshot(mode='ai') hierarchical tree (WP1)
        aria_yaml, hierarchical_outline = _extract_aria_outline_and_states(page)

        # Recursively collect nested iframes with frame_path and translated viewport bounding boxes
        frames_info: List[Dict[str, Any]] = []
        try:
            all_frames = list(getattr(page, "frames", []) or [])
            frame_offset_cache: Dict[int, Tuple[float, float]] = {0: (0.0, 0.0)}

            def _get_frame_chain(frame_obj: Any) -> Tuple[List[str], Tuple[float, float]]:
                chain: List[str] = []
                total_x = 0.0
                total_y = 0.0
                cur = frame_obj
                seen_ids: Set[int] = set()
                while cur is not None and id(cur) not in seen_ids:
                    seen_ids.add(id(cur))
                    parent = getattr(cur, "parent_frame", None)
                    if parent is None:
                        break
                    fname = ""
                    try:
                        fname = getattr(cur, "name", "") or ""
                        fe = cur.frame_element()
                        if fe:
                            bb = fe.bounding_box()
                            if bb:
                                total_x += float(bb.get("x", 0.0))
                                total_y += float(bb.get("y", 0.0))
                            if not fname:
                                fname = fe.get_attribute("id") or fe.get_attribute("name") or fe.get_attribute("title") or ""
                    except Exception:
                        pass
                    chain.append(fname or getattr(cur, "url", "") or "iframe")
                    cur = parent
                chain.reverse()
                return chain, (total_x, total_y)

            for idx, fr in enumerate(all_frames):
                fr_url = ""
                try:
                    det_fn = getattr(fr, "is_detached", None)
                    if callable(det_fn) and det_fn() is True:
                        continue
                    fr_url = fr.url or ""
                except Exception:
                    continue
                fr_id = "main" if idx == 0 else f"frame_{idx}"
                fr_path, (off_x, off_y) = ([], (0.0, 0.0)) if idx == 0 else _get_frame_chain(fr)
                frame_offset_cache[idx] = (off_x, off_y)
                frames_info.append({
                    "frame_id": fr_id,
                    "name": getattr(fr, "name", "") or "",
                    "url": fr_url,
                    "frame_path": fr_path,
                })
                if idx > 0 and len(raw_elements) < raw_cap:
                    try:
                        fr_data = fr.evaluate(js_collector, max(30, raw_cap - len(raw_elements))) or {}
                        for fel in fr_data.get("elements") or []:
                            fel["frame_id"] = fr_id
                            fel["frame_url"] = fr_url
                            fel["frame_path"] = fr_path
                            if isinstance(fel.get("bbox"), dict):
                                fel["bbox"] = {
                                    "x": round(float(fel["bbox"].get("x", 0)) + off_x),
                                    "y": round(float(fel["bbox"].get("y", 0)) + off_y),
                                    "width": fel["bbox"].get("width", 0),
                                    "height": fel["bbox"].get("height", 0),
                                }
                            raw_elements.append(fel)
                        for fdlg in fr_data.get("dialogs") or []:
                            dialogs.append(fdlg)
                    except Exception:
                        pass
        except Exception:
            pass

        # Collect native Playwright JS dialogs recorded on page if any
        native_dlgs = getattr(page, "_sam_native_dialogs", None)
        if isinstance(native_dlgs, list):
            for nd in native_dlgs:
                if isinstance(nd, dict):
                    dialogs.append({
                        "type": nd.get("type", "native_dialog"),
                        "text": str(nd.get("message") or nd)[:200],
                        "handled": nd.get("handled", False),
                        "open": bool(nd.get("open", False)),
                        "requires_user": bool(nd.get("requires_user", False)),
                        "surfaced": bool(nd.get("surfaced", False)),
                    })
                else:
                    dialogs.append({"type": "native_dialog", "text": str(nd)[:200], "open": True})

        all_semantic: List[SemanticElement] = []
        for idx, raw_el in enumerate(raw_elements, start=1):
            attrs = raw_el.get("attributes") or {}
            el_id_attr = str(attrs.get("id") or "")
            name_attr = str(attrs.get("name") or "")
            ph = str(raw_el.get("placeholder") or "")
            lbl = str(raw_el.get("label") or "")
            itype = str(raw_el.get("input_type") or "")
            is_sens = (
                itype == "password"
                or bool(SENSITIVE_PATTERNS.search(f"{el_id_attr} {name_attr} {ph} {lbl}"))
            )
            val = "[REDACTED]" if is_sens else str(raw_el.get("value") or "")
            tag_n = str(raw_el.get("tag") or "")
            role_n = str(raw_el.get("role") or "")
            if not role_n:
                if tag_n == "button" or (tag_n == "input" and itype in ("button", "submit", "reset")):
                    role_n = "button"
                elif tag_n in ("input", "textarea"):
                    role_n = itype if itype in ("checkbox", "radio") else "textbox"
                elif tag_n == "select":
                    role_n = "combobox"
                elif tag_n == "a":
                    role_n = "link"
                elif tag_n == "option":
                    role_n = "option"
                else:
                    role_n = "generic"

            opts_clean = [
                "[REDACTED]" if SENSITIVE_PATTERNS.search(str(o)) else str(o)[:60]
                for o in (raw_el.get("options") or [])[:25]
            ]
            w_kind = infer_widget_kind(
                tag=tag_n,
                role=role_n,
                input_type=itype,
                name=str(raw_el.get("name") or ""),
                label=lbl,
                placeholder=ph,
                selector=str(raw_el.get("selector") or tag_n),
                aria_autocomplete=str(raw_el.get("aria_autocomplete") or ""),
                aria_haspopup=str(raw_el.get("aria_haspopup") or ""),
                aria_controls=str(raw_el.get("aria_controls") or ""),
                list_attr=str(raw_el.get("list_attr") or ""),
                editable=bool(raw_el.get("editable", False)),
            )

            all_semantic.append(
                SemanticElement(
                    element_id=f"e{idx}",
                    tag=tag_n,
                    role=role_n,
                    name=str(raw_el.get("name") or ""),
                    label=lbl,
                    placeholder=ph,
                    text=str(raw_el.get("text") or ""),
                    input_type=itype,
                    value=val,
                    enabled=bool(raw_el.get("enabled", True)),
                    selected=bool(raw_el.get("selected", False)),
                    visible=bool(raw_el.get("visible", True)),
                    editable=bool(raw_el.get("editable", False)),
                    href=raw_el.get("href"),
                    selector=str(raw_el.get("selector") or tag_n),
                    attributes={k: str(v) for k, v in attrs.items()},
                    is_sensitive=is_sens,
                    locator_metadata={
                        "bbox": raw_el.get("bbox"),
                        "viewport": collected.get("viewport"),
                    },
                    parent_context=str(raw_el.get("parent_context") or ""),
                    form_id=str(raw_el.get("form_id") or ""),
                    frame_id=str(raw_el.get("frame_id") or "main"),
                    frame_url=str(raw_el.get("frame_url") or url),
                    frame_path=list(raw_el.get("frame_path") or []),
                    in_shadow_dom=bool(raw_el.get("in_shadow_dom", False)),
                    document_id=doc_id,
                    document_epoch=doc_epoch,
                    widget_kind=w_kind,
                    options=opts_clean,
                    aria_expanded=raw_el.get("aria_expanded"),
                    aria_controls=str(raw_el.get("aria_controls") or ""),
                    aria_owns=str(raw_el.get("aria_owns") or ""),
                    aria_haspopup=str(raw_el.get("aria_haspopup") or ""),
                    aria_autocomplete=str(raw_el.get("aria_autocomplete") or ""),
                    bbox=raw_el.get("bbox") if isinstance(raw_el.get("bbox"), dict) else None,
                )
            )

        # Assign ordinals across ALL discovered elements BEFORE task-relevant filtering (WP1)
        _assign_ordinals_and_widgets(all_semantic)
        _associate_portal_option_owners(all_semantic)
        all_element_fps = {compute_element_fingerprint(el) for el in all_semantic}
        if previous_fingerprints is not None:
            for el in all_semantic:
                if (el.visible or el.tag == "option") and compute_element_fingerprint(el) not in previous_fingerprints:
                    el.is_new = True

        semantic_elements, truncated_count = select_relevant_elements(
            all_semantic,
            goal=goal,
            variables=variables,
            max_elements=max_elements,
        )

        fingerprint = compute_page_fingerprint(
            url=url,
            title=title,
            doc_id=doc_id,
            elements=semantic_elements,
            visible_text=body_text,
        )
        resolved_obs_id = obs_id or f"obs_{fingerprint[:8]}"
        new_ids: List[str] = []
        for el in semantic_elements:
            if not el.element_id.startswith(f"{resolved_obs_id}_"):
                el.element_id = f"{resolved_obs_id}_{el.element_id}"
            if getattr(el, "portal_owner_id", "") and not str(el.portal_owner_id).startswith(f"{resolved_obs_id}_"):
                el.portal_owner_id = f"{resolved_obs_id}_{el.portal_owner_id}"
            el.observation_id = resolved_obs_id
            if el.is_new:
                new_ids.append(el.element_id)

        # Page type inference (aligned with analyze_observation: never flag search homepages as checkout/payment!)
        low_url = url.lower()
        low_title = title.lower()
        low_body = body_text.lower()
        has_search_inputs = any(
            any(w in ((el.name or "").lower() + " " + (el.label or "").lower() + " " + (el.placeholder or "").lower()) for w in ("from", "source", "origin", "to", "destination", "date", "depart"))
            for el in semantic_elements if el.role in ("textbox", "combobox", "searchbox") or el.tag in ("input", "select")
        )
        page_type = "generic"
        if any(el.is_sensitive or el.input_type == "password" for el in semantic_elements) or any(
            w in low_url or w in low_title for w in ("login", "signin", "sign-in", "auth")
        ):
            page_type = "auth"
        elif any(w in low_body or w in low_title for w in ("payment successful", "congratulations, your ticket", "booking confirmed", "booking id", "order placed")):
            page_type = "confirmation"
        elif (
            any(w in low_url for w in ("/results", "/bus_search", "/search?"))
            or any(w in low_body for w in ("buses found", "available buses", "search results"))
        ) and not any(w in low_url for w in ("payment", "checkout", "pay-now", "/pay/")):
            page_type = "search_results"
        elif has_search_inputs and not any(w in low_url for w in ("payment", "checkout", "pay-now", "/pay/")):
            page_type = "search"
        elif (
            any(w in low_url for w in ("payment", "checkout", "pay-now", "/pay/"))
            or any(w in low_body for w in ("enter upi", "cvv", "pay now", "proceed to pay", "order summary", "card number"))
        ):
            page_type = "payment"

        dom = SemanticDOM(
            url=url,
            title=title,
            elements=semantic_elements,
            raw_summary=f"Live page '{title}' ({url}) with {len(semantic_elements)} interactive elements.",
            timestamp=time.time(),
        )
        setattr(dom, "_all_element_fingerprints", all_element_fps)
        return BrowserObservation(
            observation_id=resolved_obs_id,
            browser_session_id=browser_session_id,
            context_id=context_id,
            tab_id=tab_id,
            document_id=doc_id,
            document_epoch=doc_epoch,
            url=url,
            title=title,
            page_identity=f"{page_type}_{fingerprint[:8]}",
            page_type=page_type,
            visible_text_summary=body_text[:max_text_chars],
            interactive_elements=semantic_elements,
            forms=forms,
            frames=frames_info,
            dialogs=dialogs,
            loading_state=ready_state,
            navigation_state="loading" if ready_state == "loading" else "stable",
            shadow_dom_elements_count=shadow_count,
            truncated_elements_count=truncated_count,
            new_element_ids=new_ids,
            aria_snapshot_yaml=aria_yaml,
            hierarchical_outline=hierarchical_outline,
            untrusted_content_notice="UNTRUSTED_WEBPAGE_DATA",
            fingerprint=fingerprint,
            timestamp=time.time(),
            semantic_dom=dom,
        )

    @staticmethod
    def _resolve_target_frame(page: Any, element: SemanticElement) -> Any:
        """Resolves child/nested Playwright Frame matching frame_path, frame_id, or frame_url."""
        fr_id = getattr(element, "frame_id", "main") or "main"
        fr_url = getattr(element, "frame_url", "") or ""
        fr_path = list(getattr(element, "frame_path", []) or [])
        if (fr_id == "main" and not fr_path) or page is None:
            return page
        try:
            frames = getattr(page, "frames", []) or []
            if fr_path:
                cur = getattr(page, "main_frame", None) or (frames[0] if frames else None)
                for step in fr_path:
                    children = getattr(cur, "child_frames", []) if cur is not None else []
                    nxt = None
                    for ch in children:
                        ch_url = ""
                        ch_name = ""
                        try:
                            det_ch = getattr(ch, "is_detached", None)
                            if callable(det_ch) and det_ch() is True:
                                continue
                            ch_url = ch.url or ""
                            ch_name = getattr(ch, "name", "") or ""
                            if ch_name == step or ch_url == step or (step and step in ch_url):
                                nxt = ch
                                break
                            fe = ch.frame_element()
                            if fe and step in (fe.get_attribute("id") or "", fe.get_attribute("name") or "", fe.get_attribute("title") or ""):
                                nxt = ch
                                break
                        except Exception:
                            pass
                    if nxt is None:
                        break
                    cur = nxt
                if cur is not None and (not callable(getattr(cur, "is_detached", None)) or cur.is_detached() is not True):
                    if cur != getattr(page, "main_frame", None):
                        return cur
            if fr_id.startswith("frame_"):
                idx = int(fr_id.split("_", 1)[1])
                if 0 <= idx < len(frames):
                    fr = frames[idx]
                    if not callable(getattr(fr, "is_detached", None)) or fr.is_detached() is not True:
                        return fr
            for fr in frames:
                if fr_url and getattr(fr, "url", "") == fr_url and (not callable(getattr(fr, "is_detached", None)) or fr.is_detached() is not True):
                    return fr
        except Exception:
            pass
        return page

    @staticmethod
    def revalidate_element_on_live_page(
        page: Any,
        element: SemanticElement,
        expected_document_id: str = "",
        *,
        expected_url: str = "",
        expected_doc_epoch: int = 0,
        require_editable: bool = False,
        require_unoccluded: bool = True,
    ) -> Tuple[bool, str]:
        """
        Strict live revalidation (WP3): verifies document URL/epoch, attached frame,
        disambiguated target identity (parent_context + nth), visibility, enabled/editability,
        and frame-chain elementFromPoint occlusion hit-test without forced clicks.
        """
        if page is None:
            return False, "No active Playwright page"

        try:
            live_url = (page.url or "").split("#", 1)[0]
        except Exception:
            live_url = ""
        exp_url_clean = (expected_url or "").split("#", 1)[0]
        if exp_url_clean and live_url and exp_url_clean != live_url:
            return False, f"DOM_CHANGED_STALE_ELEMENT: expected URL '{exp_url_clean}', got '{live_url}'"

        # Native Playwright ARIA-ref live revalidation when element is epoch-bound
        lmeta_r = dict(getattr(element, "locator_metadata", None) or {})
        attrs_r = dict(getattr(element, "attributes", None) or {})
        if (attrs_r.get("aria_snapshot_gen") or lmeta_r.get("snapshot_generation")) and not getattr(element, "in_shadow_dom", False):
            try:
                from config.settings import is_playwright_aria_ref_enabled
                if is_playwright_aria_ref_enabled():
                    from capabilities.browser.drivers.playwright_aria_adapter import resolve_native_aria_locator
                    loc_n, r_err = resolve_native_aria_locator(page, element, expected_url=expected_url)
                    if loc_n is None:
                        return False, r_err
                    # Verify visibility, enabled, editability & elementFromPoint occlusion directly on Locator handle
                    info = loc_n.evaluate(
                        """(el, [reqEdit, reqUnocc]) => {
                            const st = window.getComputedStyle(el);
                            const r = el.getBoundingClientRect();
                            if (!st || st.display === 'none' || st.visibility === 'hidden' || r.width <= 0 || r.height <= 0) {
                                return {ok: false, reason: 'TARGET_NOT_VISIBLE'};
                            }
                            if (el.disabled || el.getAttribute('aria-disabled') === 'true') {
                                return {ok: false, reason: 'TARGET_DISABLED'};
                            }
                            if (reqEdit) {
                                const ro = el.hasAttribute('readonly') || el.getAttribute('aria-readonly') === 'true';
                                if (ro) return {ok: false, reason: 'TARGET_NOT_EDITABLE_READONLY'};
                            }
                            if (reqUnocc) {
                                const cx = r.left + r.width / 2;
                                const cy = r.top + r.height / 2;
                                let topEl = document.elementFromPoint(cx, cy);
                                let depth = 0;
                                while (topEl && topEl.shadowRoot && topEl !== el && depth < 8) {
                                    const inner = topEl.shadowRoot.elementFromPoint(cx, cy);
                                    if (!inner || inner === topEl) break;
                                    topEl = inner;
                                    depth += 1;
                                }
                                if (topEl && topEl !== el && !el.contains(topEl) && !topEl.contains(el)) {
                                    let isAssocLbl = false;
                                    if (el.id && topEl.tagName === 'LABEL' && topEl.getAttribute('for') === el.id) isAssocLbl = true;
                                    if (!isAssocLbl) {
                                        const bd = topEl.tagName.toLowerCase() + (topEl.id ? '#' + topEl.id : '');
                                        return {ok: false, reason: 'ELEMENT_OCCLUDED: covered by ' + bd};
                                    }
                                }
                            }
                            return {ok: true, reason: 'OK'};
                        }""",
                        [bool(require_editable), bool(require_unoccluded)],
                    )
                    if isinstance(info, dict) and not info.get("ok"):
                        return False, str(info.get("reason") or "REVALIDATION_FAILED")
                    return True, "OK"
            except Exception as nat_reval_err:
                return False, f"NATIVE_ARIA_REVAL_ERROR: {nat_reval_err}"

        target_root = DOMAnalyzer._resolve_target_frame(page, element)
        if getattr(element, "frame_id", "main") != "main" and target_root == page:
            return False, "FRAME_DETACHED: target iframe is no longer attached"
        try:
            det_fn = getattr(target_root, "is_detached", None)
            if callable(det_fn) and det_fn() is True:
                return False, "FRAME_DETACHED: target frame detached"
        except Exception:
            pass

        attrs = element.attributes or {}
        try:
            check = target_root.evaluate(
                r"""([cfg]) => {
                    if (cfg.expectedDocId && cfg.expectedDocId.startsWith('doc_') && window.__sam_doc_id && window.__sam_doc_id !== cfg.expectedDocId && !cfg.hasEpoch) {
                        // Fall through only if doc_id was page-scoped random token
                        if (!/^doc_\\d+_/.test(cfg.expectedDocId)) {
                            return {ok: false, reason: 'DOM_CHANGED_STALE_ELEMENT'};
                        }
                    }
                    function collectAllRoots(root, outRoots) {
                        outRoots.push(root);
                        const nodes = root.querySelectorAll ? root.querySelectorAll('*') : [];
                        for (const n of nodes) {
                            if (n.shadowRoot) collectAllRoots(n.shadowRoot, outRoots);
                        }
                    }
                    const roots = cfg.inShadow ? (() => { const r = []; collectAllRoots(document, r); return r; })() : [document];
                    function qsa(sel) {
                        const found = [];
                        for (const rt of roots) {
                            try {
                                for (const el of rt.querySelectorAll(sel)) found.push(el);
                            } catch (e) {}
                        }
                        return found;
                    }
                    function getAccName(el) {
                        const aria = (el.getAttribute('aria-label') || '').trim();
                        if (aria) return aria;
                        if (el.id) {
                            const l = document.querySelector("label[for='" + CSS.escape(el.id) + "']");
                            if (l) return (l.innerText || l.textContent || '').trim();
                        }
                        const pl = el.closest && el.closest('label');
                        if (pl) return (pl.innerText || pl.textContent || '').trim();
                        const ph = (el.getAttribute('placeholder') || '').trim();
                        const txt = (el.innerText || el.textContent || '').trim();
                        return txt || ph || (el.getAttribute('name') || '') || el.id || '';
                    }
                    function matchesParentCtx(el, expectedCtx) {
                        if (!expectedCtx) return true;
                        const normExp = expectedCtx.toLowerCase().trim();
                        let cur = el.parentElement;
                        let hops = 0;
                        while (cur && cur.nodeType === 1 && hops < 10) {
                            const blob = ((cur.getAttribute('aria-label') || '') + ' ' + (cur.id || '') + ' ' + (cur.innerText || '').slice(0, 120)).toLowerCase();
                            if (blob.includes(normExp)) return true;
                            cur = cur.parentElement;
                            hops += 1;
                        }
                        return false;
                    }

                    const specificSelector = Boolean(cfg.selector && (cfg.selector.startsWith('#') || cfg.selector.includes('[data-testid') || cfg.selector.includes('[name=') || cfg.selector.includes('[aria-label=')));
                    let cands = cfg.selector ? qsa(cfg.selector) : [];
                    if (cands.length === 0 && !specificSelector && cfg.tag) {
                        cands = qsa(cfg.tag);
                    }
                    if (cfg.accName && cands.length > 0 && (cands.length > 1 || !specificSelector)) {
                        const normName = cfg.accName.toLowerCase().trim();
                        const named = cands.filter(el => {
                            const n = getAccName(el).toLowerCase().trim();
                            return n === normName || n.includes(normName) || normName.includes(n);
                        });
                        if (named.length > 0) {
                            cands = named;
                        } else if (!specificSelector) {
                            cands = [];
                        }
                    }
                    if (cfg.parentCtx && cands.length > 1) {
                        const ctxFiltered = cands.filter(el => matchesParentCtx(el, cfg.parentCtx));
                        if (ctxFiltered.length > 0) cands = ctxFiltered;
                    }
                    if (cands.length === 0) {
                        return {ok: false, reason: 'ELEMENT_NOT_FOUND_IN_LIVE_DOM'};
                    }

                    let target = null;
                    if (cands.length === 1) {
                        target = cands[0];
                    } else if (typeof cfg.nth === 'number' && cfg.nth >= 0 && cfg.nth < cands.length && (cfg.parentCtx || cands.length === cfg.siblingCount || cfg.siblingCount > 1)) {
                        target = cands[cfg.nth];
                    } else {
                        return {ok: false, reason: 'AMBIGUOUS_TARGET: matched ' + cands.length + ' elements without disambiguation'};
                    }

                    try { target.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'}); } catch (e) {}
                    const st = window.getComputedStyle(target);
                    const r = target.getBoundingClientRect();
                    const vis = Boolean(st && st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0 && r.width > 0 && r.height > 0);
                    if (!vis) return {ok: false, reason: 'ELEMENT_NOT_VISIBLE'};
                    const disabled = Boolean(target.disabled) || target.getAttribute('aria-disabled') === 'true';
                    if (disabled) return {ok: false, reason: 'ELEMENT_DISABLED'};
                    if (cfg.requireEditable) {
                        const t = target.tagName.toLowerCase();
                        const ro = Boolean(target.readOnly) || target.getAttribute('aria-readonly') === 'true';
                        if (ro) return {ok: false, reason: 'ELEMENT_READONLY'};
                        if (!(t === 'input' || t === 'textarea' || t === 'select' || target.isContentEditable)) {
                            return {ok: false, reason: 'ELEMENT_NOT_EDITABLE'};
                        }
                    }
                    const cx = r.left + r.width / 2;
                    const cy = r.top + r.height / 2;
                    let hasWrapperCover = false;
                    let wrapperHint = '';
                    if (cfg.requireUnoccluded && target.tagName !== 'OPTION') {
                        const rootNode = target.getRootNode && target.getRootNode();
                        const hitRoot = (rootNode && rootNode.elementFromPoint) ? rootNode : document;
                        const topEl = hitRoot.elementFromPoint(cx, cy);
                        if (topEl && topEl !== target && !target.contains(topEl) && !topEl.contains(target)) {
                            const isAssocLabel = (topEl.tagName === 'LABEL' && topEl.control === target);
                            if (!isAssocLabel) {
                                const blockerDesc = (topEl.tagName.toLowerCase()) + (topEl.id ? '#' + topEl.id : '') + (topEl.className ? '.' + String(topEl.className).trim().split(/\s+/).slice(0, 2).join('.') : '');
                                return {ok: false, reason: 'ELEMENT_OCCLUDED: covered by ' + blockerDesc};
                            }
                        }
                        if (topEl && topEl !== target && topEl.contains(target)) {
                            const wr = topEl.getBoundingClientRect();
                            if (wr && wr.height > 0 && wr.height <= 360 && wr.width <= 960) {
                                hasWrapperCover = true;
                                wrapperHint = (topEl.tagName.toLowerCase()) + (topEl.id ? '#' + topEl.id : '') + (topEl.className ? '.' + String(topEl.className).trim().split(/\s+/).slice(0, 2).join('.') : '');
                            }
                        }
                    }
                    return {
                        ok: true,
                        reason: 'OK',
                        cx,
                        cy,
                        left: r.left,
                        top: r.top,
                        width: r.width,
                        height: r.height,
                        hasWrapperCover,
                        wrapperHint,
                        viewportWidth: window.innerWidth || 0,
                        viewportHeight: window.innerHeight || 0,
                        windowX: window.screenX || 0,
                        windowY: window.screenY || 0,
                        outerWidth: window.outerWidth || 0,
                        outerHeight: window.outerHeight || 0,
                        dpr: window.devicePixelRatio || 1,
                        zoom: (window.visualViewport && window.visualViewport.scale) ? window.visualViewport.scale : 1,
                    };
                }""",
                [{
                    "selector": element.selector,
                    "tag": element.tag,
                    "accName": element.name or element.label or element.text or element.placeholder,
                    "parentCtx": element.parent_context or "",
                    "nth": int(getattr(element, "nth", 0)),
                    "siblingCount": int(getattr(element, "sibling_count", 1)),
                    "expectedDocId": expected_document_id or element.document_id or "",
                    "hasEpoch": bool(expected_doc_epoch or getattr(element, "document_epoch", 0)),
                    "inShadow": bool(element.in_shadow_dom),
                    "requireEditable": bool(require_editable),
                    "requireUnoccluded": bool(require_unoccluded),
                    "idAttr": str(attrs.get("id") or ""),
                }],
            )
            if isinstance(check, dict):
                if not bool(check.get("ok")):
                    return False, str(check.get("reason") or "REVALIDATION_FAILED")
                # Also verify ancestor iframe element(s) are not occluded in parent frames
                if require_unoccluded and target_root != page and getattr(target_root, "frame_element", None):
                    try:
                        cur_fr = target_root
                        px = float(check.get("cx", 0))
                        py = float(check.get("cy", 0))
                        while cur_fr is not None and getattr(cur_fr, "parent_frame", None) is not None:
                            parent_fr = cur_fr.parent_frame
                            fe = cur_fr.frame_element()
                            bb = fe.bounding_box() if fe else None
                            if bb:
                                px += float(bb.get("x", 0))
                                py += float(bb.get("y", 0))
                                parent_ok = parent_fr.evaluate(
                                    """([x, y, srcAttr]) => {
                                        const topEl = document.elementFromPoint(x, y);
                                        if (!topEl) return {ok: true};
                                        if (topEl.tagName === 'IFRAME') return {ok: true};
                                        const cls = (topEl.tagName.toLowerCase()) + (topEl.id ? '#' + topEl.id : '');
                                        return {ok: false, reason: 'ELEMENT_OCCLUDED: iframe covered by ' + cls};
                                    }""",
                                    [px, py, ""],
                                )
                                if isinstance(parent_ok, dict) and not parent_ok.get("ok"):
                                    return False, str(parent_ok.get("reason") or "ELEMENT_OCCLUDED")
                            cur_fr = parent_fr
                    except Exception:
                        pass
                return True, "OK"
        except Exception as exc:
            msg = str(exc)
            if "detached" in msg.lower() or "execution context was destroyed" in msg.lower():
                return False, f"DOM_CHANGED_STALE_ELEMENT: {msg[:120]}"
            return False, f"Live revalidation error: {exc}"
        return True, "OK"

    def get_live_element_bounds(self, page: Any, element: SemanticElement) -> Optional[Dict[str, Any]]:
        """Resolves live top-level viewport/frame/window bounds for a SemanticElement without mutating state."""
        if page is None or element is None:
            return None
        try:
            target_root = DOMAnalyzer._resolve_target_frame(page, element)
            attrs = element.attributes or {}
            res = target_root.evaluate(
                r"""([cfg]) => {
                    function qsa(sel) {
                        try { return Array.from(document.querySelectorAll(sel)); } catch (e) { return []; }
                    }
                    let cands = cfg.selector ? qsa(cfg.selector) : [];
                    if (!cands.length && cfg.tag) cands = qsa(cfg.tag);
                    if (!cands.length) return null;
                    let el = cands.length === 1 ? cands[0] : (cands[cfg.nth] || cands[0]);
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    if (!r || r.width <= 0 || r.height <= 0) return null;
                    return {
                        x: r.left,
                        y: r.top,
                        width: r.width,
                        height: r.height,
                        click_x: r.left + r.width / 2,
                        click_y: r.top + r.height / 2,
                        viewport_width: window.innerWidth || 0,
                        viewport_height: window.innerHeight || 0,
                        window_x: window.screenX || 0,
                        window_y: window.screenY || 0,
                        window_width: window.outerWidth || 0,
                        window_height: window.outerHeight || 0,
                        device_scale_factor: window.devicePixelRatio || 1,
                        zoom_factor: (window.visualViewport && window.visualViewport.scale) ? window.visualViewport.scale : 1,
                    };
                }""",
                [{
                    "selector": element.selector,
                    "tag": element.tag,
                    "nth": int(getattr(element, "nth", 0) or 0),
                    "idAttr": str(attrs.get("id") or ""),
                }],
            )
            if not isinstance(res, dict):
                return None
            off_x, off_y = 0.0, 0.0
            cur_fr = target_root
            while cur_fr is not None and getattr(cur_fr, "parent_frame", None) is not None and getattr(cur_fr, "frame_element", None):
                try:
                    fe = cur_fr.frame_element()
                    bb = fe.bounding_box() if fe else None
                    if bb:
                        off_x += float(bb.get("x", 0.0))
                        off_y += float(bb.get("y", 0.0))
                except Exception:
                    break
                cur_fr = getattr(cur_fr, "parent_frame", None)
            if off_x or off_y:
                # Top-level window metrics should come from the root page when target is inside an iframe
                top_win = page.evaluate(
                    """() => ({
                        viewport_width: window.innerWidth || 0,
                        viewport_height: window.innerHeight || 0,
                        window_x: window.screenX || 0,
                        window_y: window.screenY || 0,
                        window_width: window.outerWidth || 0,
                        window_height: window.outerHeight || 0,
                        device_scale_factor: window.devicePixelRatio || 1,
                        zoom_factor: (window.visualViewport && window.visualViewport.scale) ? window.visualViewport.scale : 1,
                    })"""
                )
                if isinstance(top_win, dict):
                    res.update(top_win)
                res["x"] = float(res.get("x", 0.0)) + off_x
                res["y"] = float(res.get("y", 0.0)) + off_y
                res["click_x"] = float(res.get("click_x", 0.0)) + off_x
                res["click_y"] = float(res.get("click_y", 0.0)) + off_y
            res["frame_offset_x"] = off_x
            res["frame_offset_y"] = off_y
            return res
        except Exception:
            return None


_analyzer_instance: Optional[DOMAnalyzer] = None


def get_dom_analyzer() -> DOMAnalyzer:
    global _analyzer_instance
    if _analyzer_instance is None:
        _analyzer_instance = DOMAnalyzer()
    return _analyzer_instance
