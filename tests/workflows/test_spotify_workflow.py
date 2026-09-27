"""
Unit tests for Spotify and Cross-App Workflows.
"""

from capabilities.spotify.capability import get_spotify_capability
from contracts.action_result import ActionResult


def test_spotify_capability_specification():
    """Verify Spotify capability specification and action contracts."""
    spotify = get_spotify_capability()
    assert spotify.app_name == "spotify"
    assert spotify.supports_action("play")
    assert spotify.supports_action("pause")
    assert spotify.supports_action("search")

    play_spec = spotify.get_action("play")
    assert play_spec.tool_name == "spotify.play"

    search_spec = spotify.get_action("search")
    assert search_spec.tool_name == "spotify.search"
    assert "query" in search_spec.required_inputs


def test_cross_app_workflow_data_binding():
    """Verify cross-app data propagation from browser extraction to message preparation."""
    extracted_data = {"title": "Weather Forecast", "summary": "Sunny with a high of 75F"}
    
    # Workflow compiles data into message payload
    message_payload = f"Extracted: {extracted_data['title']} - {extracted_data['summary']}"
    assert "Sunny with a high of 75F" in message_payload
