"""
Canonical Verification Subsystem for Sam V2.
Consolidated during Phase E9 into execution/verification/.

Exports:
- BaseVerifier, wait_until (Base contract)
- DesktopVerifier, verify_active_app, verify_app_launched, verify_process_closed (Desktop domain)
- SpotifyVerifier, get_spotify_song, verify_spotify_readiness, verify_spotify_playback (Spotify domain)
- WhatsAppVerifier, verify_whatsapp_readiness, verify_active_chat, verify_whatsapp_delivery (WhatsApp domain)
- BrowserVerifier, BrowserVerificationManager (Browser domain)
- VerificationRegistry, get_verification_registry (Registry)
"""

from __future__ import annotations

from execution.verification.base import BaseVerifier, wait_until
from execution.verification.desktop import (
    DesktopVerifier,
    verify_active_app,
    verify_app_launched,
    verify_process_closed,
    is_window_responsive,
)
from execution.verification.spotify import (
    SpotifyVerifier,
    get_spotify_song,
    verify_spotify_readiness,
    verify_spotify_playback,
)
from execution.verification.whatsapp import (
    WhatsAppVerifier,
    verify_whatsapp_readiness,
    verify_active_chat,
    verify_whatsapp_delivery,
)
from execution.verification.browser import (
    BrowserVerifier,
    urllib_clean,
)
from execution.verification.browser_manager import BrowserVerificationManager
from execution.verification.filesystem import FilesystemVerifier
from execution.verification.registry import (
    VerificationRegistry,
    get_verification_registry,
)

__all__ = [
    # Base
    "BaseVerifier",
    "wait_until",
    # Desktop
    "DesktopVerifier",
    "verify_active_app",
    "verify_app_launched",
    "verify_process_closed",
    "is_window_responsive",
    # Spotify
    "SpotifyVerifier",
    "get_spotify_song",
    "verify_spotify_readiness",
    "verify_spotify_playback",
    # WhatsApp
    "WhatsAppVerifier",
    "verify_whatsapp_readiness",
    "verify_active_chat",
    "verify_whatsapp_delivery",
    # Browser
    "BrowserVerifier",
    "BrowserVerificationManager",
    "urllib_clean",
    # Filesystem
    "FilesystemVerifier",
    # Registry
    "VerificationRegistry",
    "get_verification_registry",
]
