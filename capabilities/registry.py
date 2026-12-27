"""Canonical CapabilityRegistry — Application capability discovery and contract registry.

Migrated from core/capability_registry.py during Phase 9R-C8.
Breaks circular imports by depending downward on contracts/capability.py while
allowing domain capabilities and bootstrap/ to register capability specs cleanly.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)
from core.app_resolver import ALIASES, UWP_PROTOCOLS, AppResolver
from logs.logger import logger

_PROVIDER_LOCK = threading.Lock()
_CAPABILITY_PROVIDERS: List[Callable[[], ApplicationCapability]] = []


def register_capability_provider(provider: Callable[[], ApplicationCapability]) -> None:
    """Register a callable yielding an ApplicationCapability for built-in registry init."""
    with _PROVIDER_LOCK:
        if provider not in _CAPABILITY_PROVIDERS:
            _CAPABILITY_PROVIDERS.append(provider)


class CapabilityRegistry:
    """Central registry for application capability contracts."""

    _instance: Optional[CapabilityRegistry] = None

    def __init__(self, app_resolver: Optional[AppResolver] = None) -> None:
        self.app_resolver = app_resolver or AppResolver()
        self._capabilities: Dict[str, ApplicationCapability] = {}
        self._alias_map: Dict[str, str] = {}
        self._initialize_built_in_capabilities()

    @classmethod
    def get_instance(cls) -> CapabilityRegistry:
        """Singleton accessor."""
        if cls._instance is None:
            cls._instance = CapabilityRegistry()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset singleton for clean testing."""
        cls._instance = None

    def _initialize_built_in_capabilities(self) -> None:
        """Register verified capabilities for known applications without cyclic imports."""
        with _PROVIDER_LOCK:
            providers = list(_CAPABILITY_PROVIDERS)

        if not providers:
            # Default built-in specs from pure leaf capability modules (none import capabilities.registry)
            from capabilities.spotify.capability import get_spotify_capability
            from capabilities.whatsapp.capability import get_whatsapp_capability
            from capabilities.browser.capability import get_browser_capability

            providers = [get_spotify_capability, get_whatsapp_capability, get_browser_capability]

        for prov in providers:
            try:
                self.register_application(prov())
            except Exception as exc:
                logger.warning(f"[CapabilityRegistry] Failed loading capability provider {prov}: {exc}")

        word = ApplicationCapability(
            app_name="word",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Microsoft Word",
            aliases=["word", "winword", "ms word", "microsoft word"],
        )
        word.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch Microsoft Word",
            executor_delegate="DeterministicScheduler",
            verification_strategy="process_window_check",
            tool_name="desktop.open_app",
        ))
        word.register_action(CapabilityActionSpec(
            action_name="close",
            description="Close Microsoft Word",
            executor_delegate="DeterministicScheduler",
            verification_strategy="process_closed_check",
            tool_name="desktop.window_control",
        ))
        word.register_action(CapabilityActionSpec(
            action_name="type_text",
            description="Type text into active Word document",
            required_inputs=["text"],
            executor_delegate="DeterministicScheduler",
            verification_strategy="ui_text_check",
            tool_name=None,
        ))
        self.register_application(word)

        notepad = ApplicationCapability(
            app_name="notepad",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Notepad",
            aliases=["notepad", "text editor"],
        )
        notepad.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch Notepad",
            executor_delegate="DeterministicScheduler",
            verification_strategy="process_window_check",
            tool_name="desktop.open_app",
        ))
        notepad.register_action(CapabilityActionSpec(
            action_name="close",
            description="Close Notepad",
            executor_delegate="DeterministicScheduler",
            verification_strategy="process_closed_check",
            tool_name="desktop.window_control",
        ))
        notepad.register_action(CapabilityActionSpec(
            action_name="type_text",
            description="Type text into active Notepad document",
            required_inputs=["text"],
            executor_delegate="DeterministicScheduler",
            verification_strategy="ui_text_check",
            tool_name=None,
        ))
        self.register_application(notepad)

        calc = ApplicationCapability(
            app_name="calculator",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Windows Calculator",
            aliases=["calculator", "calc"],
        )
        calc.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch Calculator",
            executor_delegate="DeterministicScheduler",
            verification_strategy="process_window_check",
            tool_name="desktop.open_app",
        ))
        calc.register_action(CapabilityActionSpec(
            action_name="close",
            description="Close Calculator",
            executor_delegate="DeterministicScheduler",
            verification_strategy="process_closed_check",
            tool_name="desktop.window_control",
        ))
        self.register_application(calc)

        generic_registered = ["vscode", "cmd", "powershell", "file_explorer", "paint", "excel", "powerpoint"]
        for g_app in generic_registered:
            cap = ApplicationCapability(
                app_name=g_app,
                registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
                display_name=g_app.capitalize(),
                aliases=[g_app],
            )
            cap.register_action(CapabilityActionSpec(
                action_name="open",
                description=f"Launch {g_app}",
                executor_delegate="DeterministicScheduler",
                verification_strategy="process_window_check",
                tool_name="desktop.open_app",
            ))
            cap.register_action(CapabilityActionSpec(
                action_name="close",
                description=f"Close {g_app}",
                executor_delegate="DeterministicScheduler",
                verification_strategy="process_closed_check",
                tool_name="desktop.window_control",
            ))
            self.register_application(cap)

    def register_application(self, capability: ApplicationCapability) -> None:
        """Register an application capability contract."""
        canonical = capability.app_name.strip().lower()
        self._capabilities[canonical] = capability
        for alias in capability.aliases:
            self._alias_map[alias.strip().lower()] = canonical
        logger.info(
            f"[CapabilityRegistry] Registered capability for: {canonical} "
            f"(actions={list(capability.actions.keys())})"
        )

    def resolve_application(
        self, app_identifier: str
    ) -> Tuple[ApplicationRegistrationType, Optional[ApplicationCapability], str]:
        """Resolve an application identifier to its registered capability contract."""
        if not app_identifier:
            return (ApplicationRegistrationType.UNREGISTERED_APPLICATION, None, "")

        raw = app_identifier.strip().lower()

        if raw in self._capabilities:
            return (ApplicationRegistrationType.REGISTERED_APPLICATION, self._capabilities[raw], raw)

        if raw in self._alias_map:
            canonical = self._alias_map[raw]
            return (ApplicationRegistrationType.REGISTERED_APPLICATION, self._capabilities[canonical], canonical)

        if raw in ALIASES:
            canonical = ALIASES[raw]
            if canonical in self._capabilities:
                return (ApplicationRegistrationType.REGISTERED_APPLICATION, self._capabilities[canonical], canonical)

        try:
            resolved_target, confidence, method = self.app_resolver.resolve(raw)
            if resolved_target and confidence >= 0.5:
                logger.warning(
                    f"[CapabilityRegistry] '{app_identifier}' resolved to target '{resolved_target}' "
                    f"(confidence={confidence}, method={method}) via AppResolver, "
                    "but is NOT a verified registered capability (UNREGISTERED_APPLICATION)."
                )
                unregistered_cap = ApplicationCapability(
                    app_name=raw,
                    registration_type=ApplicationRegistrationType.UNREGISTERED_APPLICATION,
                    display_name=app_identifier,
                    aliases=[raw],
                    metadata={
                        "target": resolved_target,
                        "confidence": confidence,
                        "method": method,
                        "fuzzy_discovered": True,
                    },
                )
                unregistered_cap.register_action(CapabilityActionSpec(
                    action_name="open",
                    description=f"Generic launch of unregistered application {raw}",
                    executor_delegate="TaskScheduler",
                    verification_strategy="process_window_check",
                    is_critical=False,
                ))
                return (ApplicationRegistrationType.UNREGISTERED_APPLICATION, unregistered_cap, raw)
        except Exception as exc:
            logger.debug(f"[CapabilityRegistry] AppResolver resolution exception for '{raw}': {exc}")

        logger.warning(f"[CapabilityRegistry] Application '{app_identifier}' is completely UNREGISTERED and unknown.")
        return (ApplicationRegistrationType.UNREGISTERED_APPLICATION, None, raw)

    def list_capabilities(self) -> List[ApplicationCapability]:
        """Returns unique registered ApplicationCapability records read-only."""
        seen: set = set()
        out: List[ApplicationCapability] = []
        for cap in getattr(self, "_capabilities", {}).values():
            key = getattr(cap, "app_name", None) or getattr(cap, "app_id", None) or id(cap)
            if key not in seen:
                seen.add(key)
                out.append(cap)
        return out

    def is_registered_app(self, app_identifier: str) -> bool:
        reg_type, cap, _ = self.resolve_application(app_identifier)
        return reg_type == ApplicationRegistrationType.REGISTERED_APPLICATION and cap is not None

    def supports_action(self, app_identifier: str, action_name: str) -> bool:
        _, cap, _ = self.resolve_application(app_identifier)
        if not cap:
            return False
        return cap.supports_action(action_name)

    def validate_action(
        self,
        app_identifier: str,
        action_name: str,
        provided_inputs: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, Optional[str], Optional[CapabilityActionSpec]]:
        reg_type, cap, canonical = self.resolve_application(app_identifier)
        provided_inputs = provided_inputs or {}

        if not cap:
            return (False, f"Application '{app_identifier}' is not registered or discovered.", None)

        if not cap.supports_action(action_name):
            if reg_type == ApplicationRegistrationType.UNREGISTERED_APPLICATION:
                return (
                    False,
                    f"Application '{app_identifier}' is UNREGISTERED. Deep action '{action_name}' is not supported.",
                    None,
                )
            return (
                False,
                f"Action '{action_name}' is not supported on registered application '{canonical}'. "
                f"Supported: {list(cap.actions.keys())}",
                None,
            )

        spec = cap.get_action(action_name)
        if spec is None:
            return (False, f"Action specification for '{action_name}' on '{canonical}' not found.", None)

        valid_inputs, missing = spec.validate_inputs(provided_inputs)
        if not valid_inputs:
            return (False, f"Missing required input(s) for '{canonical}.{action_name}': {missing}", spec)

        return (True, None, spec)


def get_capability_registry() -> CapabilityRegistry:
    return CapabilityRegistry.get_instance()


__all__ = [
    "ApplicationRegistrationType",
    "CapabilityActionSpec",
    "ApplicationCapability",
    "CapabilityRegistry",
    "get_capability_registry",
    "register_capability_provider",
]
