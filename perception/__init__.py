"""Shared local visual perception infrastructure for SAM (Phase P0-B)."""

from perception.privacy import ObservationPrivacyPolicy, WindowSurfaceInfo
from perception.gate import ChangeGate, downscale, encode_jpeg, fit_size
from perception.ring import FrameRing
from perception.capture import CaptureBackend, MssCaptureBackend, create_capture_backend
from perception.service import PerceptionService, get_perception_service, reset_perception_service
from perception.scene_observer import (
    COMPACT_TRIAGE_JSON_SCHEMA,
    VisualSceneObserver,
    build_compact_triage_prompt,
    build_scene_prompt,
    corroborate_visual_challenge,
    is_contradictory_triage,
    parse_compact_triage,
    prepare_scene_image,
    reconcile_scene_with_dom,
    should_escalate_resolution,
    should_trigger_adaptive_triage,
)

__all__ = [
    "ObservationPrivacyPolicy",
    "WindowSurfaceInfo",
    "ChangeGate",
    "downscale",
    "encode_jpeg",
    "fit_size",
    "FrameRing",
    "CaptureBackend",
    "MssCaptureBackend",
    "create_capture_backend",
    "PerceptionService",
    "get_perception_service",
    "reset_perception_service",
    "COMPACT_TRIAGE_JSON_SCHEMA",
    "VisualSceneObserver",
    "build_compact_triage_prompt",
    "build_scene_prompt",
    "corroborate_visual_challenge",
    "is_contradictory_triage",
    "parse_compact_triage",
    "prepare_scene_image",
    "reconcile_scene_with_dom",
    "should_escalate_resolution",
    "should_trigger_adaptive_triage",
]
