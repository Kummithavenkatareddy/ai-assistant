"""Selective Visual Fallback for DOM-Insufficient Browser Observations (Phase 16 WP2).

Architecture invariants:
1. Triggered ONLY when DOM/accessibility grounding is genuinely insufficient.
2. Enforces strict provider-egress privacy BEFORE capturing or sending screenshots
   to any cloud vision provider.
3. Inspects actual configured vision providers (GeminiVisionProvider if GEMINI_API_KEY
   set; OllamaVisionProvider if OLLAMA_HOST/LOCAL_VISION_ENDPOINT set). Never downloads
   models or invents mock autonomy.
4. Requires screenshot identity, viewport dimensions, device scale factor, coordinate
   bounds validation, and live runtime element revalidation before actionability.
5. Fails closed (`VISUAL_FALLBACK_BLOCKED` / `REQUEST_USER`) when blocked or unavailable.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from capabilities.browser.context_builder import (
    BrowserDecisionContext,
    assess_browser_privacy,
    redact_url_secrets,
)
from contracts.browser import BrowserActionType, BrowserDecision
from logs.logger import logger


@dataclass
class VisualFallbackResult:
    """Structured result of selective screenshot-based grounding."""
    status: str  # GROUNDED, VISUAL_FALLBACK_BLOCKED, BLOCKED_PRIVACY, DOM_SUFFICIENT
    decision: Optional[BrowserDecision] = None
    provider_used: str = ""
    screenshot_id: str = ""
    viewport_width: int = 0
    viewport_height: int = 0
    device_scale_factor: float = 1.0
    reason: str = ""
    requires_human: bool = False
    coordinates: Optional[Dict[str, Any]] = None
    boxes_annotated: int = 0
    out_of_dom_highlight_used: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "provider_used": self.provider_used,
            "screenshot_id": self.screenshot_id,
            "viewport_width": self.viewport_width,
            "viewport_height": self.viewport_height,
            "device_scale_factor": self.device_scale_factor,
            "reason": self.reason,
            "requires_human": self.requires_human,
            "coordinates": self.coordinates,
            "boxes_annotated": self.boxes_annotated,
            "out_of_dom_highlight_used": self.out_of_dom_highlight_used,
        }


def is_dom_grounding_insufficient(ctx: BrowserDecisionContext) -> Tuple[bool, str]:
    """
    Determines whether DOM/accessibility grounding is insufficient and visual fallback
    should be evaluated.
    """
    candidates = getattr(ctx, "candidate_elements", None) or []
    if len(candidates) == 0:
        vis_txt = str(getattr(ctx, "last_observation_summary", "") or "").strip()
        forms = list(getattr(ctx, "forms", []) or [])
        pt = str(getattr(ctx, "page_type", "") or "").lower()
        vis_low = vis_txt.lower()
        if (
            len(vis_txt) >= 40
            and not forms
            and pt in ("", "generic", "article", "search_results")
            and not any(tok in vis_low for tok in ("captcha", "verify you are human", "sign in", "log in", "password"))
        ):
            return False, "visible_text_sufficient_for_reading"
        return True, "no_interactive_dom_elements"

    labeled_interactive = [
        c for c in candidates
        if c.get("enabled", True)
        and c.get("visible", True)
        and (c.get("name") or c.get("label") or c.get("placeholder") or c.get("text"))
        and (c.get("role") or "").lower() != "generic"
    ]
    if not labeled_interactive:
        return True, "unlabeled_or_generic_canvas_dom"

    failed = getattr(ctx, "failed_strategies", None) or []
    if len(failed) >= 2 and all("not found" in str(f.get("reason", "")).lower() or "stale" in str(f.get("reason", "")).lower() for f in failed[-2:]):
        return True, "repeated_dom_grounding_failure"

    return False, "dom_sufficient"


def discover_eligible_vision_providers(*, privacy_sensitive: bool = False) -> List[str]:
    """
    Inspects actual configured vision-capable providers without side effects or model downloads.
    Strictly excludes cloud providers when `privacy_sensitive=True`.
    """
    eligible: List[str] = []
    if os.getenv("OLLAMA_HOST") or os.getenv("LOCAL_VISION_ENDPOINT"):
        eligible.append("ollama_vision")
    if not privacy_sensitive:
        if os.getenv("GEMINI_API_KEY"):
            eligible.append("gemini_vision")
        elif os.getenv("OPENROUTER_API_KEY"):
            eligible.append("openrouter_vision")
        elif os.getenv("OPENAI_API_KEY"):
            eligible.append("openai_vision")
    return eligible


def annotate_screenshot_with_boxes(
    img_b64: str,
    candidates: List[Dict[str, Any]],
    vp_w: int,
    vp_h: int,
    *,
    max_boxes: int = 25,
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Draws Browser Use-style numbered bounding boxes ([1], [2], ...) over visible
    interactive bounding rectangles on a clean PNG/JPEG screenshot buffer.
    Only invoked strictly after ``assess_browser_privacy`` permits visual capture.
    """
    box_index: List[Dict[str, Any]] = []
    if not img_b64 or vp_w <= 0 or vp_h <= 0:
        return img_b64, box_index
    for c in candidates or []:
        if not isinstance(c, dict) or c.get("visible") is False:
            continue
        bbox = c.get("bounding_box") or c.get("bbox")
        if not isinstance(bbox, dict):
            continue
        try:
            x = max(0, min(vp_w - 1, int(round(float(bbox.get("x", 0))))))
            y = max(0, min(vp_h - 1, int(round(float(bbox.get("y", 0))))))
            w = max(4, min(vp_w - x, int(round(float(bbox.get("width", bbox.get("w", 0)))))))
            h = max(4, min(vp_h - y, int(round(float(bbox.get("height", bbox.get("h", 0)))))))
        except Exception:
            continue
        if w <= 2 or h <= 2:
            continue
        box_index.append({
            "box_id": len(box_index) + 1,
            "element_id": str(c.get("id") or ""),
            "label": str(c.get("name") or c.get("label") or c.get("text") or ""),
            "x": x,
            "y": y,
            "width": w,
            "height": h,
            "center_x": min(vp_w - 1, x + w // 2),
            "center_y": min(vp_h - 1, y + h // 2),
        })
        if len(box_index) >= max(1, max_boxes):
            break

    if not box_index:
        return img_b64, box_index
    try:
        from io import BytesIO
        from PIL import Image, ImageDraw  # type: ignore

        img = Image.open(BytesIO(base64.b64decode(img_b64))).convert("RGBA")
        draw = ImageDraw.Draw(img)
        iw, ih = img.size
        sx = iw / float(vp_w)
        sy = ih / float(vp_h)
        for item in box_index:
            x0 = int(round(item["x"] * sx))
            y0 = int(round(item["y"] * sy))
            x1 = min(iw - 1, int(round((item["x"] + item["width"]) * sx)))
            y1 = min(ih - 1, int(round((item["y"] + item["height"]) * sy)))
            draw.rectangle([x0, y0, x1, y1], outline=(255, 115, 0, 235), width=2)
            tag_lbl = f"[{item['box_id']}]"
            draw.rectangle([x0, max(0, y0 - 16), min(iw - 1, x0 + 28), y0], fill=(255, 115, 0, 235))
            draw.text((x0 + 2, max(0, y0 - 15)), tag_lbl, fill=(255, 255, 255, 255))
        buf = BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii"), box_index
    except Exception:
        return img_b64, box_index


class VisualFallbackResolver:
    """
    Selective visual grounding component reusing providers.vision / providers.llm.gateway.
    Requires explicit screenshot metadata + viewport validation before returning a BrowserDecision.
    """

    def resolve(
        self,
        ctx: BrowserDecisionContext,
        engine: Optional[Any] = None,
        screenshot_override: Optional[Dict[str, Any]] = None,
        vision_client: Optional[Any] = None,
        *,
        boxes: bool = False,
        highlight_rect: Optional[Dict[str, Any]] = None,
    ) -> VisualFallbackResult:
        insufficient, why = is_dom_grounding_insufficient(ctx)
        if not insufficient and screenshot_override is None and vision_client is None:
            return VisualFallbackResult(status="DOM_SUFFICIENT", reason=why)

        is_priv, priv_reason = assess_browser_privacy(
            url=ctx.current_url,
            title=ctx.page_title,
            visible_text=ctx.last_observation_summary,
        )
        eligible = discover_eligible_vision_providers(privacy_sensitive=is_priv)
        if not eligible and vision_client is None:
            if is_priv:
                return VisualFallbackResult(
                    status="BLOCKED_PRIVACY",
                    reason=f"Visual cloud egress blocked by privacy policy ({priv_reason}); no local vision provider configured.",
                    requires_human=True,
                )
            return VisualFallbackResult(
                status="VISUAL_FALLBACK_BLOCKED",
                reason="No eligible vision-capable provider configured for screenshot grounding; human assistance required.",
                requires_human=True,
            )

        # Capture or accept screenshot metadata
        shot = dict(screenshot_override or {})
        if not shot:
            if engine is None:
                from capabilities.browser.generic_engine import get_generic_browser_engine
                engine = get_generic_browser_engine()
            shot_res = engine.screenshot()
            if not shot_res.success:
                return VisualFallbackResult(
                    status="VISUAL_FALLBACK_BLOCKED",
                    reason=f"Screenshot capture failed: {shot_res.error or 'unknown error'}",
                    requires_human=True,
                )
            shot = dict(shot_res.extracted_data or {})

        shot_id = str(shot.get("screenshot_id") or f"shot_{uuid.uuid4().hex[:8]}")
        vp_w = int(shot.get("viewport_width") or 0)
        vp_h = int(shot.get("viewport_height") or 0)
        scale = float(shot.get("device_scale_factor") or 1.0)
        if vp_w <= 0 or vp_h <= 0:
            return VisualFallbackResult(
                status="VISUAL_FALLBACK_BLOCKED",
                screenshot_id=shot_id,
                reason="Screenshot lacks valid viewport dimensions; rejecting visual coordinate grounding.",
                requires_human=True,
            )

        img_b64 = str(shot.get("bytes_b64") or "")
        if not img_b64 and shot.get("path") and os.path.isfile(str(shot["path"])):
            try:
                with open(str(shot["path"]), "rb") as f:
                    img_b64 = base64.b64encode(f.read()).decode("ascii")
            except Exception:
                img_b64 = ""

        if not img_b64 and vision_client is None:
            return VisualFallbackResult(
                status="VISUAL_FALLBACK_BLOCKED",
                screenshot_id=shot_id,
                viewport_width=vp_w,
                viewport_height=vp_h,
                device_scale_factor=scale,
                reason="Screenshot bytes unavailable for vision grounding.",
                requires_human=True,
            )

        used_cdp_highlight = False
        if highlight_rect and engine is not None and getattr(engine, "page", None) is not None:
            from capabilities.browser.drivers.dom_overlay import highlight_rect_cdp
            used_cdp_highlight = highlight_rect_cdp(engine.page, highlight_rect, hide_before_screenshot=True)

        box_index: List[Dict[str, Any]] = []
        if boxes and img_b64 and not is_priv:
            img_b64, box_index = annotate_screenshot_with_boxes(
                img_b64,
                list(getattr(ctx, "candidate_elements", None) or []),
                vp_w,
                vp_h,
            )

        # Query vision model (strict JSON coordinate grounding or numbered box_id)
        provider_used = eligible[0] if eligible else "injected_vision"
        box_legend = (
            "\nNUMBERED BOXES:\n" + "\n".join(f"[{b['box_id']}] {b['label']} ({b['center_x']},{b['center_y']})" for b in box_index[:20])
            if box_index
            else ""
        )
        prompt = (
            "Locate ONE visible UI control on the screenshot to advance this goal.\n"
            f"GOAL: {ctx.goal}\n"
            f"MILESTONE: {ctx.current_milestone or 'GENERAL'}\n"
            f"VIEWPORT: {vp_w}x{vp_h} scale={scale}\n"
            f"SAFE_URL: {redact_url_secrets(ctx.current_url)}{box_legend}\n"
            "Return strict JSON only: "
            '{"action":"click","box_id":<optional_int>,"x":<int>,"y":<int>,"label":"<visible label>","expected_postcondition":"<what changes>","confidence":0.85}'
        )
        raw_out = ""
        try:
            if vision_client is not None:
                if hasattr(vision_client, "ground_target"):
                    parsed_res = vision_client.ground_target(
                        image_b64=img_b64,
                        prompt=prompt,
                        viewport=(vp_w, vp_h),
                    )
                    if isinstance(parsed_res, dict):
                        raw_out = json.dumps(parsed_res)
                    else:
                        raw_out = str(parsed_res or "")
                elif callable(vision_client):
                    out = vision_client(img_b64, prompt)
                    raw_out = json.dumps(out) if isinstance(out, dict) else str(out or "")
            else:
                if is_priv and not provider_used.startswith("ollama"):
                    return VisualFallbackResult(
                        status="BLOCKED_PRIVACY",
                        screenshot_id=shot_id,
                        viewport_width=vp_w,
                        viewport_height=vp_h,
                        device_scale_factor=scale,
                        reason=f"Blocked vision egress on private content ({priv_reason}).",
                        requires_human=True,
                    )
                from io import BytesIO
                from PIL import Image
                from core.request_context import get_request_metadata
                from providers.llm.gateway import RoutingPolicy, RoutingRole, generate_vision
                req_meta = get_request_metadata()
                cur_source = req_meta.get("source") or "TEXT"
                cur_sid = req_meta.get("session_id") or str(getattr(ctx, "session_id", "") or "")
                pil_image = Image.open(BytesIO(base64.b64decode(img_b64)))
                vis_res = generate_vision(
                    prompt=prompt,
                    image_data=pil_image,
                    provider="gemini" if provider_used == "gemini_vision" else None,
                    policy=RoutingPolicy.LOCAL_VISION_AGENT if provider_used.startswith("ollama") else RoutingPolicy.CLOUD_AGENT,
                    routing_role=RoutingRole.VERIFICATION,
                    source=cur_source,
                    session_id=cur_sid,
                    privacy_sensitive=is_priv,
                    reason="WP2 DOM-insufficient selective visual fallback",
                )
                raw_out = str(vis_res.get("text") or vis_res.get("content") or "")
        except Exception as exc:
            logger.warning(f"[VisualFallback] Vision provider '{provider_used}' failed: {exc}")
            return VisualFallbackResult(
                status="VISUAL_FALLBACK_BLOCKED",
                provider_used=provider_used,
                screenshot_id=shot_id,
                viewport_width=vp_w,
                viewport_height=vp_h,
                device_scale_factor=scale,
                reason=f"Vision provider '{provider_used}' unavailable or blocked: {exc}",
                requires_human=True,
            )

        parsed = _extract_json_dict(raw_out)
        if parsed and "box_id" in parsed and ("x" not in parsed or "y" not in parsed) and box_index:
            try:
                bid = int(parsed["box_id"])
                matched_box = next((b for b in box_index if b["box_id"] == bid), None)
                if matched_box is not None:
                    parsed["x"] = matched_box["center_x"]
                    parsed["y"] = matched_box["center_y"]
                    parsed.setdefault("label", matched_box["label"])
            except Exception:
                pass
        if not parsed or "x" not in parsed or "y" not in parsed:
            return VisualFallbackResult(
                status="VISUAL_FALLBACK_BLOCKED",
                provider_used=provider_used,
                screenshot_id=shot_id,
                viewport_width=vp_w,
                viewport_height=vp_h,
                device_scale_factor=scale,
                reason="Vision response lacked valid grounded x/y coordinates.",
                requires_human=True,
            )

        try:
            x = int(round(float(parsed["x"])))
            y = int(round(float(parsed["y"])))
            conf = float(parsed.get("confidence", 0.0))
        except Exception:
            return VisualFallbackResult(
                status="VISUAL_FALLBACK_BLOCKED",
                provider_used=provider_used,
                screenshot_id=shot_id,
                viewport_width=vp_w,
                viewport_height=vp_h,
                device_scale_factor=scale,
                reason="Malformed visual coordinates returned by vision model.",
                requires_human=True,
            )

        if x < 0 or y < 0 or x > vp_w or y > vp_h or conf < 0.5:
            return VisualFallbackResult(
                status="VISUAL_FALLBACK_BLOCKED",
                provider_used=provider_used,
                screenshot_id=shot_id,
                viewport_width=vp_w,
                viewport_height=vp_h,
                device_scale_factor=scale,
                reason=f"Visual coordinates ({x}, {y}) outside viewport ({vp_w}x{vp_h}) or low confidence ({conf:.2f}).",
                requires_human=True,
            )

        coords_meta = {
            "x": x,
            "y": y,
            "screenshot_id": shot_id,
            "viewport_width": vp_w,
            "viewport_height": vp_h,
            "device_scale_factor": scale,
            "label": str(parsed.get("label") or ""),
            "provider": provider_used,
        }
        decision = BrowserDecision(
            decision="ACT",
            action_type=BrowserActionType.CLICK,
            target_id=f"visual:{x},{y}",
            value=str(parsed.get("label") or ""),
            reason=f"Visual fallback grounded target '{parsed.get('label', '')}' at ({x}, {y}) via {provider_used}",
            confidence=conf,
            observation_id=ctx.observation_id,
            expected_postcondition=str(parsed.get("expected_postcondition") or "Visual target click advances page state"),
            milestone=str(ctx.current_milestone or ""),
            arguments={"visual_coordinates": coords_meta},
            requires_visual_fallback=True,
            visual_target_bbox=coords_meta,
        )
        return VisualFallbackResult(
            status="GROUNDED",
            decision=decision,
            provider_used=provider_used,
            screenshot_id=shot_id,
            viewport_width=vp_w,
            viewport_height=vp_h,
            device_scale_factor=scale,
            reason="Visual coordinates grounded cleanly within viewport.",
            requires_human=False,
            coordinates=coords_meta,
            boxes_annotated=len(box_index),
            out_of_dom_highlight_used=used_cdp_highlight,
        )


def _extract_json_dict(raw: str) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw)
    candidate = m.group(1) if m else raw
    m_obj = re.search(r"\{[\s\S]*\}", candidate)
    if not m_obj:
        return None
    try:
        val = json.loads(m_obj.group(0))
        return val if isinstance(val, dict) else None
    except Exception:
        return None


__all__ = [
    "VisualFallbackResult",
    "VisualFallbackResolver",
    "annotate_screenshot_with_boxes",
    "is_dom_grounding_insufficient",
    "discover_eligible_vision_providers",
]
