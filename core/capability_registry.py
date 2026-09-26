"""
CapabilityRegistry — Authoritative capability discovery and application contract registry.

Phase 13: Multi-App Workflow Compilation & Capability Resolution.
Establishes clear contracts for registered applications vs unregistered applications.

Key Invariants:
1. REGISTERED_APPLICATION vs UNREGISTERED_APPLICATION distinction.
2. FUZZY DISCOVERY != VERIFIED CAPABILITY.
   A process or shortcut discovered via AppResolver fuzzy matching does NOT grant
   unverified automation capabilities (e.g., messaging, media playback).
3. Capability specs define: Application -> Capabilities -> Action -> Required Inputs -> Executor -> Verification -> Failure/Retry Policy -> Confirmation.
"""

from __future__ import annotations

import os
from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Tuple, Set

from logs.logger import logger
from core.app_resolver import ALIASES, UWP_PROTOCOLS, AppResolver


class ApplicationRegistrationType(str, Enum):
    """Classification of an application within the capability system."""
    REGISTERED_APPLICATION = "REGISTERED_APPLICATION"
    UNREGISTERED_APPLICATION = "UNREGISTERED_APPLICATION"


@dataclass
class CapabilityActionSpec:
    """Specification of an actionable capability on an application."""
    action_name: str
    description: str = ""
    required_inputs: List[str] = field(default_factory=list)
    optional_inputs: List[str] = field(default_factory=list)
    output_fields: List[str] = field(default_factory=list)
    executor_delegate: str = "SamHarness"  # e.g., ActionExecutor, DesktopAutomationRouter, SamHarness
    verification_strategy: str = "process_window_check"
    requires_confirmation: bool = False
    is_critical: bool = True
    retry_policy: Dict[str, Any] = field(default_factory=lambda: {"max_retries": 1, "retry_delay": 1.0})

    def validate_inputs(self, provided_inputs: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate whether all required inputs are present."""
        missing = [inp for inp in self.required_inputs if inp not in provided_inputs or provided_inputs[inp] in (None, "")]
        return (len(missing) == 0, missing)


@dataclass
class ApplicationCapability:
    """Registered application capability contract."""
    app_name: str
    registration_type: ApplicationRegistrationType = ApplicationRegistrationType.REGISTERED_APPLICATION
    display_name: str = ""
    aliases: List[str] = field(default_factory=list)
    actions: Dict[str, CapabilityActionSpec] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def supports_action(self, action_name: str) -> bool:
        """Check if this application supports the specified action."""
        normalized = action_name.strip().lower()
        return normalized in self.actions

    def get_action(self, action_name: str) -> Optional[CapabilityActionSpec]:
        """Retrieve the action specification if supported."""
        normalized = action_name.strip().lower()
        return self.actions.get(normalized)

    def register_action(self, spec: CapabilityActionSpec) -> None:
        """Register a new action specification."""
        self.actions[spec.action_name.strip().lower()] = spec


class CapabilityRegistry:
    """
    Central registry for application capability contracts.
    
    Provides deterministic validation of supported actions, required slots,
    executor delegation, and verification requirements.
    """
    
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
        """Register verified capabilities for known applications."""
        
        # -------------------------------------------------------------
        # 1. SPOTIFY
        # -------------------------------------------------------------
        spotify = ApplicationCapability(
            app_name="spotify",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Spotify",
            aliases=["spotify", "music", "spotify music"],
        )
        spotify.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch or focus Spotify application",
            executor_delegate="SamHarness",
            verification_strategy="process_window_check",
        ))
        spotify.register_action(CapabilityActionSpec(
            action_name="verify_ready",
            description="Verify Spotify UI is loaded and responsive",
            executor_delegate="ActionExecutor",
            verification_strategy="ui_ready_check",
        ))
        spotify.register_action(CapabilityActionSpec(
            action_name="search",
            description="Search for a track, album, or artist on Spotify",
            required_inputs=["query"],
            executor_delegate="ActionExecutor",
            verification_strategy="ui_focus_check",
        ))
        spotify.register_action(CapabilityActionSpec(
            action_name="play",
            description="Play music or resume playback",
            optional_inputs=["track", "query"],
            executor_delegate="ActionExecutor",
            verification_strategy="playback_state_check",
        ))
        spotify.register_action(CapabilityActionSpec(
            action_name="pause",
            description="Pause Spotify playback",
            executor_delegate="ActionExecutor",
            verification_strategy="playback_state_check",
        ))
        spotify.register_action(CapabilityActionSpec(
            action_name="resume",
            description="Resume Spotify playback",
            executor_delegate="ActionExecutor",
            verification_strategy="playback_state_check",
        ))
        spotify.register_action(CapabilityActionSpec(
            action_name="verify_playback",
            description="Verify Spotify is currently playing audio",
            executor_delegate="ActionExecutor",
            verification_strategy="playback_state_check",
        ))
        self.register_application(spotify)

        # -------------------------------------------------------------
        # 2. WHATSAPP
        # -------------------------------------------------------------
        whatsapp = ApplicationCapability(
            app_name="whatsapp",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="WhatsApp Desktop",
            aliases=["whatsapp", "whats app", "wa"],
        )
        whatsapp.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch or focus WhatsApp",
            executor_delegate="SamHarness",
            verification_strategy="process_window_check",
        ))
        whatsapp.register_action(CapabilityActionSpec(
            action_name="resolve_contact",
            description="Resolve recipient contact in WhatsApp",
            required_inputs=["recipient"],
            output_fields=["contact_resolved", "phone_or_jid"],
            executor_delegate="ActionExecutor",
            verification_strategy="contact_resolution_check",
        ))
        whatsapp.register_action(CapabilityActionSpec(
            action_name="compose_message",
            description="Compose text message in WhatsApp chat",
            required_inputs=["message"],
            optional_inputs=["recipient"],
            output_fields=["draft_ready"],
            executor_delegate="ActionExecutor",
            verification_strategy="chat_input_focused_check",
        ))
        whatsapp.register_action(CapabilityActionSpec(
            action_name="request_confirmation",
            description="Request explicit user confirmation before sending",
            required_inputs=["recipient", "message"],
            executor_delegate="ConfirmationManager",
            verification_strategy="user_confirmation_check",
            requires_confirmation=True,
        ))
        whatsapp.register_action(CapabilityActionSpec(
            action_name="send_message",
            description="Send composed message to WhatsApp recipient",
            required_inputs=["recipient", "message"],
            output_fields=["delivery_status"],
            executor_delegate="ActionExecutor",
            verification_strategy="delivery_status_check",
            requires_confirmation=True,  # Safety Invariant: confirmation required
        ))
        whatsapp.register_action(CapabilityActionSpec(
            action_name="verify_delivery",
            description="Verify message sent and delivered in chat window",
            required_inputs=["recipient"],
            executor_delegate="ActionExecutor",
            verification_strategy="delivery_status_check",
        ))
        self.register_application(whatsapp)

        # -------------------------------------------------------------
        # 3. GOOGLE CHROME / BROWSER
        # -------------------------------------------------------------
        chrome = ApplicationCapability(
            app_name="chrome",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Google Chrome / Browser",
            aliases=["chrome", "google chrome", "browser", "web browser", "edge", "msedge"],
        )
        chrome.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch or focus Google Chrome browser",
            executor_delegate="SamHarness",
            verification_strategy="process_window_check",
        ))
        chrome.register_action(CapabilityActionSpec(
            action_name="search",
            description="Search the web via browser engine",
            required_inputs=["query"],
            output_fields=["search_result", "search_url"],
            executor_delegate="ActionExecutor",
            verification_strategy="dom_result_check",
        ))
        chrome.register_action(CapabilityActionSpec(
            action_name="navigate",
            description="Navigate to a specific URL",
            required_inputs=["url"],
            executor_delegate="ActionExecutor",
            verification_strategy="dom_result_check",
        ))
        chrome.register_action(CapabilityActionSpec(
            action_name="extract_result",
            description="Extract text/content from search results or page",
            required_inputs=["query"],
            output_fields=["extracted_text", "summary"],
            executor_delegate="ActionExecutor",
            verification_strategy="dom_result_check",
        ))
        chrome.register_action(CapabilityActionSpec(
            action_name="close",
            description="Close the browser window",
            executor_delegate="SamHarness",
            verification_strategy="process_closed_check",
        ))
        self.register_application(chrome)

        # -------------------------------------------------------------
        # 4. MICROSOFT WORD
        # -------------------------------------------------------------
        word = ApplicationCapability(
            app_name="word",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Microsoft Word",
            aliases=["word", "winword", "ms word", "microsoft word"],
        )
        word.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch Microsoft Word",
            executor_delegate="SamHarness",
            verification_strategy="process_window_check",
        ))
        word.register_action(CapabilityActionSpec(
            action_name="close",
            description="Close Microsoft Word",
            executor_delegate="SamHarness",
            verification_strategy="process_closed_check",
        ))
        word.register_action(CapabilityActionSpec(
            action_name="type_text",
            description="Type text into active Word document",
            required_inputs=["text"],
            executor_delegate="ActionExecutor",
            verification_strategy="ui_text_check",
        ))
        self.register_application(word)

        # -------------------------------------------------------------
        # 5. NOTEPAD
        # -------------------------------------------------------------
        notepad = ApplicationCapability(
            app_name="notepad",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Notepad",
            aliases=["notepad", "text editor"],
        )
        notepad.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch Notepad",
            executor_delegate="SamHarness",
            verification_strategy="process_window_check",
        ))
        notepad.register_action(CapabilityActionSpec(
            action_name="close",
            description="Close Notepad",
            executor_delegate="SamHarness",
            verification_strategy="process_closed_check",
        ))
        notepad.register_action(CapabilityActionSpec(
            action_name="type_text",
            description="Type text into active Notepad document",
            required_inputs=["text"],
            executor_delegate="ActionExecutor",
            verification_strategy="ui_text_check",
        ))
        self.register_application(notepad)

        # -------------------------------------------------------------
        # 6. CALCULATOR
        # -------------------------------------------------------------
        calc = ApplicationCapability(
            app_name="calculator",
            registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
            display_name="Windows Calculator",
            aliases=["calculator", "calc"],
        )
        calc.register_action(CapabilityActionSpec(
            action_name="open",
            description="Launch Calculator",
            executor_delegate="SamHarness",
            verification_strategy="process_window_check",
        ))
        calc.register_action(CapabilityActionSpec(
            action_name="close",
            description="Close Calculator",
            executor_delegate="SamHarness",
            verification_strategy="process_closed_check",
        ))
        self.register_application(calc)

        # -------------------------------------------------------------
        # 7. Generic Standard Registered Apps (from ALIASES)
        # -------------------------------------------------------------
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
                executor_delegate="SamHarness",
                verification_strategy="process_window_check",
            ))
            cap.register_action(CapabilityActionSpec(
                action_name="close",
                description=f"Close {g_app}",
                executor_delegate="SamHarness",
                verification_strategy="process_closed_check",
            ))
            self.register_application(cap)

    def register_application(self, capability: ApplicationCapability) -> None:
        """Register an application capability contract."""
        canonical = capability.app_name.strip().lower()
        self._capabilities[canonical] = capability
        for alias in capability.aliases:
            self._alias_map[alias.strip().lower()] = canonical
        logger.info(f"[CapabilityRegistry] Registered capability for: {canonical} (actions={list(capability.actions.keys())})")

    def resolve_application(self, app_identifier: str) -> Tuple[ApplicationRegistrationType, Optional[ApplicationCapability], str]:
        """
        Resolve an application identifier to its registered capability contract.
        
        Returns:
            (registration_type, capability_contract_or_none, canonical_name)
            
        Guarantees:
            - If registered in catalog -> REGISTERED_APPLICATION, capability returned.
            - If found via fuzzy search / Start Menu only -> UNREGISTERED_APPLICATION.
              Fuzzy discovery does NOT create verified deep capability contracts!
        """
        if not app_identifier:
            return (ApplicationRegistrationType.UNREGISTERED_APPLICATION, None, "")

        raw = app_identifier.strip().lower()

        # 1. Exact canonical check
        if raw in self._capabilities:
            return (ApplicationRegistrationType.REGISTERED_APPLICATION, self._capabilities[raw], raw)

        # 2. Alias mapping check
        if raw in self._alias_map:
            canonical = self._alias_map[raw]
            return (ApplicationRegistrationType.REGISTERED_APPLICATION, self._capabilities[canonical], canonical)

        # 3. Global ALIASES map check
        if raw in ALIASES:
            canonical = ALIASES[raw]
            if canonical in self._capabilities:
                return (ApplicationRegistrationType.REGISTERED_APPLICATION, self._capabilities[canonical], canonical)

        # 4. AppResolver check for unregistered / fuzzy match
        # FUZZY DISCOVERY != VERIFIED CAPABILITY
        try:
            resolved_target, confidence, method = self.app_resolver.resolve(raw)
            if resolved_target and confidence >= 0.5:
                logger.warning(
                    f"[CapabilityRegistry] '{app_identifier}' resolved to target '{resolved_target}' (confidence={confidence}, method={method}) via AppResolver, "
                    f"but is NOT a verified registered capability (UNREGISTERED_APPLICATION)."
                )
                # Safe unregistered capability: only supports generic open if executable target is known
                unregistered_cap = ApplicationCapability(
                    app_name=raw,
                    registration_type=ApplicationRegistrationType.UNREGISTERED_APPLICATION,
                    display_name=app_identifier,
                    aliases=[raw],
                    metadata={"target": resolved_target, "confidence": confidence, "method": method, "fuzzy_discovered": True}
                )
                # Only allow basic generic launch, reject all deep/custom actions
                unregistered_cap.register_action(CapabilityActionSpec(
                    action_name="open",
                    description=f"Generic launch of unregistered application {raw}",
                    executor_delegate="SamHarness",
                    verification_strategy="process_window_check",
                    is_critical=False,
                ))
                return (ApplicationRegistrationType.UNREGISTERED_APPLICATION, unregistered_cap, raw)
        except Exception as exc:
            logger.debug(f"[CapabilityRegistry] AppResolver resolution exception for '{raw}': {exc}")

        # Completely unknown
        logger.warning(f"[CapabilityRegistry] Application '{app_identifier}' is completely UNREGISTERED and unknown.")
        return (ApplicationRegistrationType.UNREGISTERED_APPLICATION, None, raw)

    def is_registered_app(self, app_identifier: str) -> bool:
        """Check if an application has a verified registered capability contract."""
        reg_type, cap, _ = self.resolve_application(app_identifier)
        return reg_type == ApplicationRegistrationType.REGISTERED_APPLICATION and cap is not None

    def supports_action(self, app_identifier: str, action_name: str) -> bool:
        """Check if an application supports a specific action."""
        _, cap, _ = self.resolve_application(app_identifier)
        if not cap:
            return False
        return cap.supports_action(action_name)

    def validate_action(
        self,
        app_identifier: str,
        action_name: str,
        provided_inputs: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, Optional[str], Optional[CapabilityActionSpec]]:
        """
        Validate whether an action can be compiled and executed on the specified application.
        
        Returns:
            (is_valid, error_reason, action_spec)
        """
        reg_type, cap, canonical = self.resolve_application(app_identifier)
        provided_inputs = provided_inputs or {}

        if not cap:
            return (False, f"Application '{app_identifier}' is not registered or discovered.", None)

        if not cap.supports_action(action_name):
            if reg_type == ApplicationRegistrationType.UNREGISTERED_APPLICATION:
                return (
                    False,
                    f"Application '{app_identifier}' is UNREGISTERED. Deep action '{action_name}' is not supported.",
                    None
                )
            return (
                False,
                f"Action '{action_name}' is not supported on registered application '{canonical}'. Supported: {list(cap.actions.keys())}",
                None
            )

        spec = cap.get_action(action_name)
        if spec is None:
            return (False, f"Action specification for '{action_name}' on '{canonical}' not found.", None)

        # Validate inputs
        valid_inputs, missing = spec.validate_inputs(provided_inputs)
        if not valid_inputs:
            return (False, f"Missing required input(s) for '{canonical}.{action_name}': {missing}", spec)

        return (True, None, spec)
