"""
Canonical Browser/Chrome Capability Specification for Sam V2.
Consolidated into capabilities/browser/capability.py during Phase E5.

Defines the declarative capability contract for Google Chrome / Browser:
- Actions: open, search, navigate, extract_result, close
- Tool mappings: browser.open, browser.search
- Input requirements and verification strategies
"""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_browser_capability() -> ApplicationCapability:
    """Returns the canonical ApplicationCapability specification for Google Chrome / Browser."""
    chrome = ApplicationCapability(
        app_name="chrome",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Google Chrome / Browser",
        aliases=["chrome", "google chrome", "browser", "web browser", "edge", "msedge"],
    )
    chrome.register_action(CapabilityActionSpec(
        action_name="open",
        description="Launch or focus Google Chrome browser",
        executor_delegate="AgentHarness",
        verification_strategy="process_window_check",
        tool_name="browser.open",
    ))
    chrome.register_action(CapabilityActionSpec(
        action_name="search",
        description="Search the web via browser engine",
        required_inputs=["query"],
        output_fields=["search_result", "search_url"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="dom_result_check",
        tool_name="browser.search",
    ))
    chrome.register_action(CapabilityActionSpec(
        action_name="navigate",
        description="Navigate to a specific URL",
        required_inputs=["url"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="dom_result_check",
        tool_name="browser.open",
    ))
    chrome.register_action(CapabilityActionSpec(
        action_name="extract_result",
        description="Extract text/content from search results or page",
        required_inputs=["query"],
        output_fields=["extracted_text", "summary"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="dom_result_check",
    ))
    chrome.register_action(CapabilityActionSpec(
        action_name="close",
        description="Close the browser window",
        executor_delegate="AgentHarness",
        verification_strategy="process_closed_check",
    ))
    return chrome


__all__ = ["get_browser_capability"]
