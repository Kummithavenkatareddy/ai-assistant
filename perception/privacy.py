"""Layered observation privacy policy for SAM Phase P0-B local visual perception.

Enforces 7 layered gates (before acquisition -> scope check -> surface grab ->
post-acquisition revalidation -> retention -> retrieval -> model egress) and
fails closed on any unknown, ambiguous, minimized, locked, or sensitive state.
"""

from __future__ import annotations

import re
import sys
import threading
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple

from contracts.perception import (
    CaptureFailureReason,
    CaptureScope,
    CaptureScopeKind,
    ObservationConsent,
    PrivacyClassification,
)


_SENSITIVE_APP_NAMES = frozenset({
    "1password.exe",
    "bitwarden.exe",
    "keepass.exe",
    "keepassxc.exe",
    "lastpass.exe",
    "dashlane.exe",
    "enpass.exe",
    "nordpass.exe",
    "roboform.exe",
    "protonpass.exe",
    "credentialuibroker.exe",
    "consent.exe",
    "lockapp.exe",
    "logonui.exe",
    "tor.exe",
})

_PRIVATE_BROWSING_MARKERS = (
    "inprivate",
    "incognito",
    "private browsing",
    "[private]",
    "tor browser",
)

_AUTH_OR_CREDENTIAL_RE = re.compile(
    r"(?i)\b(?:password|passcode|passkey|credential|windows security|"
    r"two-factor|2fa|one[- ]time password|otp|authenticator|sign[- ]?in|log[- ]?in|"
    r"uac|user account control|unlock vault|secret key|private key|api[_ ]?key)\b"
)

_BANKING_OR_PAYMENT_RE = re.compile(
    r"(?i)\b(?:online banking|netbanking|internet banking|bank account|"
    r"credit card|debit card|cvv|cvc|checkout|pay now|paypal|stripe|razorpay|"
    r"upi pin|brokerage|schwab|fidelity|vanguard|chase|wells fargo|hdfc|icici|sbi)\b"
)

_SCREEN_LOCK_APPS = frozenset({"lockapp.exe", "logonui.exe"})


@dataclass(frozen=True)
class WindowSurfaceInfo:
    """Lightweight inspected metadata for a candidate window or overlapping surface."""

    hwnd: int
    pid: int
    app_name: str
    window_title: str = ""
    browser_url: str = ""
    rect: Optional[Tuple[int, int, int, int]] = None  # (left, top, right, bottom)
    is_visible: bool = True
    is_minimized: bool = False
    is_screen_locked: bool = False


def _rects_intersect(a: Optional[Tuple[int, int, int, int]], b: Optional[Tuple[int, int, int, int]]) -> bool:
    if a is None or b is None:
        return False
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0


def is_win32_screen_locked_or_secure_desktop() -> bool:
    """Best-effort Win32 check whether workstation is locked or showing secure desktop."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        u32 = ctypes.windll.user32
        # When locked or on Winlogon UAC secure desktop, OpenInputDesktop fails or GetForegroundWindow == 0
        hdesk = u32.OpenInputDesktop(0, False, 0x0001)
        if not hdesk:
            return True
        u32.CloseDesktop(hdesk)
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return True
    except Exception:
        return True  # Fail closed if desktop state cannot be queried safely
    return False


class ObservationPrivacyPolicy:
    """Thread-safe, fail-closed layered privacy policy for local visual perception."""

    def __init__(self, excluded_apps: Optional[Iterable[str]] = None) -> None:
        self._lock = threading.RLock()
        self._generation: int = 1
        self._excluded_apps: set[str] = {str(a).strip().lower() for a in (excluded_apps or ()) if str(a).strip()}

    @property
    def policy_generation(self) -> int:
        with self._lock:
            return self._generation

    def update_excluded_apps(self, excluded_apps: Iterable[str]) -> int:
        with self._lock:
            self._excluded_apps = {str(a).strip().lower() for a in excluded_apps if str(a).strip()}
            self._generation += 1
            return self._generation

    def bump_generation(self) -> int:
        with self._lock:
            self._generation += 1
            return self._generation

    def classify_surface(self, surface: Optional[WindowSurfaceInfo]) -> Tuple[PrivacyClassification, str]:
        """Classify a single surface/window strictly; unknown/ambiguous fails closed."""
        if surface is None:
            return PrivacyClassification.UNKNOWN_FAIL_CLOSED, "missing_surface_metadata"
        if surface.is_screen_locked:
            return PrivacyClassification.SCREEN_LOCKED, "workstation_locked_or_secure_desktop"

        app_low = (surface.app_name or "").strip().lower()
        title_low = (surface.window_title or "").strip().lower()
        url_low = (surface.browser_url or "").strip().lower()

        if not app_low and not title_low:
            return PrivacyClassification.UNKNOWN_FAIL_CLOSED, "empty_window_identity"
        if app_low in ("unknown", "unknown.exe", "unknown application"):
            return PrivacyClassification.UNKNOWN_FAIL_CLOSED, "unknown_application_identity"

        with self._lock:
            user_excluded = set(self._excluded_apps)

        if app_low in _SCREEN_LOCK_APPS:
            return PrivacyClassification.SCREEN_LOCKED, f"lock_process:{app_low}"

        if app_low in _SENSITIVE_APP_NAMES or (app_low and app_low in user_excluded):
            return PrivacyClassification.SENSITIVE_APP, f"excluded_app:{app_low}"

        combined = f"{app_low} {title_low} {url_low}".strip()
        for exc in user_excluded:
            if exc and exc in combined:
                return PrivacyClassification.EXCLUDED, f"excluded_keyword:{exc}"

        for marker in _PRIVATE_BROWSING_MARKERS:
            if marker in title_low or marker in app_low:
                return PrivacyClassification.PRIVATE_BROWSING, f"private_browser:{marker}"

        if _AUTH_OR_CREDENTIAL_RE.search(combined):
            if any(tok in combined for tok in ("uac", "credential", "sign in", "signin", "log in", "login", "two-factor", "2fa")):
                return PrivacyClassification.AUTH_DIALOG, "auth_or_credential_dialog"
            return PrivacyClassification.CREDENTIAL_FIELD, "credential_indicator"

        if _BANKING_OR_PAYMENT_RE.search(combined):
            return PrivacyClassification.SENSITIVE_APP, "banking_or_payment_context"

        return PrivacyClassification.PUBLIC, "public_permitted"

    def validate_before_acquisition(
        self,
        *,
        enabled: bool,
        consent: Optional[ObservationConsent],
        now_monotonic: float,
        target_surface: Optional[WindowSurfaceInfo],
        overlapping_surfaces: Sequence[WindowSurfaceInfo] = (),
    ) -> Tuple[bool, PrivacyClassification, CaptureFailureReason, str]:
        """Layers 1 & 2: consent, scope, active app, and overlapping windows before grabbing pixels."""
        if not enabled:
            return False, PrivacyClassification.EXCLUDED, CaptureFailureReason.DISABLED, "perception_feature_disabled"
        if consent is None:
            return False, PrivacyClassification.EXCLUDED, CaptureFailureReason.CONSENT_MISSING_OR_REVOKED, "no_consent"
        valid_c, c_reason = consent.is_valid(now_monotonic)
        if not valid_c:
            return False, PrivacyClassification.EXCLUDED, c_reason, f"consent_invalid:{c_reason.value}"

        pclass, preason = self.classify_surface(target_surface)
        if pclass != PrivacyClassification.PUBLIC:
            fail_reason = (
                CaptureFailureReason.SECURE_DESKTOP
                if pclass == PrivacyClassification.SCREEN_LOCKED
                else CaptureFailureReason.PRIVACY_BLOCKED
            )
            return False, pclass, fail_reason, preason

        scope = consent.allowed_scope
        if scope.kind == CaptureScopeKind.WINDOW:
            if target_surface is None:
                return False, PrivacyClassification.UNKNOWN_FAIL_CLOSED, CaptureFailureReason.SCOPE_UNAVAILABLE, "window_missing"
            if target_surface.is_minimized:
                return False, PrivacyClassification.PUBLIC, CaptureFailureReason.MINIMIZED_WINDOW, "window_minimized"
            cand_scope = CaptureScope(
                kind=CaptureScopeKind.WINDOW,
                target_hwnd=target_surface.hwnd,
                target_pid=target_surface.pid,
                target_app_name=target_surface.app_name,
            )
            if not scope.matches_scope(cand_scope):
                return False, PrivacyClassification.UNKNOWN_FAIL_CLOSED, CaptureFailureReason.SCOPE_MISMATCH, "foreground_scope_mismatch"

        # Check overlapping visible sensitive windows over target capture rect
        target_rect = target_surface.rect if target_surface else scope.region_bounds
        for peer in overlapping_surfaces:
            if not peer.is_visible or peer.is_minimized:
                continue
            if target_surface and peer.hwnd and peer.hwnd == target_surface.hwnd:
                continue
            peer_class, peer_reason = self.classify_surface(peer)
            if peer_class != PrivacyClassification.PUBLIC:
                if target_rect is None or peer.rect is None or _rects_intersect(target_rect, peer.rect):
                    return False, peer_class, CaptureFailureReason.PRIVACY_BLOCKED, f"overlapping_{peer_reason}"

        return True, PrivacyClassification.PUBLIC, CaptureFailureReason.NONE, "ok"

    def validate_after_acquisition(
        self,
        *,
        consent: Optional[ObservationConsent],
        expected_consent_generation: int,
        expected_policy_generation: int,
        now_monotonic: float,
        post_surface: Optional[WindowSurfaceInfo],
        overlapping_surfaces: Sequence[WindowSurfaceInfo] = (),
    ) -> Tuple[bool, PrivacyClassification, CaptureFailureReason, str]:
        """Layer 4: post-capture revalidation closing TOCTOU window switches during grab."""
        if consent is None or consent.revoked or consent.consent_generation != expected_consent_generation:
            return False, PrivacyClassification.EXCLUDED, CaptureFailureReason.CONSENT_MISSING_OR_REVOKED, "consent_changed_during_capture"
        if self.policy_generation != expected_policy_generation:
            return False, PrivacyClassification.EXCLUDED, CaptureFailureReason.PRIVACY_BLOCKED, "policy_changed_during_capture"
        valid_c, c_reason = consent.is_valid(now_monotonic)
        if not valid_c:
            return False, PrivacyClassification.EXCLUDED, c_reason, "consent_expired_during_capture"

        pclass, preason = self.classify_surface(post_surface)
        if pclass != PrivacyClassification.PUBLIC:
            return False, pclass, CaptureFailureReason.PRIVACY_BLOCKED, f"post_grab_{preason}"
        if post_surface is not None and post_surface.is_minimized:
            return False, PrivacyClassification.PUBLIC, CaptureFailureReason.MINIMIZED_WINDOW, "window_minimized_during_capture"

        scope = consent.allowed_scope
        if scope.kind == CaptureScopeKind.WINDOW and post_surface is not None:
            cand_scope = CaptureScope(
                kind=CaptureScopeKind.WINDOW,
                target_hwnd=post_surface.hwnd,
                target_pid=post_surface.pid,
                target_app_name=post_surface.app_name,
            )
            if not scope.matches_scope(cand_scope):
                return False, PrivacyClassification.UNKNOWN_FAIL_CLOSED, CaptureFailureReason.SCOPE_MISMATCH, "window_switched_during_capture"

        target_rect = post_surface.rect if post_surface else scope.region_bounds
        for peer in overlapping_surfaces:
            if not peer.is_visible or peer.is_minimized:
                continue
            if post_surface and peer.hwnd and peer.hwnd == post_surface.hwnd:
                continue
            peer_class, peer_reason = self.classify_surface(peer)
            if peer_class != PrivacyClassification.PUBLIC:
                if target_rect is None or peer.rect is None or _rects_intersect(target_rect, peer.rect):
                    return False, peer_class, CaptureFailureReason.PRIVACY_BLOCKED, f"post_overlapping_{peer_reason}"

        return True, PrivacyClassification.PUBLIC, CaptureFailureReason.NONE, "ok"

    def authorize_model_egress(
        self,
        *,
        privacy_class: PrivacyClassification,
        allow_cloud_egress: bool,
        perception_cloud_allowed: bool,
        consent: Optional[ObservationConsent],
    ) -> Tuple[bool, str]:
        """Layer 7: explicit model disclosure boundary; unknown/non-public NEVER leaves local machine."""
        if privacy_class != PrivacyClassification.PUBLIC:
            return False, f"blocked_non_public:{privacy_class.value}"
        if allow_cloud_egress:
            if not perception_cloud_allowed:
                return False, "cloud_vision_disabled_by_config"
            if consent is None or not consent.cloud_vision_allowed:
                return False, "cloud_vision_not_consented"
        return True, "local_permitted"
