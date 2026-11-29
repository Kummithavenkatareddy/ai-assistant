"""
Spotify Capability Package for Sam V2.
"""

from capabilities.spotify.capability import get_spotify_capability
from capabilities.spotify.driver import SpotifyDriver
from capabilities.spotify.tools import (
    SpotifySearchTool,
    SpotifySelectResultTool,
    SpotifyPlayTool,
    SpotifyShortcutTool,
)
from capabilities.spotify.verification import SpotifyVerifier

__all__ = [
    "get_spotify_capability",
    "SpotifyDriver",
    "SpotifySearchTool",
    "SpotifySelectResultTool",
    "SpotifyPlayTool",
    "SpotifyShortcutTool",
    "SpotifyVerifier",
]
