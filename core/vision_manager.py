"""
Neural Vision Manager — the single interface for all vision operations.

All modules (ConversationManager, ExecutiveAgent, ActionExecutor,
DesktopContextManager) access vision through this manager. No module
calls providers or screen capture directly.

Thread-safe singleton via get_vision_manager().
"""

import json
import os
import time
import threading
from datetime import datetime
from typing import Optional, List, Dict, Any, Tuple

from PIL import Image

from logs.logger import logger
from contracts.vision import (
    BoundingBox,
    DetectedElement,
    VisualScene,
    CaptureResult,
)
from services.vision.object_cache import ObjectCache
from services.vision.screen_capture import (
    capture_entire_screen,
    capture_active_window,
    capture_region,
)
from providers.vision.base_provider import VisionProviderBase
from providers.vision.gemini_provider import GeminiVisionProvider
from providers.vision.ollama_provider import OllamaVisionProvider

# New visual grounding imports
from services.vision.ui_grounding import GroundedElement, ground_scene_elements
from services.vision.scene_tracker import SceneTracker
from services.vision.spatial_reasoner import SpatialReasoner
from services.vision.ranking_engine import RankingEngine, resolve_ordinal_match

from enum import Enum

class LocalVisionState(str, Enum):
    LOCAL_VISION_SUCCESS = "LOCAL_VISION_SUCCESS"
    LOCAL_VISION_NO_RESULT = "LOCAL_VISION_NO_RESULT"
    LOCAL_VISION_ERROR = "LOCAL_VISION_ERROR"
    LOCAL_VISION_TIMEOUT = "LOCAL_VISION_TIMEOUT"

# Minimum mean confidence for local vision results to be trusted.
_LOCAL_VISION_CONFIDENCE_THRESHOLD = 0.65

# Timeout (seconds) for local vision inference before falling back to cloud.
_LOCAL_VISION_TIMEOUT = int(os.getenv("LOCAL_VISION_TIMEOUT_SEC", "45"))


class VisionManager:
    """
    Orchestrates screen capture, provider routing, scene caching,
    memory persistence, and structured output for all vision operations.
    Exposes high-level visual grounding and spatial query APIs.
    """

    def __init__(self, provider_name: str = "gemini", cache_ttl: float = 30.0):
        self._providers: Dict[str, VisionProviderBase] = {
            "gemini": GeminiVisionProvider(),
            "ollama": OllamaVisionProvider(),
        }
        self._active_provider_name: str = provider_name
        self._cache = ObjectCache(ttl_seconds=cache_ttl)
        self._tracker = SceneTracker()
        self._lock = threading.Lock()
        try:
            from config.settings import get_vision_provider, get_model_profile  # noqa: PLC0415
            eff_vp = get_vision_provider()
            eff_prof = get_model_profile()
            logger.info(
                f"[VisionManager] Initialized — legacy_fallback_provider='{provider_name}', "
                f"effective_gateway_vision_provider='{eff_vp}', model_profile='{eff_prof}', cache_ttl={cache_ttl}s"
            )
        except Exception:
            logger.info(f"[VisionManager] Initialized — provider='{provider_name}', cache_ttl={cache_ttl}s")

    # ── Provider management ─────────────────────────────────────────────

    @property
    def active_provider(self) -> VisionProviderBase:
        return self._providers.get(self._active_provider_name, self._providers["gemini"])

    @property
    def active_provider_name(self) -> str:
        return self._active_provider_name

    def set_provider(self, provider_name: str) -> None:
        """Dynamically switches the active vision provider."""
        name = provider_name.lower().strip()
        if name in self._providers:
            self._active_provider_name = name
            logger.info(f"[VisionManager] Switched provider to '{name}'")
        else:
            logger.warning(f"[VisionManager] Unknown provider '{name}', keeping '{self._active_provider_name}'")

    def register_provider(self, name: str, provider: VisionProviderBase) -> None:
        """Registers a custom vision provider."""
        self._providers[name.lower().strip()] = provider
        logger.info(f"[VisionManager] Registered provider '{name}'")

    # ── Cache management ────────────────────────────────────────────────

    @property
    def cache(self) -> ObjectCache:
        return self._cache

    def invalidate_cache(self) -> None:
        """Clears the vision cache (called on context change)."""
        self._cache.invalidate()

    def _get_context_key(self) -> str:
        """Builds the context key from current desktop state."""
        try:
            from core.desktop_context_manager import get_desktop_context_manager
            ctx = get_desktop_context_manager().get_desktop_context()
            return ObjectCache.make_context_key(
                foreground_app=ctx.get("foreground_app", ""),
                window_title=ctx.get("window_title", ""),
                browser_url=ctx.get("browser_url", ""),
            )
        except Exception:
            return "unknown"

    # ── Local model vision helper ─────────────────────────────────────────

    def _analyze_with_local_model(
        self, image: "Image.Image", prompt: str, capture: CaptureResult
    ) -> Tuple[LocalVisionState, Optional[VisualScene]]:
        """
        Attempts scene analysis via the configured local vision endpoint (`local_2` / `local`).
        Returns (LocalVisionState, Optional[VisualScene]).
        """
        try:
            from providers.llm.factory import get_provider

            provider_key = "local_2"
            try:
                from config.settings import get_vision_provider

                vp = get_vision_provider()
                if vp in ("local_1", "local_2", "local"):
                    provider_key = vp
            except Exception:
                pass

            local_prov = get_provider(provider_key)
            res = local_prov.vision(
                prompt=prompt,
                image_data=image,
                timeout=_LOCAL_VISION_TIMEOUT,
            )
            raw_text = str(res.get("text") or res.get("content") or "")
            if not raw_text.strip():
                logger.info("[VISION] Local vision returned empty text (LOCAL_VISION_NO_RESULT).")
                return LocalVisionState.LOCAL_VISION_NO_RESULT, None

            try:
                result_dict = json.loads(raw_text)
                raw_json_text = json.dumps(result_dict)
            except Exception:
                raw_json_text = raw_text

            scene = self._parse_scene_response(raw_json_text, capture)
            scene.provider = str(res.get("provider") or provider_key)

            # Confidence gate — reject if mean confidence is below threshold.
            if scene.elements:
                mean_conf = sum(e.confidence for e in scene.elements) / len(scene.elements)
                if mean_conf < _LOCAL_VISION_CONFIDENCE_THRESHOLD:
                    logger.info(
                        f"[VISION] Local vision confidence too low "
                        f"({mean_conf:.2f} < {_LOCAL_VISION_CONFIDENCE_THRESHOLD}). (LOCAL_VISION_NO_RESULT)"
                    )
                    return LocalVisionState.LOCAL_VISION_NO_RESULT, None
                logger.info(
                    f"[VISION] Local vision accepted — "
                    f"elements={len(scene.elements)}, mean_conf={mean_conf:.2f} (LOCAL_VISION_SUCCESS)"
                )
                return LocalVisionState.LOCAL_VISION_SUCCESS, scene
            if scene.summary:
                logger.info("[VISION] Local vision returned summary scene without discrete elements.")
                return LocalVisionState.LOCAL_VISION_SUCCESS, scene

            logger.info("[VISION] Local vision returned no elements (LOCAL_VISION_NO_RESULT).")
            return LocalVisionState.LOCAL_VISION_NO_RESULT, None

        except TimeoutError as exc:
            logger.warning(f"[VISION] Local vision timed out ({exc}) (LOCAL_VISION_TIMEOUT).")
            return LocalVisionState.LOCAL_VISION_TIMEOUT, None
        except Exception as exc:
            if "timeout" in str(exc).lower() or "timed out" in str(exc).lower():
                logger.warning(f"[VISION] Local vision timed out ({exc}) (LOCAL_VISION_TIMEOUT).")
                return LocalVisionState.LOCAL_VISION_TIMEOUT, None
            logger.debug(f"[VisionManager] Local vision endpoint error: {exc}")
            return LocalVisionState.LOCAL_VISION_ERROR, None

    @staticmethod
    def _is_cloud_egress_safe(context_key: str, question: str = "", allow_cloud_fallback: bool = True) -> Tuple[bool, str]:
        """Fail closed on cloud vision egress when policy, sensitivity, or unknown context prohibits escalation."""
        if not allow_cloud_fallback:
            return False, "caller_disallowed"
        try:
            from config.settings import is_cloud_inference_allowed
            if not is_cloud_inference_allowed():
                return False, "cloud_policy_disabled"
        except Exception:
            return False, "policy_check_failed"
        ctx_low = str(context_key or "").strip().lower()
        if not ctx_low or ctx_low == "unknown":
            return False, "unknown_context_fail_closed"
        sensitive_markers = (
            "password", "1password", "bitwarden", "keepass", "credential",
            "bank", "incognito", "inprivate", "private browsing", "secret",
            "api_key", "apikey", "bearer", ".env", ".pem", "id_rsa",
        )
        combined = f"{ctx_low} {str(question or '').lower()}"
        for marker in sensitive_markers:
            if marker in combined:
                return False, f"sensitive_context:{marker}"
        return True, "allowed"

    # ── Core vision methods ─────────────────────────────────────────────

    def describe_screen(self, question: str = "What is on the screen?", allow_cloud_fallback: bool = True) -> VisualScene:
        """
        Full scene description of the primary monitor.
        Local model first → cloud fallback only when allow_cloud_fallback is True.
        """
        context_key = self._get_context_key()
        cached = self._cache.get(context_key)
        if cached is not None:
            logger.info(f"[VISION] describe_screen — CACHE HIT")
            return cached

        start = time.time()
        capture = capture_entire_screen()

        # 1. Try local model first
        state, local_scene = self._analyze_with_local_model(capture.image, question, capture)
        if state == LocalVisionState.LOCAL_VISION_SUCCESS and local_scene is not None:
            latency = time.time() - start
            self._cache.put(context_key, local_scene)
            self._log_and_persist(question, local_scene, latency)
            return local_scene

        # 2. Cloud provider fallback (fail closed if sensitivity unknown/confidential or policy disallows)
        egress_ok, egress_reason = self._is_cloud_egress_safe(context_key, question, allow_cloud_fallback)
        if not egress_ok or state == LocalVisionState.LOCAL_VISION_NO_RESULT:
            logger.info(f"[VISION] Cloud fallback blocked/skipped (state={state.value}, reason={egress_reason}).")
            empty_scene = VisualScene(
                elements=[],
                summary="No visual elements detected.",
                ocr_text="",
                resolution=capture.resolution if hasattr(capture, "resolution") else (0, 0),
                timestamp=str(capture.timestamp) if hasattr(capture, "timestamp") else "",
                provider="local"
            )
            return empty_scene

        logger.info(f"[VISION] Cascading to cloud provider '{self._active_provider_name}'...")
        raw = self.active_provider.analyze(capture.image, question)
        scene = self._parse_scene_response(raw, capture)
        latency = time.time() - start

        self._cache.put(context_key, scene)
        self._log_and_persist(question, scene, latency)
        return scene

    def describe_region(
        self, bbox: Tuple[int, int, int, int], question: str = "What is in this region?", allow_cloud_fallback: bool = True
    ) -> VisualScene:
        """
        Scene description for a specific screen region.
        Local model first → cloud fallback (no caching).
        """
        start = time.time()
        capture = capture_region(bbox)

        # 1. Try local model first
        state, local_scene = self._analyze_with_local_model(capture.image, question, capture)
        if state == LocalVisionState.LOCAL_VISION_SUCCESS and local_scene is not None:
            latency = time.time() - start
            self._log_and_persist(question, local_scene, latency)
            return local_scene

        # 2. Cloud provider fallback (fail closed on unknown/sensitive/disallowed context)
        context_key = self._get_context_key()
        egress_ok, egress_reason = self._is_cloud_egress_safe(context_key, question, allow_cloud_fallback)
        if not egress_ok:
            logger.info(f"[VISION] Cloud fallback disallowed for region inspect (state={state.value}, reason={egress_reason}).")
            return VisualScene(
                elements=[],
                summary="No visual elements detected in region.",
                ocr_text="",
                resolution=capture.resolution if hasattr(capture, "resolution") else (0, 0),
                timestamp=str(capture.timestamp) if hasattr(capture, "timestamp") else "",
                provider="local"
            )

        raw = self.active_provider.analyze(capture.image, question)
        scene = self._parse_scene_response(raw, capture)
        latency = time.time() - start

        self._log_and_persist(question, scene, latency)
        return scene

    def find_element(self, query: str, allow_cloud_fallback: bool = True) -> List[DetectedElement]:
        """
        Locates UI elements matching the query on the current screen.
        Local model first → cloud fallback only if allow_cloud_fallback is True.
        """
        start = time.time()
        capture = capture_entire_screen()

        # 1. Try local model grounding
        state, local_scene = self._analyze_with_local_model(
            capture.image,
            f"Find all UI elements matching: {query}",
            capture,
        )
        if state == LocalVisionState.LOCAL_VISION_SUCCESS and local_scene is not None and local_scene.elements:
            latency = time.time() - start
            logger.info(
                f"[VisionManager] find_element (local) — query='{query}', "
                f"found={len(local_scene.elements)}, latency={latency:.2f}s"
            )
            return local_scene.elements

        # 2. Cloud provider fallback (fail closed on unknown/sensitive/disallowed context)
        context_key = self._get_context_key()
        egress_ok, egress_reason = self._is_cloud_egress_safe(context_key, query, allow_cloud_fallback)
        if not egress_ok:
            logger.info(f"[VISION] Cloud fallback disallowed for find_element (query='{query}', reason={egress_reason}).")
            return []

        elements = self.active_provider.find_element(capture.image, query)
        latency = time.time() - start

        logger.info(
            f"[VisionManager] find_element (cloud) — query='{query}', "
            f"found={len(elements)}, latency={latency:.2f}s, "
            f"provider={self._active_provider_name}"
        )
        return elements

    def answer_visual_question(self, question: str, allow_cloud_fallback: bool = True) -> str:
        """Free-form visual QA about the current screen (local-first, privacy-gated)."""
        start = time.time()
        capture = capture_entire_screen()
        state, local_scene = self._analyze_with_local_model(capture.image, question, capture)
        if state == LocalVisionState.LOCAL_VISION_SUCCESS and local_scene is not None:
            return local_scene.summary or ""

        context_key = self._get_context_key()
        egress_ok, egress_reason = self._is_cloud_egress_safe(context_key, question, allow_cloud_fallback)
        if not egress_ok:
            logger.info(f"[VISION] Cloud fallback disallowed for visual QA (reason={egress_reason}).")
            return ""

        answer = self.active_provider.answer(question, capture.image)
        latency = time.time() - start

        logger.info(
            f"[VisionManager] answer_visual_question — "
            f"question='{question[:80]}', latency={latency:.2f}s, "
            f"provider={self._active_provider_name}"
        )
        return answer

    def locate_text(self, text: str) -> List[DetectedElement]:
        """Find elements containing specific text on screen."""
        return self.find_element(f"text that reads '{text}'")

    def locate_icon(self, description: str) -> List[DetectedElement]:
        """Find icons matching a description on screen."""
        return self.find_element(f"icon that looks like {description}")

    def locate_button(self, label: str) -> List[DetectedElement]:
        """Find buttons with a specific label on screen."""
        return self.find_element(f"button labeled '{label}'")

    def locate_image(self, description: str) -> List[DetectedElement]:
        """Find image elements matching a description on screen."""
        return self.find_element(f"image showing {description}")

    # ── Grounded Spatial reasoning APIs ──────────────────────────────────

    def ground_scene(self) -> List[GroundedElement]:
        """
        Extracts visual elements of the current cached or fresh scene
        and grounds them with structural properties, centers, and hierarchy.
        Performs target tracking to preserve stable IDs across turn runs.
        """
        scene = self._cache.cached_scene
        if scene is None:
            scene = self.describe_screen()
            
        grounded = ground_scene_elements(scene)
        
        # Track elements across captures to keep IDs consistent
        return self._tracker.track_scene(grounded)

    def find_best_match(self, query: str) -> List[GroundedElement]:
        """Searches for elements matching query by label or text content."""
        elements = self.ground_scene()
        query_lower = query.lower().strip()
        
        matches = []
        for e in elements:
            if query_lower in e.label.lower() or query_lower in e.text.lower():
                matches.append(e)
                
        logger.info(f"[VisionManager] find_best_match — query='{query}', matches={len(matches)}")
        return matches

    def resolve_reference(self, query: str, context: List[GroundedElement]) -> Optional[GroundedElement]:
        """
        Resolves directional or structural references (e.g. 'left one', 'largest')
        against a set of candidate GroundedElements.
        """
        if not context:
            return None
            
        q = query.lower().strip()
        
        if "left" in q:
            return SpatialReasoner.left_most(context)
        elif "right" in q:
            return SpatialReasoner.right_most(context)
        elif "top" in q or "above" in q or "upper" in q:
            return SpatialReasoner.top_most(context)
        elif "bottom" in q or "below" in q or "lower" in q:
            return SpatialReasoner.bottom_most(context)
        elif "largest" in q or "biggest" in q:
            return SpatialReasoner.largest(context)
        elif "smallest" in q:
            return SpatialReasoner.smallest(context)
        elif "center" in q or "middle" in q:
            return SpatialReasoner.closest_to_center(context)
            
        return None

    def rank_matches(self, matches: List[GroundedElement], strategy: str) -> List[GroundedElement]:
        """Sorts/ranks matches using strategy from RankingEngine."""
        return RankingEngine.rank(matches, strategy)

    def resolve_ordinal(self, matches: List[GroundedElement], ordinal_text: str) -> Optional[GroundedElement]:
        """Resolves ordinal word choice ('first', 'second', 'last') from matched list."""
        return resolve_ordinal_match(matches, ordinal_text)

    # ── Context access for other modules ────────────────────────────────

    def get_cached_context(self) -> Optional[Dict[str, Any]]:
        """
        Returns a lightweight context dict from the cached scene
        for injection into LLM prompts. Does NOT trigger a new capture.
        """
        scene = self._cache.cached_scene
        if scene is None:
            return None
        return {
            "summary": scene.summary,
            "elements": [e.to_dict() for e in scene.elements[:10]],  # Top 10 elements
            "ocr_text": scene.ocr_text[:500] if scene.ocr_text else "",
            "timestamp": scene.timestamp,
            "provider": scene.provider,
        }

    def get_planner_context(self) -> Optional[str]:
        """
        Returns a formatted string for the ExecutiveAgent planner.
        Includes scene summary + element list for visual reasoning.
        Does NOT trigger a new capture.
        """
        scene = self._cache.cached_scene
        if scene is None:
            return None

        lines = [f"Visual Context (cached {scene.timestamp}):"]
        lines.append(f"  Summary: {scene.summary}")
        if scene.elements:
            lines.append(f"  Visible Elements ({len(scene.elements)}):")
            for i, e in enumerate(scene.elements[:15]):
                lines.append(f"    [{i+1}] {e.type}: '{e.label}' (confidence={e.confidence:.2f})")
        if scene.ocr_text:
            lines.append(f"  OCR Text (excerpt): {scene.ocr_text[:300]}")
        return "\n".join(lines)

    # ── Read-only local perception integration (Phase P0-B) ──────────────────

    def analyze_recent_observation(
        self,
        prompt: str,
        *,
        consumer_id: str = "vision_manager",
        requested_scope: Optional[Any] = None,
        after_monotonic: Optional[float] = None,
        max_age_sec: float = 5.0,
        perception_service: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        allow_cloud_fallback: bool = False,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        timeout_sec: float = 30.0,
    ) -> Dict[str, Any]:
        """Explicit read-only visual query against a permitted frame from PerceptionService.

        Never triggers automatically on capture heartbeats, rejects unauthorized/stale/
        non-public observations fail-closed, uses the configured local vision endpoint
        via providers.llm.gateway.generate_vision, and discards late results after
        cancellation or consent revocation.
        """
        import io as _io  # noqa: PLC0415
        from PIL import Image as _PILImage  # noqa: PLC0415
        from contracts.perception import (  # noqa: PLC0415
            CaptureFailureReason,
            FrameAccessRequest,
            PrivacyClassification,
        )
        from perception.service import get_perception_service  # noqa: PLC0415
        from providers.llm.gateway import RoutingPolicy, generate_vision  # noqa: PLC0415

        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            return {
                "available": False,
                "success": False,
                "status": "cancelled",
                "reason": "cancelled",
                "text": "",
            }

        try:
            from security.safety_controller import get_safety_controller
            if get_safety_controller().is_emergency_stopped:
                return {
                    "available": False,
                    "success": False,
                    "status": "blocked",
                    "reason": "emergency_stop_active",
                    "text": "",
                }
        except ImportError:
            pass

        svc = perception_service or get_perception_service()
        req = FrameAccessRequest(
            consumer_id=consumer_id,
            requested_scope=requested_scope,
            require_captured_after_monotonic=after_monotonic,
            max_age_sec=max_age_sec,
            include_image_bytes=True,
            allow_cloud_egress=bool(allow_cloud_fallback),
        )
        obs = svc.get_observation(req)
        if not obs.available or not obs.encoded_image_bytes or obs.metadata is None:
            return {
                "available": False,
                "success": False,
                "status": "unavailable",
                "reason": obs.failure_reason.value,
                "detail": obs.detail,
                "text": "",
            }

        meta = obs.metadata
        if meta.privacy_class != PrivacyClassification.PUBLIC:
            return {
                "available": False,
                "success": False,
                "status": "blocked",
                "reason": CaptureFailureReason.PRIVACY_BLOCKED.value,
                "detail": f"non_public:{meta.privacy_class.value}",
                "text": "",
            }

        svc.note_visual_inference_request()
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            return {
                "available": False,
                "success": False,
                "status": "cancelled",
                "reason": "cancelled_before_inference",
                "text": "",
            }
        try:
            from security.safety_controller import get_safety_controller
            if get_safety_controller().is_emergency_stopped:
                return {
                    "available": False,
                    "success": False,
                    "status": "blocked",
                    "reason": "emergency_stop_before_inference",
                    "text": "",
                }
        except ImportError:
            pass

        pil_img: Optional[Any] = None
        try:
            pil_img = _PILImage.open(_io.BytesIO(obs.encoded_image_bytes)).convert("RGB")
            res = generate_vision(
                prompt=prompt,
                image_data=pil_img,
                model=model,
                provider=provider,
                policy=RoutingPolicy.LOCAL_VISION_AGENT,
                allow_cloud_fallback=bool(allow_cloud_fallback),
                privacy_sensitive=False,
                image_sensitivity="public",
                cancellation_token=cancellation_token,
                timeout=timeout_sec,
                source="PERCEPTION_DIAGNOSTIC",
                trigger="EXPLICIT_VISUAL_QUERY",
            )
        except Exception as exc:
            return {
                "available": False,
                "success": False,
                "status": "unavailable",
                "reason": "local_vision_unavailable",
                "detail": str(exc)[:180],
                "text": "",
            }
        finally:
            if pil_img is not None:
                try:
                    pil_img.close()
                except Exception:
                    pass

        # Discard late response if cancelled OR consent/session invalidated mid-inference
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            return {
                "available": False,
                "success": False,
                "status": "cancelled",
                "reason": "late_response_discarded",
                "text": "",
            }
        try:
            from security.safety_controller import get_safety_controller
            if get_safety_controller().is_emergency_stopped:
                return {
                    "available": False,
                    "success": False,
                    "status": "discarded",
                    "reason": "late_response_discarded_emergency_stop",
                    "text": "",
                }
        except ImportError:
            pass
        if isinstance(res, dict) and res.get("cancelled"):
            return {
                "available": False,
                "success": False,
                "status": "cancelled",
                "reason": str(res.get("reason") or "cancelled"),
                "text": "",
            }

        st_now = svc.get_status()
        if (
            not st_now.get("has_consent")
            or st_now.get("consent_generation") != meta.consent_generation
            or st_now.get("capture_session_id") != meta.capture_session_id
        ):
            return {
                "available": False,
                "success": False,
                "status": "discarded",
                "reason": CaptureFailureReason.STALE_GENERATION.value,
                "detail": "consent_or_session_changed_during_inference",
                "text": "",
            }

        if not isinstance(res, dict) or not res.get("success", bool(res.get("text") or res.get("content"))):
            return {
                "available": False,
                "success": False,
                "status": str((res or {}).get("status") or "unavailable") if isinstance(res, dict) else "unavailable",
                "reason": str((res or {}).get("reason") or "local_vision_unavailable") if isinstance(res, dict) else "unavailable",
                "text": "",
            }

        return {
            "available": True,
            "success": True,
            "status": "ok",
            "text": str(res.get("text") or res.get("content") or ""),
            "provider": str(res.get("provider") or provider or ""),
            "model": str(res.get("model") or model or ""),
            "latency_ms": float(res.get("latency_ms", 0.0) or 0.0),
            "frame_seq": meta.frame_seq,
            "capture_start_monotonic": meta.capture_start_monotonic,
            "geometry": meta.geometry.to_public_dict(),
            "privacy_class": meta.privacy_class.value,
        }

    # ── Legacy compatibility ────────────────────────────────────────────

    def capture_and_analyze(
        self,
        question: str,
        capture_type: str = "primary",
        bbox: Optional[Tuple[int, int, int, int]] = None,
        intent_type: str = "screen_analyze",
    ) -> Dict[str, Any]:
        """
        Legacy compatibility method — matches the old VisionManager.capture_and_analyze() signature.
        Returns the same dict format as before so ActionExecutor doesn't break.
        """
        from events.state import emit_chain_event

        if capture_type == "region" and bbox:
            scene = self.describe_region(bbox, question)
        else:
            scene = self.describe_screen(question)

        # Convert to legacy format
        legacy = {
            "application": scene.summary.split(" ")[0] if scene.summary else "unknown",
            "screen_type": "unknown",
            "visible_elements": [e.label for e in scene.elements],
            "important_text": [e.text for e in scene.elements if e.text],
            "errors": [],
            "recommended_actions": [],
        }

        # Try to extract application and screen_type from scene elements
        for e in scene.elements:
            if e.type == "application":
                legacy["application"] = e.label
            elif e.attributes.get("screen_type"):
                legacy["screen_type"] = e.attributes["screen_type"]

        emit_chain_event("VISION_ANALYSIS_COMPLETED", {"analysis": legacy})
        return legacy

    # ── Internal helpers ────────────────────────────────────────────────

    def _parse_scene_response(self, raw_text: str, capture: CaptureResult) -> VisualScene:
        """Parses the raw provider response into a structured VisualScene."""
        text = raw_text.strip()

        # Strip markdown code fences
        if text.startswith("```"):
            lines = text.splitlines()
            end_idx = len(lines) - 1
            for i in range(len(lines) - 1, 0, -1):
                if lines[i].strip() == "```":
                    end_idx = i
                    break
            text = "\n".join(lines[1:end_idx]).strip()

        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            logger.warning(f"[VisionManager] JSON parse error: {e}")
            # Return a minimal scene with the raw text as summary
            return VisualScene(
                summary=raw_text[:500],
                resolution=capture.resolution,
                timestamp=capture.timestamp,
                provider=self._active_provider_name,
            )

        # Parse elements
        elements = []
        for elem_data in data.get("visible_elements", []):
            if isinstance(elem_data, str):
                elements.append(DetectedElement(type="unknown", label=elem_data, confidence=0.5))
            elif isinstance(elem_data, dict):
                elements.append(DetectedElement.from_dict(elem_data))

        # Build summary
        summary = data.get("summary", "")
        if not summary:
            app = data.get("application", "unknown")
            screen_type = data.get("screen_type", "unknown")
            summary = f"{app} — {screen_type}"

        # Build OCR text from important_text entries
        important_text = data.get("important_text", [])
        ocr_text = data.get("ocr_text", "")
        if not ocr_text and important_text:
            ocr_text = " | ".join(str(t) for t in important_text if t)

        return VisualScene(
            elements=elements,
            summary=summary,
            ocr_text=ocr_text,
            resolution=capture.resolution,
            timestamp=capture.timestamp,
            provider=self._active_provider_name,
        )

    def _log_and_persist(self, question: str, scene: VisualScene, latency: float) -> None:
        """Logs metrics and saves to persistent DB."""
        logger.info(
            f"[VisionManager] Analysis complete — "
            f"provider={self._active_provider_name}, "
            f"elements={len(scene.elements)}, "
            f"latency={latency:.2f}s"
        )

        # Persist to DB
        try:
            from memory.memory_manager import get_memory
            db = get_memory()
            db.log_vision_analysis(
                timestamp=scene.timestamp,
                question=question,
                active_app=scene.summary[:100],
                analysis=scene.to_dict(),
                provider=self._active_provider_name,
                metrics={
                    "latency_sec": latency,
                    "element_count": len(scene.elements),
                },
            )
        except Exception as e:
            logger.warning(f"[VisionManager] Failed to persist vision analysis: {e}")


# ── Singleton ────────────────────────────────────────────────────────────────

_instance: Optional[VisionManager] = None
_instance_lock = threading.Lock()


def get_vision_manager() -> VisionManager:
    """Returns the global VisionManager singleton."""
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = VisionManager()
    return _instance
