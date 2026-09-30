"""
Canonical Spotify Driver wrapper for Sam V2.
Delegates to the authoritative SpotifyController in execution/drivers/spotify/controller.py.
"""

from execution.drivers.spotify.controller import (
    SpotifyController,
    SpotifyDriver,
    SpotifyWebAPI,
    SPOTIFY_NOISE_WORDS,
    SPOTIFY_NOT_RUNNING,
    SPOTIFY_WINDOW_NOT_FOUND,
    SPOTIFY_FOCUS_FAILED,
    SPOTIFY_SEARCH_FAILED,
    SPOTIFY_NO_RESULTS,
    SPOTIFY_AMBIGUOUS_RESULT,
    SPOTIFY_RESULT_SELECTION_FAILED,
    SPOTIFY_PLAY_FAILED,
    SPOTIFY_PLAYBACK_NOT_STARTED,
    SPOTIFY_PLAYBACK_STATE_UNKNOWN,
)

__all__ = [
    "SpotifyController",
    "SpotifyDriver",
    "SpotifyWebAPI",
    "SPOTIFY_NOISE_WORDS",
    "SPOTIFY_NOT_RUNNING",
    "SPOTIFY_WINDOW_NOT_FOUND",
    "SPOTIFY_FOCUS_FAILED",
    "SPOTIFY_SEARCH_FAILED",
    "SPOTIFY_NO_RESULTS",
    "SPOTIFY_AMBIGUOUS_RESULT",
    "SPOTIFY_RESULT_SELECTION_FAILED",
    "SPOTIFY_PLAY_FAILED",
    "SPOTIFY_PLAYBACK_NOT_STARTED",
    "SPOTIFY_PLAYBACK_STATE_UNKNOWN",
]
