"""Lightweight Read-Only Deterministic Visual Obstruction Detector (Phase V1.1).

Uses existing browser page read-only geometry APIs (`elementFromPoint`,
`getBoundingClientRect`, `getComputedStyle`, top-layer `:modal`, Shadow DOM piercing)
to detect genuine target/result occlusion WITHOUT invoking the VLM or calling
Playwright `page.aria_snapshot()`.

Strict V1.1 Guarantees:
- Read-only detection & shadow comparison ONLY (zero clicks, fills, focus, or scroll mutations).
- NEVER calls `page.aria_snapshot()` so `AuthoritativeAriaSnapshotRegistry` stays sole owner.
- Differentiates genuine blocking modals from benign floating widgets, nonblocking toasts,
  and legitimate active calendar/autocomplete portals.
- Never treats global fixed/high-z-index presence alone as a blocker.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from contracts.perception import (
    CompactSceneTriage,
    DeterministicObstructionReport,
    ObstructionKind,
    TriageTriState,
)

# Bounded read-only DOM geometry probe (executes ZERO mutations or synthetic events).
_READONLY_OBSTRUCTION_JS = r"""(cfg) => {
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;
  const vpArea = Math.max(1, vw * vh);

  function pierceElementFromPoint(x, y) {
    if (x < 0 || y < 0 || x >= vw || y >= vh) return null;
    let el = document.elementFromPoint(x, y);
    let inShadow = false;
    let depth = 0;
    while (el && el.shadowRoot && depth < 6) {
      const inner = el.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === el) break;
      el = inner;
      inShadow = true;
      depth++;
    }
    return el ? { el, inShadow } : null;
  }

  function isVisible(el) {
    if (!el || el.nodeType !== 1) return false;
    const cs = window.getComputedStyle(el);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') <= 0.02) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  }

  function labelOf(el) {
    if (!el) return '';
    return (
      el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      (el.querySelector && (el.querySelector('h1,h2,h3,strong')?.textContent || '')) ||
      (el.textContent || '')
    ).trim().replace(/\s+/g, ' ').slice(0, 120);
  }

  function dismissHintOf(el) {
    if (!el || !el.querySelectorAll) return '';
    const btns = el.querySelectorAll('button,[role="button"],a');
    for (const b of btns) {
      const t = (b.getAttribute('aria-label') || b.textContent || '').trim().replace(/\s+/g, ' ');
      const tl = t.toLowerCase();
      if (!t || t.length > 48) continue;
      if (/(accept\s*all|accept\s*cookies|allow\s*all|agree\s*to\s*all)/.test(tl)) continue;
      if (/(reject\s*optional|reject\s*all|decline|necessary\s*only|essential\s*only|close|dismiss|no\s*thanks|got\s*it)/.test(tl)) {
        return t;
      }
    }
    return '';
  }

  function looksLikeTaskPortal(el) {
    if (!el) return false;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (role === 'listbox' || role === 'menu' || role === 'grid') return true;
    const txt = ((el.getAttribute('aria-label') || '') + ' ' + (el.className || '') + ' ' + (el.textContent || '')).toLowerCase().slice(0, 300);
    if (el.querySelector && el.querySelector('[role="option"],[role="gridcell"]')) return true;
    return /(calendar|datepicker|date-picker|autocomplete|typeahead|suggestions|next month|prev month)/.test(txt);
  }

  function isSameOrDescendant(container, node) {
    if (!container || !node) return false;
    if (container === node) return true;
    try { if (container.contains(node)) return true; } catch (_) {}
    let cur = node;
    let steps = 0;
    while (cur && steps < 12) {
      if (cur === container) return true;
      cur = cur.parentNode || cur.host || null;
      steps++;
    }
    return false;
  }

  // 1. Collect candidate fixed/sticky/top-layer/modal overlay layers
  const overlays = [];
  const seen = new Set();
  const candNodes = document.querySelectorAll('dialog,[role="dialog"],[role="alertdialog"],[aria-modal="true"],div,section,aside');
  const maxScan = Math.min(candNodes.length, 400);
  for (let i = 0; i < maxScan; i++) {
    const el = candNodes[i];
    if (seen.has(el) || !isVisible(el)) continue;
    const cs = window.getComputedStyle(el);
    const pos = cs.position || '';
    const isFixedSticky = (pos === 'fixed' || pos === 'sticky');
    const isTopLayer = (el.tagName === 'DIALOG' && el.matches && el.matches(':modal'));
    const isAriaModal = el.getAttribute('aria-modal') === 'true' || el.getAttribute('role') === 'dialog' || el.getAttribute('role') === 'alertdialog';
    const z = parseInt(cs.zIndex || '0', 10) || 0;
    const pe = (cs.pointerEvents || 'auto').toLowerCase();
    const bg = (cs.backgroundColor || '');
    const alphaMatch = bg.match(/rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*([0-9.]+)\s*\)/);
    const hasAlphaBackdrop = !!(alphaMatch && parseFloat(alphaMatch[1]) >= 0.25);

    if (!(isTopLayer || isAriaModal || (isFixedSticky && z >= 10) || (isFixedSticky && hasAlphaBackdrop))) {
      continue;
    }
    if (pe === 'none') continue;
    const r = el.getBoundingClientRect();
    const area = Math.max(0, r.width) * Math.max(0, r.height);
    const cov = Math.min(1.0, area / vpArea);
    if (cov < 0.015) continue;

    seen.add(el);
    const role = (el.getAttribute('role') || '').toLowerCase();
    const txtLow = labelOf(el).toLowerCase();
    const hasButtons = !!(el.querySelector && el.querySelector('button,[role="button"],input'));
    const isTaskPortal = looksLikeTaskPortal(el);
    const isToastLike = (
      role === 'status' || role === 'log' ||
      /(toast|snackbar|notification|chat-widget|fab|support-bubble|intercom)/.test(((el.className || '') + ' ' + (el.getAttribute('aria-label') || '')).toLowerCase())
    );
    const isBenignFloating = !isTopLayer && !isAriaModal && cov <= 0.12 && !hasAlphaBackdrop && (isToastLike || !hasButtons);
    const isBlockingLayer = (
      !isTaskPortal && !isBenignFloating && (
        isTopLayer ||
        isAriaModal ||
        (isFixedSticky && cov >= 0.45 && (hasAlphaBackdrop || z >= 100)) ||
        (isFixedSticky && cov >= 0.22 && /(cookie|privacy|consent|sign in|log in|verify|captcha|session expired|warning)/.test(txtLow))
      )
    );
    overlays.push({
      el,
      cov,
      z,
      pos,
      pe,
      isFixedSticky,
      isTopLayer,
      isAriaModal,
      isTaskPortal,
      isBenignFloating,
      isBlockingLayer,
      isToastLike,
      label: labelOf(el),
      dismiss: dismissHintOf(el),
    });
  }
  overlays.sort((a, b) => (b.isBlockingLayer - a.isBlockingLayer) || (b.z - a.z) || (b.cov - a.cov));

  // 2. Target-specific elementFromPoint hit-testing (when target selector/bbox supplied)
  let targetObstructed = false;
  let hitMatched = null;
  let targetInShadow = false;
  let targetInFrame = false;
  let targetBlocker = null;

  let targetEl = null;
  if (cfg && cfg.target_selector) {
    try { targetEl = document.querySelector(cfg.target_selector); } catch (_) { targetEl = null; }
  }
  let tx = null, ty = null;
  if (targetEl && isVisible(targetEl)) {
    const tr = targetEl.getBoundingClientRect();
    tx = tr.left + tr.width / 2;
    ty = tr.top + tr.height / 2;
  } else if (cfg && cfg.target_bbox) {
    tx = Number(cfg.target_bbox.x) + Number(cfg.target_bbox.width || 0) / 2;
    ty = Number(cfg.target_bbox.y) + Number(cfg.target_bbox.height || 0) / 2;
  }
  if (tx !== null && ty !== null) {
    const hit = pierceElementFromPoint(tx, ty);
    if (hit && hit.el) {
      targetInShadow = hit.inShadow;
      if (hit.el.tagName === 'IFRAME') targetInFrame = true;
      if (targetEl) {
        hitMatched = isSameOrDescendant(targetEl, hit.el) || isSameOrDescendant(hit.el, targetEl);
        if (!hitMatched) {
          targetObstructed = true;
          targetBlocker = overlays.find(o => isSameOrDescendant(o.el, hit.el)) || {
            label: labelOf(hit.el),
            dismiss: dismissHintOf(hit.el),
            cov: 0,
            isTopLayer: false,
            isFixedSticky: (window.getComputedStyle(hit.el).position === 'fixed'),
            pe: window.getComputedStyle(hit.el).pointerEvents || 'auto',
            isTaskPortal: looksLikeTaskPortal(hit.el),
            isBenignFloating: false,
          };
        }
      }
    }
  }

  // 3. Result-region occlusion check (probe main/result bbox with 5-point grid)
  let resultObstructed = false;
  let resultBlocker = null;
  let resultNode = null;
  if (cfg && cfg.result_selector) {
    try { resultNode = document.querySelector(cfg.result_selector); } catch (_) { resultNode = null; }
  }
  if (!resultNode) {
    resultNode = document.querySelector('main,[role="main"],#results,.results');
  }
  if (resultNode && isVisible(resultNode)) {
    const rr = resultNode.getBoundingClientRect();
    const pts = [
      [rr.left + rr.width * 0.5, rr.top + rr.height * 0.5],
      [rr.left + rr.width * 0.25, rr.top + Math.min(rr.height * 0.35, 160)],
      [rr.left + rr.width * 0.75, rr.top + Math.min(rr.height * 0.35, 160)],
    ];
    let blockedPts = 0;
    for (const [px, py] of pts) {
      if (px < 0 || py < 0 || px >= vw || py >= vh) continue;
      const h = pierceElementFromPoint(px, py);
      if (h && h.el && !isSameOrDescendant(resultNode, h.el) && !isSameOrDescendant(h.el, resultNode)) {
        const hitOv = overlays.find(o => isSameOrDescendant(o.el, h.el));
        if (!hitOv || !hitOv.isTaskPortal) {
          blockedPts++;
          if (!resultBlocker) resultBlocker = hitOv || { label: labelOf(h.el), dismiss: dismissHintOf(h.el), cov: 0, isTopLayer: false, isFixedSticky: true, pe: 'auto', isTaskPortal: false, isBenignFloating: false };
        }
      }
    }
    if (blockedPts >= 2) resultObstructed = true;
  }

  // 4. Nested iframe presence check
  const iframeCount = document.querySelectorAll('iframe').length;
  const topOv = overlays.length ? overlays[0] : null;
  const blockingOv = overlays.find(o => o.isBlockingLayer) || null;
  const taskPortalOv = overlays.find(o => o.isTaskPortal) || null;
  const benignOv = overlays.find(o => o.isBenignFloating) || null;

  return {
    vw, vh,
    iframe_count: iframeCount,
    target_obstructed: targetObstructed,
    hit_test_target_matched: hitMatched,
    target_in_shadow: targetInShadow,
    target_in_frame: targetInFrame,
    result_region_obstructed: resultObstructed,
    blocking_overlay_detected: !!blockingOv,
    top_overlay: blockingOv || targetBlocker || resultBlocker || taskPortalOv || benignOv || topOv || null,
    has_task_portal: !!taskPortalOv,
    has_benign_floating: !!benignOv,
    overlay_count: overlays.length,
  };
}"""


def inspect_page_obstructions(
    page: Any,
    *,
    target_selector: Optional[str] = None,
    target_bbox: Optional[Dict[str, Any]] = None,
    result_selector: Optional[str] = None,
) -> DeterministicObstructionReport:
    """Run read-only geometry/hit-test obstruction inspection on a live Playwright Page.

    Never mutates DOM, never clicks, never invokes `page.aria_snapshot()`.
    """
    if page is None or not hasattr(page, "evaluate"):
        return DeterministicObstructionReport(
            obstruction_kind=ObstructionKind.UNCERTAIN,
            evidence_notes=("no_live_page_for_geometry_probe",),
        )
    try:
        raw = page.evaluate(
            _READONLY_OBSTRUCTION_JS,
            {
                "target_selector": target_selector,
                "target_bbox": target_bbox,
                "result_selector": result_selector,
            },
        )
    except Exception as exc:
        return DeterministicObstructionReport(
            obstruction_kind=ObstructionKind.UNCERTAIN,
            evidence_notes=(f"geometry_probe_error:{str(exc)[:80]}",),
        )

    if not isinstance(raw, dict):
        return DeterministicObstructionReport(
            obstruction_kind=ObstructionKind.UNCERTAIN,
            evidence_notes=("invalid_geometry_probe_output",),
        )

    t_obs = bool(raw.get("target_obstructed", False))
    r_obs = bool(raw.get("result_region_obstructed", False))
    blk = bool(raw.get("blocking_overlay_detected", False))
    top = raw.get("top_overlay") if isinstance(raw.get("top_overlay"), dict) else {}
    has_portal = bool(raw.get("has_task_portal", False))
    has_benign = bool(raw.get("has_benign_floating", False))
    in_frame = bool(raw.get("target_in_frame", False)) or int(raw.get("iframe_count") or 0) > 0
    in_shadow = bool(raw.get("target_in_shadow", False))
    cov = float(top.get("cov") or 0.0)
    notes: List[str] = []

    if t_obs and top.get("isTaskPortal"):
        kind = ObstructionKind.ACTIVE_TASK_PORTAL
        t_obs = False
        notes.append("hit_test_landed_in_active_task_portal")
    elif t_obs:
        kind = ObstructionKind.TARGET_OBSTRUCTED
        notes.append("elementFromPoint_blocked_target")
    elif r_obs:
        kind = ObstructionKind.RESULT_REGION_OBSTRUCTED
        notes.append("result_region_grid_obstructed")
    elif blk:
        kind = ObstructionKind.TARGET_OBSTRUCTED if raw.get("hit_test_target_matched") is False else ObstructionKind.RESULT_REGION_OBSTRUCTED
        notes.append(f"blocking_overlay_coverage={cov:.2f}")
    elif has_portal:
        kind = ObstructionKind.ACTIVE_TASK_PORTAL
        notes.append("active_calendar_or_autocomplete_portal")
    elif has_benign:
        kind = (
            ObstructionKind.NONBLOCKING_NOTIFICATION
            if top.get("isToastLike")
            else ObstructionKind.BENIGN_FLOATING_WIDGET
        )
        notes.append("small_nonblocking_floating_element")
    else:
        kind = ObstructionKind.NONE

    if in_shadow:
        notes.append("shadow_dom_pierced")
    if bool(raw.get("target_in_frame", False)):
        notes.append("cross_frame_hit_target")

    return DeterministicObstructionReport(
        obstruction_kind=kind,
        target_obstructed=t_obs,
        result_region_obstructed=r_obs,
        blocking_overlay_detected=blk,
        overlay_coverage_ratio=cov,
        blocker_label=str(top.get("label") or "")[:120],
        blocker_dismiss_hint=str(top.get("dismiss") or "")[:80],
        blocker_is_top_layer=bool(top.get("isTopLayer", False)),
        blocker_is_fixed_or_sticky=bool(top.get("isFixedSticky", False)),
        blocker_pointer_events=str(top.get("pe") or "")[:24],
        hit_test_target_matched=raw.get("hit_test_target_matched"),
        in_shadow_dom=in_shadow,
        in_nested_frame=in_frame,
        is_task_portal=bool(top.get("isTaskPortal", False)) or has_portal,
        is_benign_floating=bool(top.get("isBenignFloating", False)) or has_benign,
        evidence_notes=tuple(notes),
    )


def evaluate_dom_verifier_with_obstruction(
    *,
    base_dom_verified: bool,
    base_dom_message: str,
    obstruction: Optional[DeterministicObstructionReport],
    triage: Optional[CompactSceneTriage] = None,
    requires_visible_access: bool = True,
) -> Dict[str, Any]:
    """Shadow-only reconciled verification outcome for Section 12 (does NOT alter production gate).

    Differentiates:
    - Genuine blocking overlay / unresolved error -> cannot count as user-visible success.
    - Benign floating widget / nonblocking toast -> does NOT block completion.
    - Data extraction only (`requires_visible_access=False`) -> notes obstruction without false fail.
    """
    obs_blk = bool(
        obstruction is not None
        and (
            obstruction.blocking_overlay_detected
            or obstruction.result_region_obstructed
            or obstruction.target_obstructed
        )
    )
    obs_benign = bool(
        obstruction is not None
        and obstruction.obstruction_kind in (
            ObstructionKind.BENIGN_FLOATING_WIDGET,
            ObstructionKind.NONBLOCKING_NOTIFICATION,
            ObstructionKind.ACTIVE_TASK_PORTAL,
        )
    )
    vis_blk = bool(
        triage is not None
        and triage.raw_valid
        and triage.blocking == TriageTriState.YES
        and triage.overlay in ("cookie", "modal", "auth", "captcha", "security")
    )
    vis_err = bool(triage is not None and triage.raw_valid and triage.error == TriageTriState.YES)
    vis_loading = bool(triage is not None and triage.raw_valid and triage.loading == TriageTriState.YES)
    vis_unknown = bool(triage is not None and (not triage.raw_valid or triage.malformed or triage.truncated))

    if not base_dom_verified:
        return {
            "reconciled_verified": False,
            "status": "NOT_VERIFIED_DOM",
            "reason": base_dom_message,
            "production_gate_changed": False,
        }

    if requires_visible_access and (obs_blk or vis_blk):
        src = "both" if (obs_blk and vis_blk) else ("deterministic_geometry" if obs_blk else "visual_triage")
        return {
            "reconciled_verified": False,
            "status": "BLOCKED_BY_OVERLAY",
            "reason": f"DOM verified results, but blocking overlay obscures visible access ({src}).",
            "source": src,
            "production_gate_changed": False,
        }
    if vis_err:
        return {
            "reconciled_verified": False,
            "status": "BLOCKED_BY_VISIBLE_ERROR",
            "reason": "Visible material error reported by compact visual triage.",
            "source": "visual_triage",
            "production_gate_changed": False,
        }
    if vis_loading:
        return {
            "reconciled_verified": False,
            "status": "STILL_LOADING",
            "reason": "Visible loading indicator still active over results.",
            "source": "visual_triage",
            "production_gate_changed": False,
        }
    if vis_unknown and not obs_blk:
        return {
            "reconciled_verified": False,
            "status": "UNCERTAIN_VISUAL_EVIDENCE",
            "reason": "Visual triage was malformed/truncated/unknown; refusing to assert clear visibility.",
            "source": "uncertain",
            "production_gate_changed": False,
        }
    if obs_benign:
        return {
            "reconciled_verified": True,
            "status": "VERIFIED_WITH_NONBLOCKING_WIDGET",
            "reason": f"Verified ({base_dom_message}); harmless nonblocking widget ignored.",
            "source": "consensus",
            "production_gate_changed": False,
        }
    if not requires_visible_access and (obs_blk or vis_blk):
        return {
            "reconciled_verified": True,
            "status": "VERIFIED_EXTRACTION_ONLY",
            "reason": "Extraction objective fulfilled from DOM; visual overlay noted for UX.",
            "source": "dom_aria",
            "production_gate_changed": False,
        }
    return {
        "reconciled_verified": True,
        "status": "VERIFIED_CLEAR",
        "reason": base_dom_message,
        "source": "consensus",
        "production_gate_changed": False,
    }


def inspect_live_control_states(page: Any) -> List[Dict[str, Any]]:
    """Read live JS checked/selected/aria-checked properties of form controls (Phase V3-A).

    Solves Playwright's `page.check()` updating the live DOM `.checked` property without
    mutating the serialized HTML `checked` attribute read by `page.content()`.
    Strictly read-only; zero hardcoded selectors; NEVER calls `page.aria_snapshot()`.
    """
    if page is None or not hasattr(page, "evaluate"):
        return []
    js = r"""() => {
      const out = [];
      const nodes = document.querySelectorAll('input[type="checkbox"],input[type="radio"],[role="checkbox"],[role="radio"],[role="switch"]');
      const lim = Math.min(nodes.length, 200);
      for (let i = 0; i < lim; i++) {
        const el = nodes[i];
        const id = el.id || '';
        const name = el.getAttribute('name') || '';
        let label = el.getAttribute('aria-label') || '';
        if (!label && id) {
          try {
            const lb = document.querySelector('label[for="' + CSS.escape(id) + '"]');
            if (lb) label = (lb.textContent || '').trim();
          } catch (_) {}
        }
        if (!label && el.closest && el.closest('label')) {
          label = (el.closest('label').textContent || '').trim();
        }
        if (!label) label = (el.textContent || '').trim();
        const ariaChecked = (el.getAttribute('aria-checked') || '').toLowerCase();
        const checked = Boolean(el.checked === true || ariaChecked === 'true');
        const ariaPressed = (el.getAttribute('aria-pressed') || '').toLowerCase();
        const selected = Boolean(el.selected === true || ariaPressed === 'true');
        out.push({
          id: id.slice(0, 80),
          name: name.slice(0, 80),
          label: label.replace(/\s+/g, ' ').slice(0, 120),
          checked: checked,
          selected: selected,
          role: (el.getAttribute('role') || el.getAttribute('type') || '').toLowerCase(),
        });
      }
      return out;
    }"""
    try:
        raw = page.evaluate(js)
        return [dict(r) for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    except Exception:
        return []


__all__ = [
    "inspect_page_obstructions",
    "evaluate_dom_verifier_with_obstruction",
    "inspect_live_control_states",
]
