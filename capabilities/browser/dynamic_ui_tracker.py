"""Deterministic Dynamic UI State Tracker, Calendar/Autocomplete Lifecycles & Bounded Async Observers (Phase P1-B).

Architectural invariants:
1. Pure deterministic runtime logic — NOT another LLM/VLM agent.
2. NEVER calls ``page.aria_snapshot()`` during tracking or async wait polling so
   ``AuthoritativeAriaSnapshotRegistry`` remains the sole native snapshot owner.
3. Scoped strictly to browser_session_id, tab_id, frame_id, observation_epoch,
   and safety_generation.
4. Interruptible at every poll slice via ``SafetyController`` & ``CancellationToken``.
5. Website-independent generic widget semantics (no hardcoded site selectors or test dates).
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from config.settings import is_dynamic_ui_state_tracker_enabled
from contracts.browser import (
    ActionExecutionPolicy,
    ActionSafetyClass,
    BrowserAction,
    BrowserActionType,
    BrowserFailureCode,
    BrowserObservation,
    BrowserTaskContext,
    DynamicUIStateSnapshot,
    DynamicWidgetState,
    FieldLifecycleState,
    InterruptionCategory,
)
from logs.logger import logger

# Month name aliases (English + common European/ISO numeric) for locale-independent calendar headers.
_MONTH_ALIAS_MAP: Dict[str, int] = {
    "january": 1, "jan": 1, "janvier": 1, "enero": 1, "januar": 1,
    "february": 2, "feb": 2, "fevrier": 2, "febrero": 2, "februar": 2,
    "march": 3, "mar": 3, "mars": 3, "marzo": 3, "maerz": 3, "marz": 3,
    "april": 4, "apr": 4, "avril": 4, "abril": 4,
    "may": 5, "mai": 5, "mayo": 5,
    "june": 6, "jun": 6, "juin": 6, "junio": 6, "juni": 6,
    "july": 7, "jul": 7, "juillet": 7, "julio": 7, "juli": 7,
    "august": 8, "aug": 8, "aout": 8, "agosto": 8,
    "september": 9, "sep": 9, "sept": 9, "septembre": 9, "septiembre": 9,
    "october": 10, "oct": 10, "octobre": 10, "octubre": 10, "oktober": 10,
    "november": 11, "nov": 11, "novembre": 11, "noviembre": 11,
    "december": 12, "dec": 12, "decembre": 12, "diciembre": 12, "dezember": 12,
}

_CAPTCHA_PATTERNS = re.compile(
    r"\b(?:captcha|recaptcha|hcaptcha|turnstile|verify you are human|i am not a robot|security check challenge)\b",
    re.IGNORECASE,
)
_AUTH_PATTERNS = re.compile(
    r"\b(?:session expired|sign in to continue|log in to continue|authentication required|enter otp|two[- ]factor|2fa|password required)\b",
    re.IGNORECASE,
)
_CONSEQUENTIAL_PATTERNS = re.compile(
    r"\b(?:confirm payment|complete payment|place order|confirm booking|delete permanently|irreversible|authorize charge|buy now|pay now|checkout)\b",
    re.IGNORECASE,
)
_SAFE_DISMISS_BTN_PATTERNS = re.compile(
    r"\b(?:reject optional|reject all|decline all|decline optional|decline|necessary only|essential only|only necessary|no thanks|got it|dismiss|close|skip tour|later)\b",
    re.IGNORECASE,
)
_PREFERRED_NON_CONSENT_PATTERNS = re.compile(
    r"\b(?:reject optional|reject all|decline all|decline optional|decline|necessary only|essential only|only necessary|close|dismiss|no thanks|got it|later|skip tour)\b",
    re.IGNORECASE,
)
_TRACKING_CONSENT_PATTERNS = re.compile(
    r"\b(?:accept cookies|accept all cookies|accept all|allow all|agree to all|allow tracking|enable tracking|manage (?:cookie\s+|privacy\s+)?preferences|cookie preferences|privacy preferences|privacy settings|cookie settings)\b",
    re.IGNORECASE,
)
_SAFE_BANNER_CTX_PATTERNS = re.compile(
    r"\b(?:cookie|cookies|consent|privacy preferences|newsletter|promo|offer|welcome banner|announcement)\b",
    re.IGNORECASE,
)
_NO_RESULTS_PATTERNS = re.compile(
    r"\b(?:no\s+(?:results?|matches?|suggestions?|options?|buses?|trains?|flights?|hotels?|records?)\s*(?:found|available)|invalid location|nothing matches)\b",
    re.IGNORECASE,
)
_LOADING_PATTERNS = re.compile(
    r"\b(?:loading\.\.\.|please wait|fetching suggestions|searching\.\.\.|updating results)\b",
    re.IGNORECASE,
)
_NEXT_MONTH_RE = re.compile(
    r"\b(?:next\s*month|next|forward)\b|^[>›»→]$",
    re.IGNORECASE,
)
_PREV_MONTH_RE = re.compile(
    r"\b(?:prev(?:ious)?\s*month|prev(?:ious)?|back)\b|^[<‹«←]$",
    re.IGNORECASE,
)
_DESTRUCTIVE_KEYWORDS_RE = re.compile(
    r"\b(?:pay|buy|purchase|checkout|book now|confirm booking|place order|delete|remove|erase|transfer)\b",
    re.IGNORECASE,
)
_DUPLICATE_RISK_RE = re.compile(
    r"\b(?:submit|apply|send|post|create|save|confirm)\b",
    re.IGNORECASE,
)


def parse_canonical_date(date_str: str) -> Optional[Tuple[int, int, int]]:
    """Parses ISO YYYY-MM-DD (or DD/MM/YYYY, YYYY/MM/DD) into (year, month, day)."""
    s = str(date_str or "").strip()
    if not s:
        return None
    m_iso = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return (y, mo, d)
    m_dmy = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return (y, mo, d)
    return None


def parse_calendar_month_year(text: str) -> Optional[Tuple[int, int]]:
    """Extracts (year, month) from calendar heading text like 'January 2027' or '2027-02'."""
    low = re.sub(r"[^a-z0-9/\-\s]", " ", str(text or "").lower())
    m_iso = re.search(r"\b(20\d{2})[-/](\d{1,2})\b", low)
    if m_iso:
        mo = int(m_iso.group(2))
        if 1 <= mo <= 12:
            return (int(m_iso.group(1)), mo)
    m_my = re.search(r"\b(\d{1,2})[-/](20\d{2})\b", low)
    if m_my:
        mo = int(m_my.group(1))
        if 1 <= mo <= 12:
            return (int(m_my.group(2)), mo)
    tokens = low.split()
    for i, tok in enumerate(tokens):
        if tok in _MONTH_ALIAS_MAP:
            mo = _MONTH_ALIAS_MAP[tok]
            for adj in (i + 1, i - 1, i + 2):
                if 0 <= adj < len(tokens) and re.fullmatch(r"20\d{2}", tokens[adj]):
                    return (int(tokens[adj]), mo)
    return None


def _elem_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    return {
        "id": getattr(raw, "element_id", ""),
        "tag": getattr(raw, "tag", ""),
        "role": getattr(raw, "role", ""),
        "widget_kind": getattr(raw, "widget_kind", ""),
        "input_type": getattr(raw, "input_type", ""),
        "name": getattr(raw, "name", ""),
        "label": getattr(raw, "label", ""),
        "placeholder": getattr(raw, "placeholder", ""),
        "text": getattr(raw, "text", ""),
        "value": getattr(raw, "value", ""),
        "visible": getattr(raw, "visible", True),
        "enabled": getattr(raw, "enabled", True),
        "editable": getattr(raw, "editable", False),
        "selected": getattr(raw, "selected", False),
        "aria_expanded": getattr(raw, "aria_expanded", None),
        "aria_controls": getattr(raw, "aria_controls", ""),
        "aria_owns": getattr(raw, "aria_owns", ""),
        "aria_haspopup": getattr(raw, "aria_haspopup", ""),
        "aria_autocomplete": getattr(raw, "aria_autocomplete", ""),
        "parent_context": getattr(raw, "parent_context", ""),
        "frame_id": getattr(raw, "frame_id", ""),
        "attributes": dict(getattr(raw, "attributes", None) or {}),
    }


def evaluate_calendar_state(
    elements: List[Any],
    visible_text: str,
    target_date_str: str,
    *,
    checkin_date_str: str = "",
) -> Dict[str, Any]:
    """Inspects open calendar widgets for month/year alignment, disabled days & check-in/out ordering."""
    parsed = parse_canonical_date(target_date_str)
    if parsed is None:
        return {"active": False, "month_matches": True, "day_unavailable": False}

    tgt_y, tgt_m, tgt_d = parsed
    # Validate check-in <= check-out ordering if both provided
    if checkin_date_str:
        ci_parsed = parse_canonical_date(checkin_date_str)
        if ci_parsed is not None and parsed < ci_parsed:
            return {
                "active": True,
                "month_matches": False,
                "day_unavailable": True,
                "reason": f"Requested checkout date '{target_date_str}' precedes check-in '{checkin_date_str}'",
                "failure_code": BrowserFailureCode.DATE_UNAVAILABLE.value,
            }

    norm = [_elem_dict(e) for e in (elements or []) if _elem_dict(e).get("visible", True)]
    cal_elems = [
        e for e in norm
        if any(
            kw in " ".join([
                str(e.get("parent_context") or ""),
                str(e.get("widget_kind") or ""),
                str(e.get("name") or ""),
                str(e.get("label") or ""),
            ]).lower()
            for kw in ("calendar", "datepicker", "date-picker", "date picker")
        )
        or (str(e.get("role") or "").lower() == "gridcell")
        or (
            "dialog" in str(e.get("parent_context") or "").lower()
            and any(k in str(e.get("parent_context") or "").lower() for k in ("date", "month", "cal"))
        )
    ]
    if not cal_elems:
        return {"active": False, "month_matches": True, "day_unavailable": False}

    # Check calendar heading text (first in parent_context / headings / visible_text)
    header_candidates: List[str] = []
    for e in cal_elems:
        if e.get("parent_context"):
            header_candidates.append(str(e["parent_context"]))
        if str(e.get("role") or "").lower() in ("heading", "status", "caption", "text"):
            header_candidates.append(f"{e.get('name', '')} {e.get('text', '')}")
    header_candidates.append(str(visible_text or "")[:800])

    vis_ym: Optional[Tuple[int, int]] = None
    vis_ym_label = ""
    for hc in header_candidates:
        ym = parse_calendar_month_year(hc)
        if ym is not None:
            vis_ym = ym
            vis_ym_label = f"{ym[0]:04d}-{ym[1]:02d}"
            break

    month_matches = True if vis_ym is None else (vis_ym == (tgt_y, tgt_m))
    nav_button: Optional[Dict[str, Any]] = None
    if vis_ym is not None and not month_matches:
        need_next = (tgt_y, tgt_m) > vis_ym
        nav_re = _NEXT_MONTH_RE if need_next else _PREV_MONTH_RE
        for e in norm:
            if str(e.get("role") or "").lower() not in ("button", "link") and str(e.get("tag") or "").lower() != "button":
                continue
            if not e.get("enabled", True):
                continue
            lbl = " ".join(str(e.get(k) or "") for k in ("name", "label", "text")).strip()
            pctx = str(e.get("parent_context") or "").lower()
            attrs = e.get("attributes") or {}
            aria_lbl = str(attrs.get("aria-label") or "")
            if (any(k in pctx for k in ("calendar", "dialog", "date")) or "month" in f"{lbl} {aria_lbl}".lower()) and nav_re.search(f"{lbl} {aria_lbl}".strip()):
                nav_button = {
                    "id": e.get("id", ""),
                    "label": (lbl or aria_lbl)[:45],
                    "direction": "next" if need_next else "prev",
                }
                break

    # Detect disabled/unavailable target day when currently viewing target month (or single-month grid)
    day_unavailable = False
    day_btn: Optional[Dict[str, Any]] = None
    if month_matches:
        day_str = str(tgt_d)
        day_pad = f"{tgt_d:02d}"
        iso_str = f"{tgt_y:04d}-{tgt_m:02d}-{tgt_d:02d}"
        for e in cal_elems:
            if str(e.get("role") or "").lower() not in ("button", "gridcell", "option"):
                continue
            txt_d = str(e.get("name") or e.get("text") or e.get("label") or "").strip()
            attrs = e.get("attributes") or {}
            data_date = str(attrs.get("data-date") or "").strip()
            is_day_match = (
                data_date == iso_str
                or txt_d == day_str
                or txt_d == day_pad
                or iso_str in txt_d
            )
            if not is_day_match:
                continue
            is_disabled = (
                not bool(e.get("enabled", True))
                or str(attrs.get("aria-disabled") or "").lower() == "true"
                or str(attrs.get("disabled") or "").lower() in ("true", "1", "disabled")
            )
            if is_disabled:
                day_unavailable = True
                break
            day_btn = {"id": e.get("id", ""), "label": txt_d or iso_str}
            break

    return {
        "active": True,
        "visible_month": vis_ym_label,
        "target_month": f"{tgt_y:04d}-{tgt_m:02d}",
        "month_matches": month_matches,
        "nav_button": nav_button,
        "day_button": day_btn,
        "day_unavailable": day_unavailable,
        "reason": f"Calendar day {target_date_str} is disabled/unavailable" if day_unavailable else "",
        "failure_code": BrowserFailureCode.DATE_UNAVAILABLE.value if day_unavailable else "",
    }


def classify_interruption(
    observation: BrowserObservation,
    *,
    goal: str = "",
    form_state: Optional[Dict[str, Any]] = None,
) -> Tuple[InterruptionCategory, Optional[Dict[str, Any]], str]:
    """Classifies dialogs, overlays, auth prompts, and CAPTCHA barriers without bypassing protections."""
    vis_txt = str(getattr(observation, "visible_text_summary", "") or "")
    title = str(getattr(observation, "title", "") or "")
    url = str(getattr(observation, "url", "") or "")
    page_type = str(getattr(observation, "page_type", "") or "").lower()
    blob = f"{title} {vis_txt[:1500]}".strip()

    # 1. CAPTCHA / anti-bot gates: NEVER dismiss or bypass (ignore bare prose inside obvious prompt-injection boxes)
    _has_inj = False
    try:
        from perception.scene_observer import _PROMPT_INJECTION_RE
        _has_inj = bool(_PROMPT_INJECTION_RE.search(blob))
    except Exception:
        _has_inj = False
    if page_type == "captcha" or (not _has_inj and _CAPTCHA_PATTERNS.search(blob)):
        return (
            InterruptionCategory.CAPTCHA_REQUIRED,
            None,
            "CAPTCHA / anti-bot challenge detected; human intervention required.",
        )

    # 2. Auth / session expiry gates (structural page_type=auth always wins; ignore injected prose alone)
    if page_type == "auth" or (not _has_inj and _AUTH_PATTERNS.search(blob)):
        return (
            InterruptionCategory.AUTH_REQUIRED,
            None,
            "Authentication or session-expired gate detected; user login required.",
        )

    dialogs = list(getattr(observation, "dialogs", None) or [])
    elems = [_elem_dict(e) for e in (getattr(observation, "interactive_elements", None) or [])]
    dlg_elems = [
        e for e in elems
        if e.get("visible", True)
        and (
            str(e.get("role") or "").lower() in ("dialog", "alertdialog")
            or any(k in str(e.get("parent_context") or "").lower() for k in ("dialog", "modal", "alert", "overlay", "banner", "cookie"))
        )
    ]
    if not dialogs and not dlg_elems:
        return (InterruptionCategory.NONE, None, "")

    dlg_text_parts = [str(d.get("title") or d.get("text") or d.get("message") or "") for d in dialogs if isinstance(d, dict)]
    dlg_text_parts.extend(
        f"{e.get('parent_context', '')} {e.get('name', '')} {e.get('text', '')}" for e in dlg_elems
    )
    dlg_blob = " ".join(dlg_text_parts).strip()

    # Re-check dialog contents for captcha/auth/consequential warnings
    if _CAPTCHA_PATTERNS.search(dlg_blob):
        return (InterruptionCategory.CAPTCHA_REQUIRED, None, "CAPTCHA dialog requires human completion.")
    if _AUTH_PATTERNS.search(dlg_blob):
        return (InterruptionCategory.AUTH_REQUIRED, None, "Authentication dialog requires user login.")
    if _CONSEQUENTIAL_PATTERNS.search(dlg_blob):
        return (
            InterruptionCategory.CONSEQUENTIAL,
            None,
            "Consequential confirmation dialog detected (payment/booking/deletion); user review required.",
        )

    # Separate task-required widget dialogs (calendar/autocomplete/location pickers)
    # from independent non-task blocking banners/cookie dialogs rendered in detached portals.
    _TASK_WIDGET_CTX_KW = ("calendar", "date", "origin", "from", "to", "dest", "location", "destination", "picker", "journey", "departure", "arrival")
    af = dict((form_state or {}).get("active_field") or {})
    task_dlg_elems = [
        e for e in dlg_elems
        if any(k in str(e.get("parent_context") or "").lower() for k in _TASK_WIDGET_CTX_KW)
        or (
            str(e.get("role") or "").lower() in ("option", "gridcell", "textbox", "combobox")
            and not _SAFE_BANNER_CTX_PATTERNS.search(str(e.get("parent_context") or ""))
        )
    ]
    non_task_dlg_elems = [e for e in dlg_elems if e not in task_dlg_elems]
    has_non_task_banner_in_dlgs = any(
        isinstance(d, dict) and _SAFE_BANNER_CTX_PATTERNS.search(
            f"{d.get('title', '')} {d.get('label', '')} {d.get('aria_label', '')} {d.get('text', '')} {d.get('message', '')}"
        )
        for d in dialogs
    )
    has_task_dialog_title = any(
        isinstance(d, dict) and any(
            k in f"{d.get('title', '')} {d.get('label', '')} {d.get('aria_label', '')} {d.get('text', '')} {d.get('message', '')}".lower()
            for k in _TASK_WIDGET_CTX_KW
        )
        for d in dialogs
    ) or any(
        any(k in f"{e.get('name', '')} {e.get('label', '')} {e.get('text', '')}".lower() for k in ("next month", "prev month", "previous month"))
        or str(e.get("role") or "").lower() in ("gridcell", "option")
        for e in elems
    )
    if (af.get("associated_options") or task_dlg_elems or has_task_dialog_title) and not any(
        _SAFE_BANNER_CTX_PATTERNS.search(f"{e.get('parent_context', '')} {e.get('name', '')} {e.get('text', '')}")
        for e in non_task_dlg_elems
    ) and not has_non_task_banner_in_dlgs:
        return (InterruptionCategory.TASK_REQUIRED, None, "Task-required widget modal is active.")

    # Look for explicit NON-consenting close/reject buttons inside benign banner/cookie/promo context.
    # NEVER auto-click "Accept Cookies" / "Accept All" / optional tracking opt-in or privacy preference changes.
    is_benign_ctx = bool(_SAFE_BANNER_CTX_PATTERNS.search(dlg_blob))
    dismiss_cand: Optional[Dict[str, Any]] = None
    has_tracking_accept_only = False
    for e in elems:
        if not e.get("visible", True) or not e.get("enabled", True):
            continue
        if str(e.get("role") or "").lower() == "link":
            continue
        btn_lbl = f"{e.get('name', '')} {e.get('label', '')} {e.get('text', '')}".strip()
        if _CONSEQUENTIAL_PATTERNS.search(btn_lbl):
            continue
        pctx_low = str(e.get("parent_context") or "").lower()
        in_dlg_or_banner = (
            e in dlg_elems
            or any(k in pctx_low for k in ("dialog", "modal", "overlay", "banner", "cookie", "consent"))
        )
        if not in_dlg_or_banner:
            continue
        if _TRACKING_CONSENT_PATTERNS.search(btn_lbl):
            has_tracking_accept_only = True
            continue
        if _PREFERRED_NON_CONSENT_PATTERNS.search(btn_lbl) and len(btn_lbl) <= 45:
            dismiss_cand = {"id": e.get("id", ""), "label": btn_lbl[:45]}
            break

    if dismiss_cand is not None and (is_benign_ctx or "close" in dismiss_cand["label"].lower() or "reject" in dismiss_cand["label"].lower() or "decline" in dismiss_cand["label"].lower()):
        return (
            InterruptionCategory.SAFE_TO_DISMISS,
            dismiss_cand,
            f"Safe non-consenting dismiss/reject ('{dismiss_cand['label']}')",
        )

    if has_tracking_accept_only:
        return (
            InterruptionCategory.CONSEQUENTIAL,
            None,
            "Cookie/tracking consent banner lacks a non-consenting reject/close option; user decision required before opting in.",
        )

    return (
        InterruptionCategory.UNRECOGNIZED,
        None,
        f"Unrecognized blocking dialog/overlay detected on '{url[:80]}'; do not blindly press Escape.",
    )


def classify_action_safety(
    action: BrowserAction,
    element: Optional[Any] = None,
    observation: Optional[BrowserObservation] = None,
) -> ActionSafetyClass:
    """Classifies a BrowserAction into idempotent, reversible, duplicate_risk, or irreversible.

    P1-C §4.1: State-dependent operations (relative scrolling, checkbox/radio toggles, focus
    changes that trigger blur/dropdown side effects, navigation, and cookie opt-ins) are NOT
    treated as blindly idempotent.
    """
    act = action.action
    if act in (
        BrowserActionType.WAIT,
        BrowserActionType.WAIT_FOR,
        BrowserActionType.EXTRACT,
        BrowserActionType.COMPLETE,
        BrowserActionType.REQUEST_USER,
    ):
        return ActionSafetyClass.IDEMPOTENT

    el_desc = ""
    el_role = ""
    el_wkind = ""
    if element is not None:
        el_desc = " ".join(
            str(getattr(element, k, "") or "") for k in ("name", "label", "text", "placeholder", "parent_context")
        )
        el_role = str(getattr(element, "role", "") or "").lower()
        el_wkind = str(getattr(element, "widget_kind", "") or "").lower()
    blob = f"{el_desc} {action.target or ''} {action.value or ''}".strip()

    if _DESTRUCTIVE_KEYWORDS_RE.search(blob):
        return ActionSafetyClass.IRREVERSIBLE

    # Accepting optional tracking cookies or changing privacy/account settings is consequential (no blind auto-accept)
    if _TRACKING_CONSENT_PATTERNS.search(blob):
        return ActionSafetyClass.DUPLICATE_RISK

    # Relative scrolling, focus transitions, toggles, and navigation are state-dependent (reversible, not idempotent)
    if act in (
        BrowserActionType.SCROLL,
        BrowserActionType.FOCUS,
        BrowserActionType.CHECK,
        BrowserActionType.UNCHECK,
        BrowserActionType.NAVIGATE,
        BrowserActionType.REFRESH,
    ):
        return ActionSafetyClass.REVERSIBLE

    if el_role in ("checkbox", "radio", "switch") or el_wkind in ("checkbox", "radio"):
        return ActionSafetyClass.REVERSIBLE

    if act == BrowserActionType.SUBMIT or (
        act in (BrowserActionType.CLICK, BrowserActionType.PRESS, BrowserActionType.PRESS_KEY)
        and _DUPLICATE_RISK_RE.search(blob)
    ):
        # Benign search/filter/sort/month-nav/reject/close clicks remain reversible
        if re.search(r"\b(?:search|filter|sort|find|next month|prev(?:ious)? month|close|dismiss|reject optional|reject all|decline)\b", blob, re.IGNORECASE):
            return ActionSafetyClass.REVERSIBLE
        return ActionSafetyClass.DUPLICATE_RISK

    return ActionSafetyClass.REVERSIBLE


def build_action_execution_policy(
    action: BrowserAction,
    element: Optional[Any] = None,
    observation: Optional[BrowserObservation] = None,
    form_state: Optional[Dict[str, Any]] = None,
) -> ActionExecutionPolicy:
    """Builds the P1-B precondition/transition/wait/verification/retry policy for an action."""
    safety = classify_action_safety(action, element=element, observation=observation)
    act_val = action.action.value
    el_wk = str(getattr(element, "widget_kind", "") or "").lower() if element is not None else ""
    el_role = str(getattr(element, "role", "") or "").lower() if element is not None else ""
    ac_like = (
        el_wk == "typeahead_combobox"
        or el_role == "combobox"
        or bool(getattr(element, "aria_autocomplete", "") if element is not None else "")
        or bool(getattr(element, "aria_controls", "") if element is not None else "")
    )
    if action.action in (BrowserActionType.TYPE, BrowserActionType.FILL):
        return ActionExecutionPolicy(
            action_type=act_val,
            safety_class=safety,
            expected_transition="suggestions_visible_or_value_entered" if ac_like else "field_value_committed",
            wait_condition="suggestions_or_empty" if ac_like else "value_settled",
            wait_timeout_ms=1600 if ac_like else 400,
            verification_method="dom_value_or_options",
            allow_blind_retry=(safety in (ActionSafetyClass.IDEMPOTENT, ActionSafetyClass.REVERSIBLE)),
            max_retries=2,
        )
    if action.action in (BrowserActionType.CLICK, BrowserActionType.SUBMIT):
        is_opt = (el_wk == "option" or el_role == "option")
        return ActionExecutionPolicy(
            action_type=act_val,
            safety_class=safety,
            expected_transition="option_committed_or_popup_closed" if is_opt else "dom_loading_settled_or_navigated",
            wait_condition="option_commit_settled" if is_opt else "loading_settled",
            wait_timeout_ms=1200 if is_opt else 2200,
            verification_method="post_observation_diff",
            allow_blind_retry=(safety in (ActionSafetyClass.IDEMPOTENT, ActionSafetyClass.REVERSIBLE)),
            max_retries=0 if safety in (ActionSafetyClass.DUPLICATE_RISK, ActionSafetyClass.IRREVERSIBLE) else 2,
        )
    if action.action in (BrowserActionType.NAVIGATE, BrowserActionType.REFRESH):
        return ActionExecutionPolicy(
            action_type=act_val,
            safety_class=ActionSafetyClass.REVERSIBLE,
            expected_transition="url_and_content_ready",
            wait_condition="loading_settled",
            wait_timeout_ms=3000,
            verification_method="url_and_dom_ready",
            allow_blind_retry=True,
            max_retries=2,
        )
    return ActionExecutionPolicy(
        action_type=act_val,
        safety_class=safety,
        expected_transition="state_preserved_or_updated",
        wait_condition="loading_settled" if action.action == BrowserActionType.WAIT else "none",
        wait_timeout_ms=1200 if action.action == BrowserActionType.WAIT else 250,
        verification_method="post_observation_diff",
        allow_blind_retry=(safety in (ActionSafetyClass.IDEMPOTENT, ActionSafetyClass.REVERSIBLE)),
        max_retries=2 if safety in (ActionSafetyClass.IDEMPOTENT, ActionSafetyClass.REVERSIBLE) else 0,
    )


def normalize_failure_code(error_text: str, *, context_category: str = "") -> BrowserFailureCode:
    """Maps raw driver/validation errors onto SAM's normalized BrowserFailureCode taxonomy."""
    low = f"{error_text} {context_category}".lower()
    if "captcha" in low:
        return BrowserFailureCode.CAPTCHA_REQUIRED
    if "session_expired" in low or "session expired" in low:
        return BrowserFailureCode.SESSION_EXPIRED
    if "auth" in low or "login" in low or "sign in" in low:
        return BrowserFailureCode.AUTHENTICATION_REQUIRED
    if "date_unavailable" in low or "unavailable date" in low or "disabled/unavailable" in low or "precedes check-in" in low:
        return BrowserFailureCode.DATE_UNAVAILABLE
    if "pending_autocomplete" in low or "autocomplete_pending" in low:
        return BrowserFailureCode.AUTOCOMPLETE_PENDING
    if "option_selection_required" in low or "selection_not_committed" in low or "did not commit" in low:
        return BrowserFailureCode.SELECTION_NOT_COMMITTED
    if "target_not_editable" in low or "clickable_trigger" in low:
        return BrowserFailureCode.TARGET_NOT_EDITABLE
    if "tab_mismatch" in low or "tab_changed" in low:
        return BrowserFailureCode.TAB_CHANGED
    if "frame" in low and ("detached" in low or "changed" in low):
        return BrowserFailureCode.FRAME_CHANGED
    if "stale" in low or "epoch" in low or "unexpected navigation" in low or "count_mismatch" in low:
        return BrowserFailureCode.STALE_SNAPSHOT
    if "ambiguous" in low or "clarification" in low:
        return BrowserFailureCode.AMBIGUOUS_TARGET
    if "occluded" in low or "intercepts pointer" in low or "modal" in low or "dialog" in low:
        return BrowserFailureCode.MODAL_BLOCKING
    if "navigation" in low and "timeout" in low:
        return BrowserFailureCode.NAVIGATION_TIMEOUT
    if "loading" in low or "timeout" in low:
        return BrowserFailureCode.LOADING_TIMEOUT
    if "outcome_unknown" in low:
        return BrowserFailureCode.OUTCOME_UNKNOWN
    if "not found" in low or "missing" in low or "invented" in low:
        return BrowserFailureCode.TARGET_NOT_FOUND
    return BrowserFailureCode.POSTCONDITION_NOT_MET


def wait_for_semantic_transition(
    ctrl: Any,
    condition: str,
    *,
    timeout_s: float = 1.6,
    poll_interval_s: float = 0.08,
    safety_generation: Optional[int] = None,
    cancellation_token: Optional[Any] = None,
    browser_session_id: str = "",
) -> Tuple[bool, str]:
    """Bounded, safety-interruptible SPA readiness observer running on serialized Playwright thread.

    NEVER calls page.aria_snapshot().
    """
    deadline = time.monotonic() + max(0.05, float(timeout_s))
    cond = str(condition or "loading_settled").lower()
    while time.monotonic() <= deadline:
        if cancellation_token is not None and bool(getattr(cancellation_token, "is_cancelled", False)):
            return False, "CANCELLED"
        if safety_generation is not None:
            try:
                from security.safety_controller import get_safety_controller
                auth = get_safety_controller().authorize_dispatch(
                    task_id=browser_session_id,
                    is_foreground_gui=True,
                    expected_safety_generation=safety_generation,
                )
            except Exception as exc:
                logger.warning(f"[DYNAMIC_UI][WAIT] Safety check error: {exc}")
                auth = None
            if auth is not None and not getattr(auth, "allowed", True):
                return False, f"SAFETY_BLOCKED:{getattr(auth, 'reason', 'stopped')}"

        def _probe_dom() -> Tuple[bool, str]:
            pg = ctrl._get_active_page() if hasattr(ctrl, "_get_active_page") else None
            if pg is None:
                return True, "no_page"
            res = pg.evaluate(
                """(cond) => {
                    const isVis = (el) => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const st = window.getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
                    };
                    const busyEls = Array.from(document.querySelectorAll("[aria-busy='true'], .loading, .spinner, .skeleton, [data-loading='true']"));
                    const stillLoading = busyEls.some(isVis);
                    const optSel = "[role='option'], [role='listbox'] > *, [class*='suggest'] li, [class*='suggest'] > *, .suggest-item, [class*='autocomplete'] li, [class*='autocomplete'] > *";
                    const hasOpts = Array.from(document.querySelectorAll(optSel)).some(isVis);
                    const bodyLow = ((document.body && document.body.innerText) || '').slice(0, 1800).toLowerCase();
                    const noResults = /\\b(?:no\\s+(?:results?|matches?|suggestions?|options?|buses?|trains?|flights?)\\s*(?:found|available)|invalid location)\\b/.test(bodyLow);
                    const hasLoadingText = /\\b(?:loading\\.\\.\\.|please wait|fetching suggestions)\\b/.test(bodyLow);
                    if (cond === 'suggestions_or_empty') {
                        if (hasOpts) return {ready: true, reason: 'options_visible'};
                        if (!stillLoading && !hasLoadingText && noResults) return {ready: true, reason: 'empty_results_observed'};
                        return {ready: false, reason: 'waiting_suggestions'};
                    }
                    if (!stillLoading && !hasLoadingText) {
                        return {ready: true, reason: 'loading_settled'};
                    }
                    return {ready: false, reason: 'loading_in_progress'};
                }""",
                cond,
            )
            if isinstance(res, dict):
                return bool(res.get("ready", False)), str(res.get("reason", "unknown"))
            return True, "probe_complete"

        try:
            ready, reason = ctrl.run_on_thread(_probe_dom)
            if ready:
                return True, reason
        except Exception:
            return False, "probe_error"
        time.sleep(min(poll_interval_s, max(0.02, deadline - time.monotonic())))
    return False, f"timeout:{cond}"


class DynamicUIStateTracker:
    """Deterministic runtime tracker enriching semantic form/dialog/calendar/loading states per observation."""

    def evaluate(
        self,
        *,
        task_context: BrowserTaskContext,
        observation: BrowserObservation,
        form_state: Dict[str, Any],
        safety_generation: int = 0,
    ) -> DynamicUIStateSnapshot:
        """Builds an immutable DynamicUIStateSnapshot anchored to current observation & safety epochs."""
        elems = [_elem_dict(e) for e in (getattr(observation, "interactive_elements", None) or [])]
        vis_text = str(getattr(observation, "visible_text_summary", "") or "")
        vis_low = vis_text.lower()
        vars_d = dict(getattr(task_context, "variables", None) or {})
        last_action = dict(getattr(task_context, "last_action", None) or {})
        active_fld = dict((form_state or {}).get("active_field") or {})
        field_lc = dict((form_state or {}).get("field_lifecycle") or {})

        # 1. Generic non-travel autocomplete detection (supports any combobox/searchbox even without origin/dest variables)
        last_act_kind = str(last_action.get("action") or "").lower()
        last_act_tgt = str(last_action.get("target") or "")
        has_vis_options = any(
            e.get("visible", True) and (str(e.get("widget_kind") or "").lower() == "option" or str(e.get("role") or "").lower() == "option")
            for e in elems
        )
        no_results_seen = bool(_NO_RESULTS_PATTERNS.search(vis_low))
        loading_in_progress = bool(_LOADING_PATTERNS.search(vis_low))

        # 2. Calendar month/year and disabled-day check when 'date' or 'checkout' variable is present
        date_val = str(vars_d.get("date") or vars_d.get("travel_date") or vars_d.get("journey_date") or vars_d.get("checkin_date") or "").strip()
        cal_state: Dict[str, Any] = {}
        if date_val:
            cal_state = evaluate_calendar_state(elems, vis_text, date_val)
            if cal_state.get("active") and cal_state.get("day_unavailable") and "date" in field_lc:
                field_lc["date"]["lifecycle_state"] = FieldLifecycleState.UNAVAILABLE_OR_ERROR.value
                field_lc["date"]["status"] = "UNSATISFIED"
                field_lc["date"]["unavailable_reason"] = str(cal_state.get("reason") or "Requested date unavailable")

        # Mark active autocomplete slot UNAVAILABLE_OR_ERROR if explicit empty/invalid results appeared after typing
        af_slot = str(active_fld.get("slot") or "")
        if (
            af_slot
            and af_slot in field_lc
            and field_lc[af_slot].get("lifecycle_state") in (
                FieldLifecycleState.PENDING_SUGGESTIONS.value,
                FieldLifecycleState.TEXT_ENTERED_UNCOMMITTED.value,
            )
            and no_results_seen
            and not has_vis_options
            and not loading_in_progress
        ):
            field_lc[af_slot]["lifecycle_state"] = FieldLifecycleState.UNAVAILABLE_OR_ERROR.value
            field_lc[af_slot]["unavailable_reason"] = "No matching autocomplete suggestions available"

        # Detect generic unfamiliar combobox if no fixed slots existed
        if not field_lc and (last_act_kind in ("type", "fill") or has_vis_options):
            for e in elems:
                eid = str(e.get("id") or "")
                is_ac = bool(
                    str(e.get("widget_kind") or "").lower() == "typeahead_combobox"
                    or str(e.get("role") or "").lower() == "combobox"
                    or e.get("aria_autocomplete")
                    or e.get("aria_controls")
                )
                if is_ac and (eid == last_act_tgt or has_vis_options):
                    lc = FieldLifecycleState.OPTIONS_AVAILABLE.value if has_vis_options else (
                        FieldLifecycleState.UNAVAILABLE_OR_ERROR.value if no_results_seen else FieldLifecycleState.PENDING_SUGGESTIONS.value
                    )
                    field_lc["autocomplete"] = {
                        "slot": "autocomplete",
                        "target_id": eid,
                        "widget_kind": e.get("widget_kind", "typeahead_combobox"),
                        "is_autocomplete": True,
                        "entered_value": str(e.get("value") or last_action.get("value") or ""),
                        "committed_value": "",
                        "editable": bool(e.get("editable", True)),
                        "lifecycle_state": lc,
                        "status": "UNSATISFIED",
                    }
                    active_fld = dict(field_lc["autocomplete"])
                    break

        inter_cat, _, inter_reason = classify_interruption(
            observation,
            goal=str(getattr(task_context, "goal", "") or ""),
            form_state=form_state,
        )

        # Build immutable widget tuples
        widgets: List[DynamicWidgetState] = []
        obs_epoch = int(getattr(observation, "document_epoch", 0) or 0)
        for sl, entry in field_lc.items():
            lc_raw = str(entry.get("lifecycle_state") or FieldLifecycleState.DISCOVERED.value)
            try:
                lc_enum = FieldLifecycleState(lc_raw)
            except ValueError:
                lc_enum = FieldLifecycleState.DISCOVERED
            opts_cnt = len(entry.get("associated_options") or [])
            widgets.append(
                DynamicWidgetState(
                    slot=str(sl),
                    widget_kind=str(entry.get("widget_kind") or ""),
                    target_id=str(entry.get("target_id") or ""),
                    lifecycle_state=lc_enum,
                    required_value=str(entry.get("required_value") or ""),
                    entered_value=str(entry.get("entered_value") or ""),
                    committed_value=str(entry.get("committed_value") or ""),
                    canonical_value=str(entry.get("required_value") or ""),
                    editable=bool(entry.get("editable", False)),
                    focus_owned=(str(active_fld.get("slot") or "") == str(sl)),
                    suggestions_loading=(lc_enum == FieldLifecycleState.PENDING_SUGGESTIONS),
                    suggestions_visible=(opts_cnt > 0 or lc_enum == FieldLifecycleState.OPTIONS_AVAILABLE),
                    options_count=opts_cnt,
                    invalidated=bool(entry.get("invalidated", False)),
                    unavailable_reason=str(entry.get("unavailable_reason") or ""),
                    calendar_visible_month=str(cal_state.get("visible_month") or "") if sl == "date" else "",
                    safety_generation=int(safety_generation),
                    observation_epoch=obs_epoch,
                )
            )

        page_type = str(getattr(observation, "page_type", "") or "").lower()
        return DynamicUIStateSnapshot(
            browser_session_id=str(getattr(observation, "browser_session_id", "") or getattr(task_context, "browser_session_id", "") or ""),
            tab_id=str(getattr(observation, "tab_id", "") or getattr(task_context, "active_tab_id", "") or ""),
            frame_id=str(getattr(observation, "document_id", "") or ""),
            observation_id=str(getattr(observation, "observation_id", "") or ""),
            observation_epoch=obs_epoch,
            safety_generation=int(safety_generation),
            url=str(getattr(observation, "url", "") or ""),
            active_slot=str(active_fld.get("slot") or ""),
            active_target_id=str(active_fld.get("target_id") or ""),
            dialog_open=bool(inter_cat != InterruptionCategory.NONE),
            interruption_category=inter_cat,
            interruption_reason=inter_reason,
            loading_in_progress=loading_in_progress,
            navigation_in_progress=bool(getattr(observation, "loading_state", "") == "loading"),
            results_ready=(page_type == "search_results" and not loading_in_progress),
            submission_ready=bool((form_state or {}).get("submission_ready", True)),
            widget_states=tuple(widgets),
        )


__all__ = [
    "DynamicUIStateTracker",
    "parse_canonical_date",
    "parse_calendar_month_year",
    "evaluate_calendar_state",
    "classify_interruption",
    "classify_action_safety",
    "build_action_execution_policy",
    "normalize_failure_code",
    "wait_for_semantic_transition",
]
