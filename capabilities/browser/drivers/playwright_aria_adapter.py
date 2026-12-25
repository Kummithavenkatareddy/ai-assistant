"""Isolated Playwright 1.60.0 Native ARIA Snapshot & `aria-ref=` Compatibility Adapter (Phase P1-A).

Design & Security Boundaries:
1. Isolates Playwright's internal `aria_snapshot(mode="ai", boxes=True)` and `aria-ref=eN` / `aria-ref=fKeN`
   behind a single compatibility boundary with feature-flag rollback (`SAM_USE_PLAYWRIGHT_ARIA_REF`).
2. Never exposes raw `aria-ref=` selectors or YAML internals to LLM agents/planners; models continue seeing
   only SAM's observation-scoped semantic identifiers (`obs_N_eK`).
3. Establishes ONE authoritative snapshot owner per `(browser_session_id, page_id)` (`AuthoritativeAriaSnapshotRegistry`)
   because Playwright overwrites its internal reference cache on ANY subsequent `aria_snapshot()` call.
4. Associates lightweight read-only DOM enrichment (`readonly`, `disabled`, `contenteditable`, `aria-*`, focus,
   values, form association, `required`, `widget_kind`, `clickable_trigger`, `data-state`, occlusion) cleanly;
   marks ambiguous or unassociated enrichment explicitly `"unknown"` instead of guessing.
5. Enforces pre-dispatch safety generation, epoch/session/tab/URL verification, Playwright actionability,
   and CSS-pixel screenshot alignment without `force=True` or silent coordinate downgrades.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from contracts.browser import (
    BrowserObservation,
    SemanticDOM,
    SemanticElement,
)
from logs.logger import logger

SENSITIVE_FIELD_RE = re.compile(
    r"(password|passwd|pwd|token|secret|cvv|cvc|credit_card|card_num|auth_code)",
    re.IGNORECASE,
)

# Interactive ARIA roles that map cleanly to SAM SemanticElements
INTERACTIVE_AX_ROLES: frozenset[str] = frozenset({
    "button",
    "textbox",
    "searchbox",
    "combobox",
    "listbox",
    "option",
    "link",
    "checkbox",
    "radio",
    "menuitem",
    "menuitemcheckbox",
    "menuitemradio",
    "tab",
    "switch",
    "spinbutton",
    "slider",
    "gridcell",
    "treeitem",
})

STRUCTURAL_AX_ROLES: frozenset[str] = frozenset({
    "main",
    "navigation",
    "region",
    "section",
    "dialog",
    "alertdialog",
    "alert",
    "form",
    "heading",
    "banner",
    "contentinfo",
    "complementary",
    "search",
    "table",
    "row",
    "list",
    "iframe",
    "group",
    "tabpanel",
})

NOISE_WRAPPER_ROLES: frozenset[str] = frozenset({
    "generic",
    "none",
    "presentation",
    "div",
    "span",
    "paragraph",
})

# Regex for parsing Playwright aria_snapshot(mode="ai", boxes=True) node lines
_AX_LINE_RE = re.compile(
    r"^(?P<indent>\s*)-\s+(?P<role>[a-zA-Z0-9_-]+)"
    r"(?:\s+\"(?P<name>(?:[^\"\\]|\\.)*)\")?"
    r"(?P<tail>.*)$"
)
_REF_RE = re.compile(r"\[ref=(?P<ref>(?:f\d+)?e\d+)\]")
_BOX_RE = re.compile(r"\[box=(?P<x>-?\d+(?:\.\d+)?),(?P<y>-?\d+(?:\.\d+)?),(?P<w>-?\d+(?:\.\d+)?),(?P<h>-?\d+(?:\.\d+)?)\]")
_BRACKET_FLAG_RE = re.compile(r"\[([a-zA-Z0-9_-]+(?:=[^\]]+)?)\]")


def _freeze_mapping(d: Optional[Mapping[str, Any]]) -> Tuple[Tuple[str, str], ...]:
    if not d:
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in d.items()))


@dataclass(frozen=True)
class ParsedAriaNode:
    """Single parsed node from Playwright `aria_snapshot(mode='ai', boxes=True)`."""

    indent: int
    role: str
    accessible_name: str
    native_ref: str = ""
    frame_context: str = "main"
    bbox: Optional[Tuple[Tuple[str, float], ...]] = None
    flags: Tuple[str, ...] = ()
    inline_value: str = ""
    parent_context: str = ""
    url_hint: str = ""
    placeholder_hint: str = ""

    def bbox_dict(self) -> Optional[Dict[str, float]]:
        if not self.bbox:
            return None
        return {k: float(v) for k, v in self.bbox}


@dataclass(frozen=True)
class NativeAriaElementBinding:
    """Immutable ephemeral binding between SAM `obs_N_eK` and Playwright `aria-ref=eN`."""

    sam_element_id: str
    native_ref: str
    observation_id: str
    snapshot_generation: int
    browser_session_id: str
    page_id: str
    tab_id: str
    frame_context: str
    role: str
    accessible_name: str
    dom_attrs: Tuple[Tuple[str, str], ...]
    bbox: Optional[Tuple[Tuple[str, float], ...]]
    fingerprint: str
    safety_generation: Optional[int]
    document_id: str = ""
    dom_enrichment_status: str = "unknown"  # matched | unknown


@dataclass(frozen=True)
class NativeSnapshotEpoch:
    """Authoritative single-owner snapshot state for a `(browser_session_id, page_id)`."""

    snapshot_generation: int
    observation_id: str
    browser_session_id: str
    page_id: str
    tab_id: str
    url: str
    document_id: str
    document_epoch: int
    safety_generation: Optional[int]
    captured_monotonic: float
    bindings_by_sam_id: Mapping[str, NativeAriaElementBinding] = field(default_factory=dict)
    valid: bool = True


class AuthoritativeAriaSnapshotRegistry:
    """Single authoritative snapshot owner preventing accidental Playwright ref-map clobbering."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._generation_counter: int = 0
        self._active_by_key: Dict[Tuple[str, str], NativeSnapshotEpoch] = {}
        self._active_snapshot_owners: Dict[Tuple[str, str], str] = {}

    @staticmethod
    def _key(browser_session_id: str, page_id: str) -> Tuple[str, str]:
        return (str(browser_session_id or "default"), str(page_id or "page_main"))

    def register_snapshot(
        self,
        *,
        observation_id: str,
        browser_session_id: str,
        page_id: str,
        tab_id: str,
        url: str,
        document_id: str,
        document_epoch: int,
        safety_generation: Optional[int],
        bindings: List[NativeAriaElementBinding],
        owner_tag: str = "BrowserTaskManager",
    ) -> NativeSnapshotEpoch:
        key = self._key(browser_session_id, page_id)
        norm_url = (url or "").split("#", 1)[0]
        with self._lock:
            self._generation_counter += 1
            gen = self._generation_counter
            finalized: Dict[str, NativeAriaElementBinding] = {}
            for b in bindings:
                updated = NativeAriaElementBinding(
                    sam_element_id=b.sam_element_id,
                    native_ref=b.native_ref,
                    observation_id=observation_id,
                    snapshot_generation=gen,
                    browser_session_id=browser_session_id,
                    page_id=page_id,
                    tab_id=tab_id,
                    frame_context=b.frame_context,
                    role=b.role,
                    accessible_name=b.accessible_name,
                    dom_attrs=b.dom_attrs,
                    bbox=b.bbox,
                    fingerprint=b.fingerprint,
                    safety_generation=safety_generation,
                    document_id=document_id,
                    dom_enrichment_status=b.dom_enrichment_status,
                )
                finalized[b.sam_element_id] = updated
            epoch = NativeSnapshotEpoch(
                snapshot_generation=gen,
                observation_id=observation_id,
                browser_session_id=browser_session_id,
                page_id=page_id,
                tab_id=tab_id,
                url=norm_url,
                document_id=document_id,
                document_epoch=int(document_epoch or 0),
                safety_generation=safety_generation,
                captured_monotonic=time.monotonic(),
                bindings_by_sam_id=finalized,
                valid=True,
            )
            self._active_by_key[key] = epoch
            self._active_snapshot_owners[key] = owner_tag
            return epoch

    def invalidate_page(
        self,
        *,
        browser_session_id: str = "",
        page_id: str = "",
        reason: str = "navigation_or_mutation",
    ) -> int:
        with self._lock:
            count = 0
            for key, epoch in list(self._active_by_key.items()):
                sess_match = (not browser_session_id) or (key[0] == browser_session_id)
                page_match = (not page_id) or (key[1] == page_id)
                if sess_match and page_match and epoch.valid:
                    self._active_by_key[key] = NativeSnapshotEpoch(
                        snapshot_generation=epoch.snapshot_generation,
                        observation_id=epoch.observation_id,
                        browser_session_id=epoch.browser_session_id,
                        page_id=epoch.page_id,
                        tab_id=epoch.tab_id,
                        url=epoch.url,
                        document_id=epoch.document_id,
                        document_epoch=epoch.document_epoch,
                        safety_generation=epoch.safety_generation,
                        captured_monotonic=epoch.captured_monotonic,
                        bindings_by_sam_id=epoch.bindings_by_sam_id,
                        valid=False,
                    )
                    count += 1
            if count:
                logger.debug(f"[ARIA_SNAPSHOT_REGISTRY] Invalidated {count} epoch(s): {reason}")
            return count

    def get_current_epoch(self, *, browser_session_id: str, page_id: str) -> Optional[NativeSnapshotEpoch]:
        key = self._key(browser_session_id, page_id)
        with self._lock:
            return self._active_by_key.get(key)

    def resolve_binding(
        self,
        sam_element_id: str,
        *,
        browser_session_id: str,
        page_id: str,
        expected_observation_id: str = "",
        expected_snapshot_generation: Optional[int] = None,
        expected_tab_id: str = "",
        expected_url: str = "",
    ) -> Tuple[Optional[NativeAriaElementBinding], str]:
        """Resolves a SAM element ID ONLY if its snapshot epoch is current & uninvalidated."""
        key = self._key(browser_session_id, page_id)
        with self._lock:
            epoch = self._active_by_key.get(key)
        if epoch is None:
            return None, "NO_ACTIVE_ARIA_SNAPSHOT"
        if not epoch.valid:
            return None, "STALE_ARIA_SNAPSHOT_INVALIDATED"
        if expected_snapshot_generation is not None and int(expected_snapshot_generation) != epoch.snapshot_generation:
            return None, (
                f"STALE_SNAPSHOT_GENERATION: action generation {expected_snapshot_generation} "
                f"!= current {epoch.snapshot_generation}"
            )
        if expected_observation_id and expected_observation_id != epoch.observation_id:
            return None, (
                f"STALE_OBSERVATION_ID: expected '{expected_observation_id}', "
                f"current is '{epoch.observation_id}'"
            )
        if expected_tab_id and epoch.tab_id and expected_tab_id != epoch.tab_id:
            return None, f"TAB_MISMATCH: expected '{expected_tab_id}', current '{epoch.tab_id}'"
        exp_url_clean = (expected_url or "").split("#", 1)[0]
        if exp_url_clean and epoch.url and exp_url_clean != epoch.url:
            return None, f"NAVIGATION_STALE_SNAPSHOT: page '{exp_url_clean}' != epoch '{epoch.url}'"

        binding = epoch.bindings_by_sam_id.get(sam_element_id)
        if binding is None:
            return None, f"ELEMENT_NOT_IN_CURRENT_SNAPSHOT: '{sam_element_id}'"
        return binding, "OK"

    def alias_reused_observation(
        self,
        *,
        old_obs_id: str,
        new_obs_id: str,
        browser_session_id: str = "",
        page_id: str = "",
    ) -> bool:
        """Updates observation_id + element IDs in place WITHOUT bumping Playwright ref cache."""
        with self._lock:
            for key, epoch in list(self._active_by_key.items()):
                if not epoch.valid:
                    continue
                if browser_session_id and key[0] != browser_session_id:
                    continue
                if page_id and key[1] != page_id:
                    continue
                if epoch.observation_id != old_obs_id:
                    continue
                new_map: Dict[str, NativeAriaElementBinding] = {}
                old_prefix = f"{old_obs_id}_"
                for eid, b in epoch.bindings_by_sam_id.items():
                    if old_prefix and eid.startswith(old_prefix):
                        new_eid = f"{new_obs_id}_{eid[len(old_prefix):]}"
                    else:
                        new_eid = eid
                    new_map[new_eid] = NativeAriaElementBinding(
                        sam_element_id=new_eid,
                        native_ref=b.native_ref,
                        observation_id=new_obs_id,
                        snapshot_generation=b.snapshot_generation,
                        browser_session_id=b.browser_session_id,
                        page_id=b.page_id,
                        tab_id=b.tab_id,
                        frame_context=b.frame_context,
                        role=b.role,
                        accessible_name=b.accessible_name,
                        dom_attrs=b.dom_attrs,
                        bbox=b.bbox,
                        fingerprint=b.fingerprint,
                        safety_generation=b.safety_generation,
                        document_id=b.document_id,
                        dom_enrichment_status=b.dom_enrichment_status,
                    )
                self._active_by_key[key] = NativeSnapshotEpoch(
                    snapshot_generation=epoch.snapshot_generation,
                    observation_id=new_obs_id,
                    browser_session_id=epoch.browser_session_id,
                    page_id=epoch.page_id,
                    tab_id=epoch.tab_id,
                    url=epoch.url,
                    document_id=epoch.document_id,
                    document_epoch=epoch.document_epoch,
                    safety_generation=epoch.safety_generation,
                    captured_monotonic=epoch.captured_monotonic,
                    bindings_by_sam_id=new_map,
                    valid=True,
                )
                return True
        return False

    def clear_all(self) -> None:
        with self._lock:
            self._active_by_key.clear()
            self._active_snapshot_owners.clear()


_SNAPSHOT_REGISTRY = AuthoritativeAriaSnapshotRegistry()


def get_aria_snapshot_registry() -> AuthoritativeAriaSnapshotRegistry:
    return _SNAPSHOT_REGISTRY


def _compute_page_id(page: Any) -> str:
    if page is None:
        return "page_main"
    return f"pg_{id(page)}"


def parse_playwright_aria_snapshot(
    raw_yaml: str,
    *,
    max_normalized_chars: int = 4000,
) -> Tuple[List[ParsedAriaNode], str, str, int]:
    """Parses Playwright 1.60.0 `aria_snapshot(mode='ai', boxes=True)` tree.

    Returns:
      (parsed_nodes, bounded_normalized_yaml, ultra_compact_outline, pruned_noise_lines)
    """
    nodes: List[ParsedAriaNode] = []
    if not raw_yaml:
        return nodes, "", "", 0

    ctx_stack: List[Tuple[int, str]] = []
    norm_lines: List[str] = []
    compact_lines: List[str] = []
    pruned_noise = 0

    lines = str(raw_yaml).splitlines()
    for raw_line in lines:
        stripped_s = raw_line.strip()
        if not stripped_s or stripped_s.startswith("#"):
            continue

        indent_len = len(raw_line) - len(raw_line.lstrip(" "))
        while ctx_stack and ctx_stack[-1][0] >= indent_len:
            ctx_stack.pop()

        # Metadata lines such as `- /url: ...` or `- /placeholder: ...` attach to last node
        if stripped_s.startswith("- /"):
            if nodes:
                meta_txt = stripped_s[3:].strip()
                prev = nodes[-1]
                if meta_txt.startswith("url:"):
                    nodes[-1] = ParsedAriaNode(
                        **{**prev.__dict__, "url_hint": meta_txt.split(":", 1)[1].strip().strip('"')[:200]}
                    )
                elif meta_txt.startswith("placeholder:"):
                    nodes[-1] = ParsedAriaNode(
                        **{**prev.__dict__, "placeholder_hint": meta_txt.split(":", 1)[1].strip().strip('"')[:120]}
                    )
            continue

        m = _AX_LINE_RE.match(raw_line)
        if not m:
            # Literal text child line inside dialog/section (redact potential secrets)
            clean_t = stripped_s[:160]
            if SENSITIVE_FIELD_RE.search(clean_t):
                clean_t = "[REDACTED]"
            if len(norm_lines) < 220 and sum(len(x) + 1 for x in norm_lines) < max_normalized_chars:
                norm_lines.append(" " * min(indent_len, 16) + clean_t)
            continue

        role = str(m.group("role") or "").strip().lower()
        name_raw = str(m.group("name") or "").replace('\\"', '"').strip()
        tail = str(m.group("tail") or "")

        ref_m = _REF_RE.search(tail)
        native_ref = ref_m.group("ref") if ref_m else ""
        frame_ctx = "main"
        if native_ref.startswith("f"):
            fm = re.match(r"^(f\d+)e\d+$", native_ref)
            if fm:
                frame_ctx = fm.group(1)

        box_m = _BOX_RE.search(tail)
        bbox_frozen: Optional[Tuple[Tuple[str, float], ...]] = None
        if box_m:
            bbox_frozen = (
                ("x", float(box_m.group("x"))),
                ("y", float(box_m.group("y"))),
                ("width", float(box_m.group("w"))),
                ("height", float(box_m.group("h"))),
            )

        flags: List[str] = []
        for f_raw in _BRACKET_FLAG_RE.findall(tail):
            if f_raw.startswith("ref=") or f_raw.startswith("box="):
                continue
            flags.append(f_raw.lower())

        inline_val = ""
        colon_idx = tail.rfind(":")
        if colon_idx != -1:
            after_c = tail[colon_idx + 1 :].strip()
            if after_c and not after_c.startswith("["):
                inline_val = after_c.strip().strip('"')
                if SENSITIVE_FIELD_RE.search(name_raw) or SENSITIVE_FIELD_RE.search(inline_val):
                    inline_val = "[REDACTED]"

        if role in ("section", "region", "dialog", "alertdialog", "form", "navigation", "main", "heading", "iframe", "group", "table", "row", "listitem") and name_raw:
            ctx_stack.append((indent_len, name_raw[:64]))

        parent_ctx = " > ".join(lbl for _, lbl in ctx_stack[:-1] if lbl) if (ctx_stack and ctx_stack[-1][0] == indent_len) else " > ".join(lbl for _, lbl in ctx_stack if lbl)

        is_interactive = (role in INTERACTIVE_AX_ROLES) and bool(native_ref)
        is_structural = role in STRUCTURAL_AX_ROLES
        is_noise = (role in NOISE_WRAPPER_ROLES) and not is_interactive and not name_raw and not flags

        if is_noise:
            pruned_noise += 1
            continue

        node = ParsedAriaNode(
            indent=indent_len,
            role=role,
            accessible_name=name_raw,
            native_ref=native_ref,
            frame_context=frame_ctx,
            bbox=bbox_frozen,
            flags=tuple(flags),
            inline_value=inline_val,
            parent_context=parent_ctx[:120],
        )
        nodes.append(node)

        # Build compact normalized outline (stripping [ref=...] & [box=...] so LLM never confuses native refs!)
        safe_name = "[REDACTED]" if SENSITIVE_FIELD_RE.search(name_raw) else name_raw[:100]
        flag_str = " ".join(f"[{fl}]" for fl in flags if fl in ("disabled", "expanded", "checked", "selected", "required", "readonly", "pressed", "active"))
        val_str = f': "{inline_val[:40]}"' if inline_val else ""
        n_line = f"{' ' * min(indent_len, 16)}- {role}"
        if safe_name:
            n_line += f' "{safe_name}"'
        if flag_str:
            n_line += f" {flag_str}"
        if val_str:
            n_line += val_str
        if sum(len(x) + 1 for x in norm_lines) < max_normalized_chars:
            norm_lines.append(n_line[:220])
        if (is_interactive or is_structural) and sum(len(x) + 1 for x in compact_lines) < 2200:
            compact_lines.append(n_line[:200])

    return nodes, "\n".join(norm_lines), "\n".join(compact_lines), pruned_noise


_DOM_ENRICHMENT_JS = r"""() => {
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
        return r.width > 0 && r.height > 0;
    }

    function getAccName(el) {
        const aria = (el.getAttribute('aria-label') || '').trim();
        if (aria) return aria;
        const lblBy = (el.getAttribute('aria-labelledby') || '').trim();
        if (lblBy) {
            const parts = lblBy.split(/\s+/).map(id => {
                const ref = document.getElementById(id);
                return ref ? (ref.innerText || ref.textContent || '').trim() : '';
            }).filter(Boolean);
            if (parts.length) return parts.join(' ');
        }
        if (el.id) {
            try {
                const lbl = document.querySelector("label[for='" + CSS.escape(el.id) + "']");
                if (lbl) return (lbl.innerText || lbl.textContent || '').trim();
            } catch (e) {}
        }
        const wrapLbl = el.closest && el.closest('label');
        if (wrapLbl) {
            const clone = wrapLbl.cloneNode(true);
            clone.querySelectorAll && clone.querySelectorAll('input,select,textarea').forEach(n => n.remove());
            const t = (clone.innerText || clone.textContent || '').trim();
            if (t) return t;
        }
        return (el.innerText || el.textContent || '').trim() || (el.getAttribute('placeholder') || '').trim() || (el.getAttribute('name') || '').trim();
    }

    function buildSelector(el) {
        if (el.id) return '#' + CSS.escape(el.id);
        const tag = el.tagName.toLowerCase();
        const tid = el.getAttribute('data-testid');
        if (tid) return tag + "[data-testid='" + tid.replace(/'/g, "\\'") + "']";
        const nm = el.getAttribute('name');
        if (nm) return tag + "[name='" + nm.replace(/'/g, "\\'") + "']";
        const al = el.getAttribute('aria-label');
        if (al) return tag + "[aria-label='" + al.replace(/'/g, "\\'") + "']";
        return tag;
    }

    function deepActiveEl(doc) {
        let a = doc.activeElement;
        while (a && a.shadowRoot && a.shadowRoot.activeElement) {
            a = a.shadowRoot.activeElement;
        }
        return a;
    }
    const activeEl = deepActiveEl(document);

    const interactiveTags = new Set(['INPUT', 'BUTTON', 'SELECT', 'TEXTAREA', 'A', 'OPTION']);
    const interactiveRoles = new Set([
        'button', 'textbox', 'searchbox', 'combobox', 'listbox', 'option',
        'link', 'checkbox', 'radio', 'menuitem', 'tab', 'switch', 'gridcell', 'slider', 'spinbutton'
    ]);

    function walk(root, inShadow) {
        if (!root || !root.querySelectorAll) return;
        const els = root.querySelectorAll('*');
        for (const el of els) {
            if (el.shadowRoot) {
                shadowCount += 1;
                walk(el.shadowRoot, true);
            }
            if (isOverlay(el)) continue;
            const tag = el.tagName.toLowerCase();
            const roleAttr = (el.getAttribute('role') || '').toLowerCase();
            const isCE = el.isContentEditable || (el.getAttribute('contenteditable') || '').toLowerCase() === 'true';
            const tabIdx = el.getAttribute('tabindex');
            const isClickableTrigger = Boolean(
                el.onclick || el.getAttribute('onclick') || (tabIdx !== null && tabIdx !== '-1' && (el.getAttribute('aria-haspopup') || el.getAttribute('aria-controls') || roleAttr === 'button' || roleAttr === 'combobox'))
            );
            if (!interactiveTags.has(el.tagName) && !interactiveRoles.has(roleAttr) && !isCE && !isClickableTrigger) {
                if (roleAttr === 'dialog' || roleAttr === 'alertdialog' || tag === 'dialog') {
                    if (isVisible(el)) dialogs.push({role: roleAttr || 'dialog', title: (el.getAttribute('aria-label') || el.innerText || '').trim().slice(0, 140)});
                }
                if (tag === 'form') {
                    forms.push({id: el.id || '', name: el.getAttribute('name') || '', action: el.getAttribute('action') || ''});
                }
                continue;
            }
            const vis = isVisible(el);
            if (!vis && tag !== 'option') continue;
            const r = el.getBoundingClientRect();
            const itype = (el.getAttribute('type') || '').toLowerCase();
            if (itype === 'hidden') continue;
            const ro = el.hasAttribute('readonly') || (el.getAttribute('aria-readonly') || '').toLowerCase() === 'true';
            const dis = el.disabled || el.hasAttribute('disabled') || (el.getAttribute('aria-disabled') || '').toLowerCase() === 'true';
            const req = el.required || el.hasAttribute('required') || (el.getAttribute('aria-required') || '').toLowerCase() === 'true';
            let occluded = false;
            if (vis && r.width > 1 && r.height > 1 && r.top >= 0 && r.left >= 0 && r.top < window.innerHeight && r.left < window.innerWidth) {
                const cx = r.left + r.width / 2;
                const cy = r.top + r.height / 2;
                const topEl = (root.elementFromPoint ? root.elementFromPoint(cx, cy) : null) || document.elementFromPoint(cx, cy);
                if (topEl && topEl !== el && !el.contains(topEl) && !topEl.contains(el)) {
                    occluded = true;
                }
            }
            const formEl = el.form || (el.closest ? el.closest('form') : null);
            let val = '';
            if (tag === 'input' || tag === 'textarea' || tag === 'select') {
                val = String(el.value || '');
            } else if (isCE) {
                val = String(el.innerText || '');
            }
            out.push({
                tag: tag,
                role: roleAttr,
                name: getAccName(el).slice(0, 140),
                placeholder: (el.getAttribute('placeholder') || '').trim().slice(0, 100),
                input_type: itype,
                value: val.slice(0, 160),
                readonly: ro,
                disabled: dis,
                required: req,
                contenteditable: Boolean(isCE),
                editable: Boolean((tag === 'input' && !['button','submit','reset','checkbox','radio','file','image'].includes(itype) && !ro && !dis) || tag === 'textarea' && !ro && !dis || isCE && !dis),
                clickable_trigger: Boolean(isClickableTrigger || (tag === 'input' && ro && (el.onclick || el.getAttribute('onclick') || roleAttr === 'combobox'))),
                focused: Boolean(el === activeEl),
                selected: Boolean(el.selected || (el.getAttribute('aria-selected') || '').toLowerCase() === 'true'),
                checked: Boolean(el.checked || (el.getAttribute('aria-checked') || '').toLowerCase() === 'true'),
                aria_expanded: el.hasAttribute('aria-expanded') ? (el.getAttribute('aria-expanded') === 'true') : null,
                aria_autocomplete: el.getAttribute('aria-autocomplete') || '',
                aria_controls: el.getAttribute('aria-controls') || '',
                aria_owns: el.getAttribute('aria-owns') || '',
                aria_haspopup: el.getAttribute('aria-haspopup') || '',
                data_state: el.getAttribute('data-state') || '',
                form_id: formEl ? (formEl.id || formEl.getAttribute('name') || 'form') : '',
                href: tag === 'a' ? (el.getAttribute('href') || '') : '',
                selector: buildSelector(el),
                visible: vis,
                occluded: occluded,
                in_shadow_dom: inShadow,
                bbox: {x: r.x, y: r.y, width: r.width, height: r.height},
            });
            if (out.length >= 250) return;
        }
    }
    walk(document, false);
    const title = document.title || '';
    const bodyText = (document.body ? (document.body.innerText || '') : '').replace(/\s+/g, ' ').trim().slice(0, 2200);
    return {
        url: location.href || '',
        title: title,
        readyState: document.readyState || 'complete',
        bodyText: bodyText,
        elements: out,
        dialogs: dialogs,
        forms: forms,
        shadowCount: shadowCount,
        viewport: {
            width: window.innerWidth || 1280,
            height: window.innerHeight || 800,
            deviceScaleFactor: window.devicePixelRatio || 1.0,
        },
        navToken: (window.performance && performance.timeOrigin ? String(Math.round(performance.timeOrigin)) : ''),
    };
}"""


def _bbox_match_score(ax_box: Optional[Dict[str, float]], dom_box: Optional[Dict[str, float]]) -> float:
    if not ax_box or not dom_box:
        return 0.0
    ax_w, ax_h = max(1.0, float(ax_box.get("width", 0.0))), max(1.0, float(ax_box.get("height", 0.0)))
    dx = abs((float(ax_box.get("x", 0.0)) + ax_w / 2.0) - (float(dom_box.get("x", 0.0)) + max(1.0, float(dom_box.get("width", 0.0))) / 2.0))
    dy = abs((float(ax_box.get("y", 0.0)) + ax_h / 2.0) - (float(dom_box.get("y", 0.0)) + max(1.0, float(dom_box.get("height", 0.0))) / 2.0))
    if dx <= 4.0 and dy <= 4.0:
        return 1.0
    if dx <= 16.0 and dy <= 16.0:
        return 0.7
    return 0.0


def _norm_role(el: Dict[str, Any]) -> str:
    r = str(el.get("role") or "").lower().strip()
    if r:
        return r
    tag = str(el.get("tag") or "").lower()
    it = str(el.get("input_type") or "").lower()
    if tag == "button" or (tag == "input" and it in ("button", "submit", "reset")):
        return "button"
    if tag == "a":
        return "link"
    if tag == "select":
        return "combobox"
    if tag in ("input", "textarea"):
        if it in ("checkbox", "radio"):
            return it
        if it == "search":
            return "searchbox"
        return "textbox"
    if tag == "option":
        return "option"
    return "generic"


def _associate_ax_to_dom(
    node: ParsedAriaNode,
    dom_candidates: List[Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Associates a parsed AX node with enriched DOM metadata cleanly.

    Returns `(matched_dom_dict, status)` where status is `'matched'` or `'unknown'`.
    Never guesses when multiple ambiguous candidates tie cleanly.
    """
    ax_box = node.bbox_dict()
    ax_name = node.accessible_name.strip().lower()
    scored: List[Tuple[float, Dict[str, Any]]] = []

    for dc in dom_candidates:
        d_frame = str(dc.get("_frame_context") or "main")
        score = 0.0
        if node.frame_context == d_frame:
            score += 0.5
        elif node.frame_context == "main" and d_frame != "main":
            continue
        b_score = _bbox_match_score(ax_box, dc.get("bbox"))
        if b_score > 0.0:
            score += 4.0 * b_score
        d_role = _norm_role(dc)
        if d_role == node.role or (node.role in ("textbox", "searchbox", "combobox") and d_role in ("textbox", "searchbox", "combobox")):
            score += 2.0
        d_name = str(dc.get("name") or "").strip().lower()
        d_ph = str(dc.get("placeholder") or "").strip().lower()
        if ax_name and (ax_name == d_name or ax_name == d_ph):
            score += 2.5
        elif ax_name and d_name and (ax_name in d_name or d_name in ax_name):
            score += 1.0
        if score >= 3.5:
            scored.append((score, dc))

    if not scored:
        return None, "unknown"
    scored.sort(key=lambda x: x[0], reverse=True)
    if len(scored) > 1 and abs(scored[0][0] - scored[1][0]) < 0.25:
        return None, "unknown"
    return scored[0][1], "matched"


def observe_with_native_aria(
    page: Any,
    *,
    analyzer: Any,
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
    """Authoritative Playwright 1.60.0 native ARIA observation + lightweight DOM enrichment.

    Runs on the Playwright worker thread as the sole snapshot owner for this page.
    """
    from capabilities.browser.drivers.dom_analyzer import (
        SENSITIVE_PATTERNS,
        _assign_ordinals_and_widgets,
        _associate_portal_option_owners,
        compute_element_fingerprint,
        compute_page_fingerprint,
        get_browser_epoch_tracker,
        infer_widget_kind,
        select_relevant_elements,
    )

    page_id = _compute_page_id(page)
    safety_gen: Optional[int] = None
    try:
        from security.safety_controller import get_safety_controller
        safety_gen = int(get_safety_controller().safety_generation)
    except Exception:
        safety_gen = None

    # 1. Single authoritative aria_snapshot(mode="ai", boxes=True) capture
    raw_aria = ""
    try:
        raw_aria = page.aria_snapshot(mode="ai", boxes=True, timeout=2500) or ""
    except TypeError:
        try:
            raw_aria = page.aria_snapshot(mode="ai", timeout=2500) or ""
        except Exception:
            raw_aria = ""
    except Exception as exc:
        logger.warning(f"[PLAYWRIGHT_ARIA_ADAPTER] aria_snapshot(mode='ai', boxes=True) failed: {exc}")
        raw_aria = ""

    parsed_nodes, aria_yaml_norm, hierarchical_outline, pruned_noise = parse_playwright_aria_snapshot(raw_aria)

    # 2. Lightweight read-only DOM enrichment across main frame + child frames (only when needed)
    main_dom = {}
    try:
        main_dom = page.evaluate(_DOM_ENRICHMENT_JS) or {}
    except Exception as exc:
        logger.debug(f"[PLAYWRIGHT_ARIA_ADAPTER] Main DOM enrichment error: {exc}")
        main_dom = {}

    url = str(main_dom.get("url") or "") or (page.url or "")
    title = str(main_dom.get("title") or "")
    if not title:
        try:
            title = page.title() or ""
        except Exception:
            title = ""
    body_text = str(main_dom.get("bodyText") or "")
    ready_state = str(main_dom.get("readyState") or "complete")
    viewport = main_dom.get("viewport") or {"width": 1280, "height": 800, "deviceScaleFactor": 1.0}
    shadow_count = int(main_dom.get("shadowCount") or 0)
    dialogs = list(main_dom.get("dialogs") or [])
    forms = list(main_dom.get("forms") or [])

    dom_candidates: List[Dict[str, Any]] = []
    for item in (main_dom.get("elements") or []):
        d_item = dict(item)
        d_item["_frame_context"] = "main"
        dom_candidates.append(d_item)

    frame_refs_present = sorted({n.frame_context for n in parsed_nodes if n.frame_context != "main"})
    try:
        child_frames = [f for f in (getattr(page, "frames", []) or []) if f != getattr(page, "main_frame", None)]
    except Exception:
        child_frames = []

    frames_info: List[Dict[str, Any]] = []
    for f_idx, fr in enumerate(child_frames, start=1):
        f_ctx = f"f{f_idx}"
        try:
            f_dom = fr.evaluate(_DOM_ENRICHMENT_JS) or {}
            frames_info.append({"frame_id": f_ctx, "url": str(f_dom.get("url") or getattr(fr, "url", "") or "")})
            shadow_count += int(f_dom.get("shadowCount") or 0)
            for item in (f_dom.get("elements") or []):
                d_item = dict(item)
                d_item["_frame_context"] = f_ctx if (f_ctx in frame_refs_present or len(child_frames) == 1) else f_ctx
                d_item["_frame_url"] = str(f_dom.get("url") or getattr(fr, "url", "") or "")
                dom_candidates.append(d_item)
        except Exception:
            continue

    doc_epoch = get_browser_epoch_tracker().record_observation(
        session_key=browser_session_id or "default",
        tab_id=tab_id or "tab_main",
        url=url,
        nav_token=str(main_dom.get("navToken") or ""),
    )
    doc_id = f"doc_{doc_epoch}_{hashlib.sha256((url + '|' + title).encode('utf-8', errors='replace')).hexdigest()[:8]}"

    resolved_obs_id = obs_id or f"obs_{doc_epoch}_{int(time.monotonic() * 1000) % 100000}"

    # 3. Convert interactive AX nodes + associate DOM enrichment (no guessed attrs!)
    all_semantic: List[SemanticElement] = []
    used_shadow_dom_ids: Set[int] = set()
    interactive_nodes = [n for n in parsed_nodes if (n.role in INTERACTIVE_AX_ROLES) and n.native_ref]

    for idx, node in enumerate(interactive_nodes, start=1):
        dom_hit, match_status = _associate_ax_to_dom(node, dom_candidates)
        is_sens = bool(
            SENSITIVE_FIELD_RE.search(node.accessible_name)
            or (dom_hit and (dom_hit.get("input_type") == "password" or SENSITIVE_FIELD_RE.search(str(dom_hit.get("name") or ""))))
        )
        enabled = "disabled" not in node.flags
        if dom_hit is not None and dom_hit.get("disabled"):
            enabled = False
        selected = "selected" in node.flags or bool(dom_hit.get("selected") if dom_hit else False)
        checked = "checked" in node.flags or bool(dom_hit.get("checked") if dom_hit else False)
        expanded: Optional[bool] = True if "expanded" in node.flags else (dom_hit.get("aria_expanded") if dom_hit else None)
        ax_bbox = node.bbox_dict() or (dom_hit.get("bbox") if dom_hit else None)

        raw_val = (dom_hit.get("value") if dom_hit else "") or node.inline_value
        val = "[REDACTED]" if is_sens else str(raw_val or "")

        attrs: Dict[str, str] = {
            "native_ref": node.native_ref,
            "dom_enrichment": match_status,
            "snapshot_adapter": "playwright_aria_ref_1_60",
        }
        if dom_hit is not None:
            if dom_hit.get("readonly"):
                attrs["readonly"] = "true"
            if dom_hit.get("required"):
                attrs["required"] = "true"
            if dom_hit.get("contenteditable"):
                attrs["contenteditable"] = "true"
            if dom_hit.get("focused"):
                attrs["focused"] = "true"
            if dom_hit.get("clickable_trigger"):
                attrs["clickable_trigger"] = "true"
            if dom_hit.get("data_state"):
                attrs["data-state"] = str(dom_hit["data_state"])
            if dom_hit.get("occluded"):
                attrs["occluded"] = "true"
            editable = bool(dom_hit.get("editable", False))
            w_kind = infer_widget_kind(
                tag=str(dom_hit.get("tag") or ""),
                role=node.role,
                input_type=str(dom_hit.get("input_type") or ""),
                name=node.accessible_name,
                label=node.accessible_name,
                placeholder=str(dom_hit.get("placeholder") or node.placeholder_hint or ""),
                selector=str(dom_hit.get("selector") or ""),
                aria_autocomplete=str(dom_hit.get("aria_autocomplete") or ""),
                aria_haspopup=str(dom_hit.get("aria_haspopup") or ""),
                aria_controls=str(dom_hit.get("aria_controls") or ""),
                editable=editable,
            )
            if dom_hit.get("clickable_trigger") and not editable and node.role in ("textbox", "combobox", "button"):
                w_kind = "clickable_trigger"
        else:
            # Never invent readonly/editable/clickable_trigger when enrichment match is unknown!
            attrs["readonly"] = "unknown"
            editable = bool(node.role in ("textbox", "searchbox") and enabled)
            w_kind = infer_widget_kind(
                tag="",
                role=node.role,
                input_type="",
                name=node.accessible_name,
                label=node.accessible_name,
                placeholder=node.placeholder_hint,
                selector="",
                editable=editable,
            )

        el = SemanticElement(
            element_id=f"{resolved_obs_id}_e{idx}",
            tag=str(dom_hit.get("tag") or "") if dom_hit else "",
            role=node.role,
            name=node.accessible_name,
            label=node.accessible_name,
            placeholder=str((dom_hit.get("placeholder") if dom_hit else "") or node.placeholder_hint or ""),
            text=node.accessible_name,
            input_type=str(dom_hit.get("input_type") or "") if dom_hit else "",
            value=val,
            enabled=enabled,
            selected=selected,
            checked=checked,
            visible=bool(dom_hit.get("visible", True)) if dom_hit else True,
            editable=editable,
            href=(str((dom_hit.get("href") if dom_hit else "") or node.url_hint or "") or None) if (dom_hit or node.url_hint) else None,
            selector=str(dom_hit.get("selector") or "") if dom_hit else "",
            attributes=attrs,
            is_sensitive=is_sens,
            locator_metadata={
                "bbox": ax_bbox,
                "viewport": viewport,
                "page_id": page_id,
                "browser_session_id": browser_session_id or "default",
                "tab_id": tab_id or "tab_main",
                "frame_context": node.frame_context,
                "native_ref": node.native_ref,
            },
            parent_context=node.parent_context,
            form_id=str(dom_hit.get("form_id") or "") if dom_hit else "",
            frame_id=str(dom_hit.get("_frame_context") or "main") if dom_hit else ("main" if not frames_info else node.frame_context),
            frame_url=str(dom_hit.get("_frame_url") or url) if dom_hit else url,
            in_shadow_dom=bool(dom_hit.get("in_shadow_dom", False)) if dom_hit else False,
            document_id=doc_id,
            observation_id=resolved_obs_id,
            document_epoch=doc_epoch,
            widget_kind=w_kind,
            aria_expanded=expanded,
            aria_controls=str(dom_hit.get("aria_controls") or "") if dom_hit else "",
            aria_owns=str(dom_hit.get("aria_owns") or "") if dom_hit else "",
            aria_haspopup=str(dom_hit.get("aria_haspopup") or "") if dom_hit else "",
            aria_autocomplete=str(dom_hit.get("aria_autocomplete") or "") if dom_hit else "",
            bbox=ax_bbox,
        )
        all_semantic.append(el)

    # Include Shadow DOM controls omitted by Chromium aria_snapshot(mode="ai") if any exist
    if shadow_count > 0:
        for dc in dom_candidates:
            if not dc.get("in_shadow_dom"):
                continue
            d_name = str(dc.get("name") or "").strip().lower()
            already = any(
                (el.in_shadow_dom and el.name.strip().lower() == d_name)
                or (_bbox_match_score(el.bbox, dc.get("bbox")) >= 0.7)
                for el in all_semantic
            )
            if already:
                continue
            idx_next = len(all_semantic) + 1
            el_sh = SemanticElement(
                element_id=f"{resolved_obs_id}_e{idx_next}",
                tag=str(dc.get("tag") or "button"),
                role=_norm_role(dc),
                name=str(dc.get("name") or ""),
                label=str(dc.get("name") or ""),
                placeholder=str(dc.get("placeholder") or ""),
                text=str(dc.get("name") or ""),
                input_type=str(dc.get("input_type") or ""),
                value="[REDACTED]" if SENSITIVE_FIELD_RE.search(str(dc.get("name") or "")) else str(dc.get("value") or ""),
                enabled=not bool(dc.get("disabled", False)),
                visible=bool(dc.get("visible", True)),
                editable=bool(dc.get("editable", False)),
                selector=str(dc.get("selector") or ""),
                attributes={"dom_enrichment": "matched", "shadow_fallback": "true"},
                locator_metadata={"bbox": dc.get("bbox"), "viewport": viewport, "page_id": page_id},
                frame_id=str(dc.get("_frame_context") or "main"),
                in_shadow_dom=True,
                document_id=doc_id,
                observation_id=resolved_obs_id,
                document_epoch=doc_epoch,
                widget_kind="button" if _norm_role(dc) == "button" else "textbox",
                bbox=dc.get("bbox"),
            )
            all_semantic.append(el_sh)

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

    # 4. Register immutable authoritative NativeAriaElementBinding epoch in Snapshot Registry
    bindings: List[NativeAriaElementBinding] = []
    for el in semantic_elements:
        nat_ref = str(el.attributes.get("native_ref") or "")
        fp_el = compute_element_fingerprint(el)
        if nat_ref:
            bindings.append(
                NativeAriaElementBinding(
                    sam_element_id=el.element_id,
                    native_ref=nat_ref,
                    observation_id=resolved_obs_id,
                    snapshot_generation=0,  # populated atomically by register_snapshot
                    browser_session_id=browser_session_id,
                    page_id=page_id,
                    tab_id=tab_id,
                    frame_context=el.frame_id or "main",
                    role=el.role,
                    accessible_name=el.name,
                    dom_attrs=_freeze_mapping(el.attributes),
                    bbox=tuple((k, float(v)) for k, v in el.bbox.items()) if isinstance(el.bbox, dict) else None,
                    fingerprint=fp_el,
                    safety_generation=safety_gen,
                    document_id=doc_id,
                    dom_enrichment_status=str(el.attributes.get("dom_enrichment") or "unknown"),
                )
            )

    epoch_rec = _SNAPSHOT_REGISTRY.register_snapshot(
        observation_id=resolved_obs_id,
        browser_session_id=browser_session_id or "default",
        page_id=page_id,
        tab_id=tab_id or "tab_main",
        url=url,
        document_id=doc_id,
        document_epoch=doc_epoch,
        safety_generation=safety_gen,
        bindings=bindings,
    )
    for el in semantic_elements:
        if el.element_id in epoch_rec.bindings_by_sam_id:
            el.attributes["aria_snapshot_gen"] = str(epoch_rec.snapshot_generation)
            el.locator_metadata["snapshot_generation"] = epoch_rec.snapshot_generation

    fingerprint = compute_page_fingerprint(
        url=url,
        title=title,
        doc_id=doc_id,
        elements=semantic_elements,
        visible_text=body_text,
    )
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
        raw_summary=f"Native ARIA page '{title}' ({url}) with {len(semantic_elements)} elements (gen={epoch_rec.snapshot_generation}, pruned_noise={pruned_noise}).",
        timestamp=time.time(),
    )
    setattr(dom, "_all_element_fingerprints", all_element_fps)
    setattr(dom, "snapshot_generation", epoch_rec.snapshot_generation)
    setattr(dom, "browser_session_id", browser_session_id or "default")
    setattr(dom, "page_id", page_id)
    setattr(dom, "tab_id", tab_id or "tab_main")

    new_ids = [el.element_id for el in semantic_elements if el.is_new]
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
        aria_snapshot_yaml=aria_yaml_norm,
        hierarchical_outline=hierarchical_outline,
        untrusted_content_notice="UNTRUSTED_WEBPAGE_DATA",
        fingerprint=fingerprint,
        timestamp=time.time(),
        safety_generation=safety_gen,
        semantic_dom=dom,
    )


def resolve_native_aria_locator(
    page: Any,
    element: SemanticElement,
    *,
    browser_session_id: str = "",
    tab_id: str = "",
    expected_url: str = "",
) -> Tuple[Optional[Any], str]:
    """Resolves `obs_N_eK` strictly via `AuthoritativeAriaSnapshotRegistry` -> `page.locator('aria-ref=...')`.

    Never retries an old reference against a newer snapshot or falls back to `.first` / blind coords.
    """
    if page is None:
        return None, "NO_ACTIVE_PAGE"

    lmeta = dict(getattr(element, "locator_metadata", None) or {})
    attrs = dict(getattr(element, "attributes", None) or {})
    sess_id = str(browser_session_id or lmeta.get("browser_session_id") or "default")
    pg_id = str(lmeta.get("page_id") or _compute_page_id(page))
    exp_gen_raw = lmeta.get("snapshot_generation") or attrs.get("aria_snapshot_gen")
    exp_gen = int(exp_gen_raw) if exp_gen_raw is not None else None
    obs_id = str(getattr(element, "observation_id", "") or "")
    live_url = ""
    try:
        live_url = page.url or ""
    except Exception:
        live_url = ""

    binding, reason = _SNAPSHOT_REGISTRY.resolve_binding(
        element.element_id,
        browser_session_id=sess_id,
        page_id=pg_id,
        expected_observation_id=obs_id,
        expected_snapshot_generation=exp_gen,
        expected_tab_id=tab_id,
        expected_url=expected_url or live_url,
    )
    if binding is None:
        return None, reason

    # Enforce safety generation consistency before resolving live DOM handle
    if binding.safety_generation is not None:
        try:
            from security.safety_controller import get_safety_controller
            auth = get_safety_controller().authorize_dispatch(
                is_foreground_gui=True,
                expected_safety_generation=binding.safety_generation,
            )
            if not auth.allowed:
                return None, f"SAFETY_GENERATION_REJECTED:{auth.detail}"
        except ImportError:
            pass

    try:
        loc = page.locator(f"aria-ref={binding.native_ref}")
        cnt = loc.count()
        if cnt != 1:
            return None, f"NATIVE_ARIA_REF_COUNT_MISMATCH: expected 1 for '{binding.native_ref}', got {cnt}"
        return loc, "OK"
    except Exception as exc:
        return None, f"NATIVE_ARIA_REF_RESOLUTION_ERROR: {exc}"


def capture_css_screenshot_with_metrics(page: Any) -> Dict[str, Any]:
    """Captures a CSS-pixel-aligned screenshot (`scale='css'`) with explicit viewport vs HiDPI metadata (§15)."""
    if page is None:
        return {"ok": False, "error": "no_active_page"}
    try:
        metrics = page.evaluate(
            "() => ({width: window.innerWidth || 1280, height: window.innerHeight || 800, deviceScaleFactor: window.devicePixelRatio || 1.0})"
        ) or {}
    except Exception:
        metrics = {"width": 1280, "height": 800, "deviceScaleFactor": 1.0}
    raw_bytes = page.screenshot(scale="css")
    return {
        "ok": True,
        "png_bytes": raw_bytes,
        "coordinate_space": "css_viewport",
        "viewport_width": float(metrics.get("width", 1280)),
        "viewport_height": float(metrics.get("height", 800)),
        "device_scale_factor": float(metrics.get("deviceScaleFactor", 1.0)),
    }


__all__ = [
    "AuthoritativeAriaSnapshotRegistry",
    "NativeAriaElementBinding",
    "NativeSnapshotEpoch",
    "ParsedAriaNode",
    "capture_css_screenshot_with_metrics",
    "get_aria_snapshot_registry",
    "observe_with_native_aria",
    "parse_playwright_aria_snapshot",
    "resolve_native_aria_locator",
]
