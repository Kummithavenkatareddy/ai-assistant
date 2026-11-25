"""
Canonical Verification Registry for Sam V2.
Created in execution/verification/registry.py during Phase E9.

Provides centralized resolution of domain-specific verifiers:
- Maps application / domain / tool name -> canonical BaseVerifier.
- Pure verification resolution and delegation.
- 0 scheduling, 0 global routing, 0 tool execution, 0 LLM calls.
"""

from __future__ import annotations

from typing import Optional, Dict, Any

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus
from execution.verification.base import BaseVerifier
from execution.verification.desktop import DesktopVerifier
from execution.verification.spotify import SpotifyVerifier
from execution.verification.whatsapp import WhatsAppVerifier
from execution.verification.browser import BrowserVerifier
from execution.verification.filesystem import FilesystemVerifier


class VerificationRegistry:
    """
    Central lookup registry for domain verifiers.
    """

    _instance: Optional["VerificationRegistry"] = None

    def __init__(self) -> None:
        self._verifiers: Dict[str, BaseVerifier] = {}
        self._default_verifier = DesktopVerifier()
        self._initialize_built_in_verifiers()

    @classmethod
    def get_instance(cls) -> "VerificationRegistry":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def _initialize_built_in_verifiers(self) -> None:
        spotify_verifier = SpotifyVerifier()
        whatsapp_verifier = WhatsAppVerifier()
        browser_verifier = BrowserVerifier()
        desktop_verifier = DesktopVerifier()
        filesystem_verifier = FilesystemVerifier()

        # Filesystem mappings
        for key in (
            "file", "filesystem", "file.create", "file.write", "file.delete", "file.move",
            "file.read", "dir", "directory", "folder", "folder.create", "dir.create"
        ):
            self._verifiers[key] = filesystem_verifier

        # Spotify mappings
        for key in ("spotify", "spotify.play", "spotify.open", "spotify.search", "spotify.pause"):
            self._verifiers[key] = spotify_verifier

        # WhatsApp mappings
        for key in ("whatsapp", "whatsapp.send_message", "whatsapp.search_contact", "whatsapp.open"):
            self._verifiers[key] = whatsapp_verifier

        # Browser / Chrome mappings
        for key in ("chrome", "browser", "browser.open", "browser.search", "google", "edge"):
            self._verifiers[key] = browser_verifier

        # Desktop / Windows app mappings
        for key in (
            "desktop", "word", "notepad", "calculator", "vscode",
            "file_explorer", "paint", "cmd", "powershell", "excel", "powerpoint"
        ):
            self._verifiers[key] = desktop_verifier

    def register_verifier(self, key: str, verifier: BaseVerifier) -> None:
        """Register a custom or specialized verifier for an application or tool key."""
        clean_key = key.strip().lower()
        self._verifiers[clean_key] = verifier
        logger.info(f"[VerificationRegistry] Registered verifier '{verifier.__class__.__name__}' for '{clean_key}'")

    def get_verifier(self, app_or_tool: str) -> BaseVerifier:
        """Resolves the appropriate verifier for the given app or tool identifier."""
        if not app_or_tool:
            return self._default_verifier

        clean = app_or_tool.strip().lower()
        if clean in self._verifiers:
            return self._verifiers[clean]

        # Check prefix match (e.g. "browser.navigate" -> "browser")
        if "." in clean:
            prefix = clean.split(".")[0]
            if prefix in self._verifiers:
                return self._verifiers[prefix]

        return self._default_verifier

    def verify_action(
        self,
        action_result: ActionResult,
        app_or_tool: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        """
        Resolves the appropriate verifier and performs state verification.
        """
        verifier = self.get_verifier(app_or_tool)
        return verifier.verify(action_result, context=context)


def get_verification_registry() -> VerificationRegistry:
    """Singleton accessor for VerificationRegistry."""
    return VerificationRegistry.get_instance()


__all__ = [
    "VerificationRegistry",
    "get_verification_registry",
]
