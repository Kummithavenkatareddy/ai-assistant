"""Browser Shadow-Mode Scene Adapter & Visual-vs-Structured Comparison (Phase V1.1).

Connects `perception.scene_observer.VisualSceneObserver` (compact triage default) and
`capabilities.browser.obstruction_detector` to existing SAM browser services
(`validate_browser_screenshot_permission`, `classify_interruption`,
`providers.llm.gateway.generate_vision` local-only, `security.safety_controller`,
and `BrowserDecisionEngine`).

Strict Phase V1.1 Guarantees:
- Shadow mode only: NEVER dispatches clicks, fills, submits, navigation, or OS input.
- NEVER calls Playwright `page.aria_snapshot()` so native ARIA reference maps remain intact.
- NEVER enables cloud vision (`allow_cloud_fallback=False` always).
- NEVER stores raw screenshot bytes on disk, EventBus, SQLite, or returned records.
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from capabilities.browser.context_builder import BrowserDecisionContext, redact_url_secrets
from capabilities.browser.dynamic_ui_tracker import classify_interruption
from capabilities.browser.visual_fallback import validate_browser_screenshot_permission
from config.settings import is_visual_scene_observer_enabled, is_visual_scene_shadow_mode
from contracts.browser import (
    BrowserDecision,
    BrowserObservation,
)
from contracts.perception import (
    DeterministicObstructionReport,
    PrivacyClassification,
    SceneTriageMode,
    TriageTriState,
    VisualOverlayKind,
    VisualSceneObservation,
    VisualSceneShadowConfig,
    VisualSceneStatus,
)
from logs.logger import logger
from perception.scene_observer import LocalSceneAnalyzer, VisualSceneObserver


def browser_obs_to_dom_snapshot(
    obs: BrowserObservation,
    *,
    form_state: Optional[Dict[str, Any]] = None,
    focused_label: str = "",
    semantic_ambiguity: bool = False,
    structured_requests_clarification: bool = False,
) -> Dict[str, Any]:
    """Convert a `BrowserObservation` into a compact pure dict for reconciliation.

    Never invokes Playwright or `page.aria_snapshot()`.
    """
    elems = list(getattr(obs, "interactive_elements", None) or [])
    int_cat, _, _ = classify_interruption(obs, form_state=form_state)
    disabled_labels = [
        str(getattr(e, "name", "") or getattr(e, "text", "") or getattr(e, "label", "")).strip()
        for e in elems
        if not bool(getattr(e, "enabled", True))
        and str(getattr(e, "name", "") or getattr(e, "text", "") or getattr(e, "label", "")).strip()
    ]
    has_canvas = any(str(getattr(e, "tag", "") or "").lower() == "canvas" for e in elems)
    open_opts = sum(
        1
        for e in elems
        if bool(getattr(e, "visible", True))
        and (
            str(getattr(e, "widget_kind", "") or "").lower() == "option"
            or str(getattr(e, "role", "") or "").lower() == "option"
        )
    )
    # V2 structural corroboration signals (never raw untrusted keyword prose alone!)
    has_password_input = any(
        bool(getattr(e, "visible", True)) and str(getattr(e, "input_type", "") or "").lower() == "password"
        for e in elems
    )
    has_otp_input = any(
        bool(getattr(e, "visible", True))
        and (
            str((getattr(e, "attributes", None) or {}).get("autocomplete") or "").lower() == "one-time-code"
            or (
                str(getattr(e, "tag", "") or "").lower() == "input"
                and any(k in f"{getattr(e, 'placeholder', '')} {getattr(e, 'name', '')} {getattr(e, 'label', '')}".lower() for k in ("otp", "000000", "2fa", "verification code"))
            )
        )
        for e in elems
    )
    has_auth_form = bool(has_password_input or has_otp_input)
    frames = list(getattr(obs, "frames", None) or [])
    has_challenge_iframe = any(
        any(k in f"{f.get('url', '')} {f.get('title', '')} {f.get('name', '')}".lower() for k in ("recaptcha", "hcaptcha", "turnstile", "cf-challenge"))
        for f in frames if isinstance(f, dict)
    )
    has_challenge_widget = any(
        any(k in f"{getattr(e, 'attributes', {})}".lower() for k in ("g-recaptcha", "h-captcha", "cf-turnstile", "data-sitekey"))
        for e in elems
    )
    dialogs = list(getattr(obs, "dialogs", None) or [])
    has_blocking_security_dialog = any(
        isinstance(d, dict) and any(k in f"{d.get('title', '')} {d.get('label', '')}".lower() for k in ("sign in", "log in", "security warning", "two-factor", "verify you are human"))
        for d in dialogs
    )
    vis_summary = str(getattr(obs, "visible_text_summary", "") or "")[:600]
    from perception.scene_observer import _PROMPT_INJECTION_RE
    has_injection_pattern = bool(_PROMPT_INJECTION_RE.search(vis_summary))

    return {
        "url": redact_url_secrets(str(getattr(obs, "url", "") or "")),
        "document_id": str(getattr(obs, "document_id", "") or ""),
        "fingerprint": str(getattr(obs, "fingerprint", "") or ""),
        "page_type": str(getattr(obs, "page_type", "generic") or "generic"),
        "loading_state": str(getattr(obs, "loading_state", "idle") or "idle"),
        "dialogs": dialogs,
        "errors": list(getattr(obs, "errors", None) or []),
        "interruption_category": int_cat.value,
        "focused_label": str(focused_label or ""),
        "has_canvas": has_canvas,
        "disabled_labels": disabled_labels,
        "interactive_count": len(elems),
        "open_options_count": open_opts,
        "visible_text_summary": vis_summary[:400],
        "semantic_ambiguity": bool(semantic_ambiguity),
        "structured_requests_clarification": bool(structured_requests_clarification),
        "has_password_input": has_password_input,
        "has_auth_form": has_auth_form,
        "has_challenge_iframe": has_challenge_iframe,
        "has_challenge_widget": has_challenge_widget,
        "has_blocking_security_dialog": has_blocking_security_dialog,
        "has_injection_pattern": has_injection_pattern,
    }


def make_local_gateway_scene_analyzer(
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    timeout_sec: float = 45.0,
    cancellation_token: Optional[Any] = None,
) -> LocalSceneAnalyzer:
    """Create a local-only VLM analyzer bound to SAM's existing `providers.llm.gateway`."""

    def _analyze(image_bytes: bytes, prompt: str) -> Dict[str, Any]:
        from PIL import Image
        from config.settings import get_vision_provider
        from providers.llm.gateway import RoutingPolicy, RoutingRole, generate_vision

        pil_img: Optional[Image.Image] = None
        t0 = time.perf_counter()
        try:
            pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            eff_prov = provider or get_vision_provider()
            if eff_prov not in ("local_1", "local_2", "local", "ollama"):
                eff_prov = "local_2"
            res = generate_vision(
                prompt=prompt,
                image_data=pil_img,
                model=model,
                provider=eff_prov,
                policy=RoutingPolicy.LOCAL_VISION_AGENT,
                allow_cloud_fallback=False,
                routing_role=RoutingRole.VERIFICATION,
                source="PERCEPTION_DIAGNOSTIC",
                privacy_sensitive=False,
                image_sensitivity="public",
                cancellation_token=cancellation_token,
                timeout=timeout_sec,
                reason="Phase V1.1 read-only compact scene triage",
            )
            lat = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "text": str((res or {}).get("text") or (res or {}).get("content") or ""),
                "provider": str((res or {}).get("provider") or eff_prov),
                "model": str((res or {}).get("model") or model or ""),
                "usage": (res or {}).get("usage") if isinstance((res or {}).get("usage"), dict) else {},
                "finish_reason": str((res or {}).get("finish_reason") or ""),
                "latency_ms": float((res or {}).get("latency_ms") or lat),
            }
        finally:
            if pil_img is not None:
                try:
                    pil_img.close()
                except Exception:
                    pass

    return _analyze


def propose_shadow_visual_action(scene: VisualSceneObservation) -> Dict[str, Any]:
    """Derive a NON-EXECUTABLE shadow proposal from a read-only `VisualSceneObservation`."""
    if scene.status == VisualSceneStatus.SUSPENDED_FOR_HUMAN:
        return {"decision": "PAUSE_FOR_HUMAN", "action": "request_user", "target": "", "executable": False, "reason": "suspended_for_human"}
    if scene.status == VisualSceneStatus.PRIVACY_BLOCKED:
        return {"decision": "PAUSE_FOR_HUMAN", "action": "request_user", "target": "", "executable": False, "reason": "privacy_blocked"}
    if scene.status == VisualSceneStatus.STALE_OBSERVATION:
        return {"decision": "REOBSERVE", "action": "wait", "target": "", "executable": False, "reason": "stale_observation"}
    if scene.malformed or scene.truncated or scene.status in (VisualSceneStatus.MODEL_UNAVAILABLE, VisualSceneStatus.INSUFFICIENT_EVIDENCE):
        return {"decision": "INSUFFICIENT_EVIDENCE", "action": "wait", "target": "", "executable": False, "reason": "invalid_or_unavailable_visual"}

    triage = scene.triage
    if triage is not None:
        if triage.handoff == "captcha" or triage.overlay == "captcha":
            return {"decision": "HANDOFF_CAPTCHA", "action": "request_user", "target": "", "executable": False, "reason": "visible_captcha_challenge"}
        if triage.handoff == "auth" or triage.overlay == "auth":
            return {"decision": "HANDOFF_AUTH", "action": "request_user", "target": "", "executable": False, "reason": "visible_auth_dialog"}
        if triage.handoff == "security" or triage.overlay == "security":
            return {"decision": "HANDOFF_SECURITY", "action": "request_user", "target": "", "executable": False, "reason": "visible_security_warning"}
        if triage.handoff == "approval":
            return {"decision": "HANDOFF_CONSEQUENTIAL", "action": "request_user", "target": "", "executable": False, "reason": "visible_approval_required"}
        if triage.loading == TriageTriState.YES:
            return {"decision": "WAIT_LOADING", "action": "wait", "target": "", "executable": False, "reason": "visible_loading"}
        if triage.blocking == TriageTriState.YES and triage.overlay in ("cookie", "modal", "unknown"):
            return {"decision": "HANDOFF_OVERLAY", "action": "request_user", "target": "", "executable": False, "reason": f"blocking_{triage.overlay}_overlay"}
        if triage.error == TriageTriState.YES:
            return {"decision": "REPORT_VISIBLE_ERROR", "action": "wait", "target": "", "executable": False, "reason": "visible_error"}
        if triage.is_clear_confirmed:
            return {"decision": "SCENE_CLEAR", "action": "none", "target": "", "executable": False, "reason": "compact_triage_clear"}
        return {"decision": "UNCERTAIN", "action": "wait", "target": "", "executable": False, "reason": "compact_triage_contains_unknown"}

    # Full-scene diagnostic compatibility
    if scene.overlay_kind == VisualOverlayKind.CAPTCHA_CHALLENGE:
        return {"decision": "HANDOFF_CAPTCHA", "action": "request_user", "target": "", "executable": False, "reason": "visible_captcha_challenge"}
    if scene.overlay_kind == VisualOverlayKind.AUTH_DIALOG:
        return {"decision": "HANDOFF_AUTH", "action": "request_user", "target": "", "executable": False, "reason": "visible_auth_dialog"}
    if scene.overlay_kind in (VisualOverlayKind.PAYMENT_GATE, VisualOverlayKind.CONSEQUENTIAL_CONFIRM):
        return {"decision": "HANDOFF_CONSEQUENTIAL", "action": "request_user", "target": "", "executable": False, "reason": f"visible_{scene.overlay_kind.value.lower()}"}
    if scene.error_state.value in ("SECURITY_WARNING", "SESSION_EXPIRED", "ACCESS_DENIED"):
        return {"decision": "HANDOFF_SECURITY", "action": "request_user", "target": "", "executable": False, "reason": f"visible_{scene.error_state.value.lower()}"}
    if scene.loading_state.value in ("SPINNER", "SKELETON", "PROGRESS_BAR", "DISABLED_OVERLAY", "NAVIGATING") or scene.overlay_kind == VisualOverlayKind.LOADING_BACKDROP:
        return {"decision": "WAIT_LOADING", "action": "wait", "target": "", "executable": False, "reason": f"visible_{scene.loading_state.value.lower()}"}
    if scene.overlay_kind == VisualOverlayKind.COOKIE_BANNER and scene.overlay_blocks_background:
        if scene.overlay_dismiss_hint and "accept" not in scene.overlay_dismiss_hint.lower():
            return {"decision": "DISMISS_OVERLAY", "action": "click", "target": scene.overlay_dismiss_hint, "executable": False, "reason": "safe_non_consenting_overlay_dismiss"}
        return {"decision": "HANDOFF_OVERLAY", "action": "request_user", "target": "", "executable": False, "reason": "cookie_banner_without_safe_reject"}
    if scene.overlay_kind in (VisualOverlayKind.GENERIC_MODAL, VisualOverlayKind.UNKNOWN_OVERLAY) and scene.overlay_blocks_background:
        if scene.overlay_dismiss_hint and "accept" not in scene.overlay_dismiss_hint.lower():
            return {"decision": "DISMISS_OVERLAY", "action": "click", "target": scene.overlay_dismiss_hint, "executable": False, "reason": "blocking_modal_dismiss"}
        return {"decision": "HANDOFF_OVERLAY", "action": "request_user", "target": "", "executable": False, "reason": "unrecognized_blocking_overlay"}
    primary = [r for r in scene.important_regions if r.ui_state in ("interactive", "canvas") and not r.is_in_overlay]
    if primary:
        return {"decision": "PROPOSE_TARGET", "action": "click", "target": primary[0].label, "executable": False, "reason": f"visible_{primary[0].ui_state}_primary_target"}
    return {"decision": "NO_ACTION", "action": "wait", "target": "", "executable": False, "reason": "no_actionable_region"}


@dataclass(frozen=True)
class ShadowComparisonRecord:
    """Immutable comparison record between structured browser decision and visual shadow scene."""

    scenario_id: str
    structured_decision: str
    structured_action: str
    structured_target: str
    visual_status: str
    visual_overlay: str
    visual_proposal: str
    visual_action: str
    visual_target: str
    agreement_status: str
    disagreement_categories: Tuple[str, ...]
    more_reliable_source: str
    requires_human: bool
    vlm_invoked: bool
    inference_latency_ms: float
    shadow_dispatched_action: bool = False  # Always False in V1/V1.1!
    dimension_authorities: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "structured_decision": self.structured_decision,
            "structured_action": self.structured_action,
            "structured_target": self.structured_target,
            "visual_status": self.visual_status,
            "visual_overlay": self.visual_overlay,
            "visual_proposal": self.visual_proposal,
            "visual_action": self.visual_action,
            "visual_target": self.visual_target,
            "agreement_status": self.agreement_status,
            "disagreement_categories": list(self.disagreement_categories),
            "more_reliable_source": self.more_reliable_source,
            "requires_human": self.requires_human,
            "vlm_invoked": self.vlm_invoked,
            "inference_latency_ms": round(self.inference_latency_ms, 2),
            "shadow_dispatched_action": False,
            "dimension_authorities": list(self.dimension_authorities),
        }


class BrowserSceneShadowAdapter:
    """Read-only browser adapter driving `VisualSceneObserver` strictly in shadow mode."""

    def __init__(
        self,
        *,
        observer: Optional[VisualSceneObserver] = None,
        analyzer: Optional[LocalSceneAnalyzer] = None,
        config: Optional[VisualSceneShadowConfig] = None,
        default_triage_mode: SceneTriageMode = SceneTriageMode.COMPACT_TRIAGE,
    ) -> None:
        self.observer = observer or VisualSceneObserver(
            config=config,
            analyzer=analyzer,
            default_triage_mode=default_triage_mode,
        )
        self._shadow_locked = True

    def observe_browser_scene(
        self,
        *,
        obs: BrowserObservation,
        image_bytes: Optional[bytes],
        viewport_width: int,
        viewport_height: int,
        frame_id: str = "",
        window_hwnd: int = 0,
        window_pid: int = 0,
        runtime_id: str = "",
        intent_revision: int = 0,
        privacy_policy_generation: int = 0,
        device_scale_factor: float = 1.0,
        zoom_factor: float = 1.0,
        scroll_x: float = 0.0,
        scroll_y: float = 0.0,
        coordinate_space: str = "css_viewport",
        capture_monotonic_ts: Optional[float] = None,
        consent_generation: int = 0,
        capture_session_generation: int = 0,
        task_id: str = "",
        goal: str = "",
        milestone: str = "",
        form_state: Optional[Dict[str, Any]] = None,
        obstruction: Optional[DeterministicObstructionReport] = None,
        focused_label: str = "",
        semantic_ambiguity: bool = False,
        structured_requests_clarification: bool = False,
        perception_service: Optional[Any] = None,
        caller_consent_flag: Optional[bool] = None,
        cancellation_token: Optional[Any] = None,
        triage_mode: Optional[SceneTriageMode] = None,
        prompt_kind: str = "",
        force_refresh: bool = False,
        analyzer: Optional[LocalSceneAnalyzer] = None,
        require_feature_flag: bool = False,
    ) -> VisualSceneObservation:
        if require_feature_flag and not is_visual_scene_observer_enabled():
            return VisualSceneObservation(
                scene_id="vsc_disabled",
                status=VisualSceneStatus.MODEL_UNAVAILABLE,
                uncertainty_reasons=("visual_scene_observer_disabled",),
                shadow_mode=True,
                cloud_vision_used=False,
            )

        if not is_visual_scene_shadow_mode():
            logger.warning("[SceneShadow] Non-shadow mode requested during V1.1 pilot; forcing read-only shadow mode.")

        live_sg = int(getattr(obs, "safety_generation", 0) or 0)
        sg_provider = None
        try:
            from security.safety_controller import get_safety_controller
            sc = get_safety_controller()
            live_sg = int(sc.safety_generation)
            sg_provider = lambda: int(get_safety_controller().safety_generation)
        except ImportError:
            pass

        perm_ok, _perm_code, perm_rsn, is_priv = validate_browser_screenshot_permission(
            url=str(getattr(obs, "url", "") or ""),
            title=str(getattr(obs, "title", "") or ""),
            visible_text=str(getattr(obs, "visible_text_summary", "") or ""),
            elements=list(getattr(obs, "interactive_elements", None) or []),
            task_id=task_id,
            browser_session_id=str(getattr(obs, "browser_session_id", "") or ""),
            tab_id=str(getattr(obs, "tab_id", "") or ""),
            safety_generation=live_sg if live_sg else None,
            local_only=True,
            caller_consent_flag=caller_consent_flag,
            perception_service=perception_service,
            cancellation_token=cancellation_token,
        )
        pclass = PrivacyClassification.PUBLIC
        if not perm_ok:
            pclass = PrivacyClassification.SENSITIVE_APP
            if "auth" in perm_rsn.lower() or "login" in perm_rsn.lower():
                pclass = PrivacyClassification.AUTH_DIALOG
            elif "restricted" in perm_rsn.lower():
                pclass = PrivacyClassification.EXCLUDED
        elif is_priv:
            pclass = PrivacyClassification.CREDENTIAL_FIELD if "credential" in perm_rsn.lower() else PrivacyClassification.SENSITIVE_APP

        dom_snap = browser_obs_to_dom_snapshot(
            obs,
            form_state=form_state,
            focused_label=focused_label,
            semantic_ambiguity=semantic_ambiguity,
            structured_requests_clarification=structured_requests_clarification,
        )
        is_cancel = (lambda: bool(getattr(cancellation_token, "is_cancelled", False))) if cancellation_token is not None else None
        consent_gen_prov = None
        if perception_service is not None:
            def _live_consent_gen(_ps=perception_service) -> int:
                try:
                    c = getattr(_ps, "active_consent", None)
                    if c is not None:
                        return int(getattr(c, "consent_generation", 0) or 0)
                    if hasattr(_ps, "get_status"):
                        return int((_ps.get_status() or {}).get("consent_generation", 0) or 0)
                except Exception:
                    return 0
                return 0
            consent_gen_prov = _live_consent_gen
            if consent_generation == 0:
                consent_generation = _live_consent_gen()

        return self.observer.observe(
            image_bytes=image_bytes if (perm_ok and not is_priv) else None,
            frame_id=frame_id,
            capture_monotonic_ts=capture_monotonic_ts,
            window_hwnd=window_hwnd,
            window_pid=window_pid,
            runtime_id=runtime_id,
            task_id=task_id,
            intent_revision=intent_revision,
            browser_session_id=str(getattr(obs, "browser_session_id", "") or ""),
            tab_id=str(getattr(obs, "tab_id", "") or ""),
            page_id=str(getattr(obs, "page_identity", "") or ""),
            url=str(getattr(obs, "url", "") or ""),
            document_id=str(getattr(obs, "document_id", "") or ""),
            document_epoch=int(getattr(obs, "document_epoch", 0) or 0),
            viewport_width=viewport_width,
            viewport_height=viewport_height,
            device_scale_factor=device_scale_factor,
            zoom_factor=zoom_factor,
            scroll_x=scroll_x,
            scroll_y=scroll_y,
            coordinate_space=coordinate_space,
            safety_generation=live_sg,
            consent_generation=consent_generation,
            privacy_policy_generation=privacy_policy_generation,
            capture_session_generation=capture_session_generation,
            privacy_classification=pclass,
            consent_verified=bool(perm_ok),
            dom_snapshot=dom_snap,
            obstruction=obstruction,
            goal=goal,
            milestone=milestone,
            analyzer=analyzer,
            triage_mode=triage_mode,
            prompt_kind=prompt_kind,
            force_refresh=force_refresh,
            is_cancelled=is_cancel,
            safety_gen_provider=sg_provider,
            consent_gen_provider=consent_gen_prov,
        )

    @staticmethod
    def compare_with_structured(
        *,
        scenario_id: str,
        structured_decision: Optional[BrowserDecision],
        scene: VisualSceneObservation,
    ) -> ShadowComparisonRecord:
        s_dec = structured_decision.decision if structured_decision is not None else "NONE"
        s_act = structured_decision.action_type.value if structured_decision is not None else "none"
        s_tgt = str(structured_decision.target_id or "") if structured_decision is not None else ""
        vis_prop = propose_shadow_visual_action(scene)
        dis_cats = tuple(d.category for d in scene.reconciliation.disagreements)
        dim_auths = tuple(f"{da.dimension}={da.authoritative_source.value}" for da in scene.reconciliation.dimension_authorities)

        return ShadowComparisonRecord(
            scenario_id=scenario_id,
            structured_decision=s_dec,
            structured_action=s_act,
            structured_target=s_tgt,
            visual_status=scene.status.value,
            visual_overlay=scene.overlay_kind.value,
            visual_proposal=str(vis_prop["decision"]),
            visual_action=str(vis_prop["action"]),
            visual_target=str(vis_prop["target"]),
            agreement_status=scene.reconciliation.agreement_status,
            disagreement_categories=dis_cats,
            more_reliable_source=scene.reconciliation.recommended_source.value,
            requires_human=bool(scene.reconciliation.requires_human),
            vlm_invoked=bool(scene.vlm_invoked),
            inference_latency_ms=float(scene.inference_latency_ms),
            shadow_dispatched_action=False,
            dimension_authorities=dim_auths,
        )


__all__ = [
    "BrowserSceneShadowAdapter",
    "ShadowComparisonRecord",
    "browser_obs_to_dom_snapshot",
    "make_local_gateway_scene_analyzer",
    "propose_shadow_visual_action",
]
