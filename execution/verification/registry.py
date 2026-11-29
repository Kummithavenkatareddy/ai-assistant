"""
Canonical Verification Registry for Sam V2.
Created in execution/verification/registry.py during Phase E9.

Provides centralized resolution of domain-specific verifiers:
- Maps application / domain / tool name -> canonical BaseVerifier.
- Pure verification resolution and delegation.
- 0 scheduling, 0 global routing, 0 tool execution, 0 LLM calls.
"""

from __future__ import annotations

import importlib
import threading
from typing import Any, Callable, Dict, Optional

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus
from execution.verification.base import BaseVerifier

_VERIFIER_LOCK = threading.Lock()
_BUILTIN_VERIFIER_LOADER: Optional[Callable[["VerificationRegistry"], None]] = None


def register_builtin_verifier_loader(loader: Optional[Callable[["VerificationRegistry"], None]]) -> None:
    """Register canonical verifier loader (owned by bootstrap/capabilities)."""
    global _BUILTIN_VERIFIER_LOADER
    with _VERIFIER_LOCK:
        _BUILTIN_VERIFIER_LOADER = loader


class VerificationRegistry:
    """
    Central lookup registry for domain verifiers.
    """

    _instance: Optional["VerificationRegistry"] = None

    def __init__(self) -> None:
        self._verifiers: Dict[str, BaseVerifier] = {}
        self._default_verifier: Optional[BaseVerifier] = None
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
        with _VERIFIER_LOCK:
            loader = _BUILTIN_VERIFIER_LOADER
        if loader is not None:
            loader(self)
        else:
            # Late dynamic fallback for standalone tests calling VerificationRegistry() directly
            importlib.import_module("bootstrap.capabilities").register_builtin_verifiers(self)
        if self._default_verifier is None:
            self._default_verifier = self._verifiers.get("desktop")

    def register_verifier(self, key: str, verifier: BaseVerifier) -> None:
        """Register a custom or specialized verifier for an application or tool key."""
        clean_key = key.strip().lower()
        self._verifiers[clean_key] = verifier
        if clean_key == "desktop" and self._default_verifier is None:
            self._default_verifier = verifier
        logger.info(f"[VerificationRegistry] Registered verifier '{verifier.__class__.__name__}' for '{clean_key}'")

    def get_verifier(self, app_or_tool: str) -> BaseVerifier:
        """Resolves the appropriate verifier for the given app or tool identifier."""
        fallback = self._default_verifier or self._verifiers.get("desktop")
        if not app_or_tool:
            return fallback  # type: ignore[return-value]

        clean = app_or_tool.strip().lower()
        if clean in self._verifiers:
            return self._verifiers[clean]

        # Check prefix match (e.g. "browser.navigate" -> "browser")
        if "." in clean:
            prefix = clean.split(".")[0]
            if prefix in self._verifiers:
                return self._verifiers[prefix]

        return fallback  # type: ignore[return-value]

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
