"""Shared local visual perception infrastructure for SAM (Phase P0-B)."""

from perception.privacy import ObservationPrivacyPolicy, WindowSurfaceInfo
from perception.gate import ChangeGate, downscale, encode_jpeg, fit_size
from perception.ring import FrameRing
from perception.capture import CaptureBackend, MssCaptureBackend, create_capture_backend
from perception.service import PerceptionService, get_perception_service, reset_perception_service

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
]
