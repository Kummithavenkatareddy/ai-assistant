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
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="resume",
        description="Resume Spotify playback",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.play",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="next",
        description="Skip to next Spotify track",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="previous",
        description="Return to previous Spotify track",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="restart",
        description="Restart the current Spotify track from the beginning",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="current_track",
        description="Inspect currently playing Spotify track metadata (Spotify PID only)",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="volume",
        description="Adjust Spotify-app volume only (never mutates system master volume)",
        optional_inputs=["direction"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="ui_focus_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="seek",
        description="Seek within current track (reports unsupported when desktop API lacks seek)",
        optional_inputs=["position_seconds"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="shuffle",
        description="Toggle shuffle mode (Spotify-scoped)",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="repeat",
        description="Toggle repeat mode (Spotify-scoped)",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
        tool_name="spotify.shortcut",
    ))
    spotify.register_action(CapabilityActionSpec(
        action_name="verify_playback",
        description="Verify Spotify is currently playing audio",
        executor_delegate="DeterministicScheduler",
        verification_strategy="playback_state_check",
    ))
    return spotify


__all__ = ["get_spotify_capability"]
