"""
Canonical Spotify Capability Specification for Sam V2.
Consolidated into capabilities/spotify/capability.py during Phase E3.

Defines the declarative capability contract for Spotify:
- Actions: open, verify_ready, search, play, pause, resume, verify_playback
- Tool mappings: spotify.search, spotify.play
- Input requirements and verification strategies
"""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_spotify_capability() -> ApplicationCapability:
    """Returns the canonical ApplicationCapability specification for Spotify."""
    spotify = ApplicationCapability(
        app_name="spotify",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Spotify",
        aliases=["spotify", "music", "spotify music"],
    )
    spotify.register_action(CapabilityActionSpec(
        action_name="open",
        description="Launch or focus Spotify application",
        executor_delegate="AgentHarness",
        verification_strategy="process_window_check",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="verify_ready",
        description="Verify Spotify UI is loaded and responsive",
        executor_delegate="DeterministicScheduler",
        verification_strategy="ui_ready_check",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="search",
        description="Search for a track, album, or artist on Spotify",
        required_inputs=["query"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="ui_focus_check",
        tool_name="spotify.search",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="play",
        description="Play music or resume playback",
        optional_inputs=["track", "query"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.play",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="pause",
        description="Pause Spotify playback",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="resume",
        description="Resume Spotify playback",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.play",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="verify_playback",
        description="Verify Spotify is currently playing audio",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
    ))
    return spotify


__all__ = ["get_spotify_capability"]
