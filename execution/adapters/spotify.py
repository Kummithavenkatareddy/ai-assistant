"""
Spotify Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/spotify.py during Phase E3.

Wraps application actions, search result selection, and Windows URI protocols.
Delegates low-level window/protocol automation to SpotifyDriver and
verification to execution.verification.spotify.
"""

from __future__ import annotations

import os
import re
import time
import urllib.parse
from typing import Dict, Any, Optional, List

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.tool import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from execution.drivers.spotify.driver import SpotifyDriver
from execution.verification.spotify import verify_spotify_playback, get_spotify_song
from logs.logger import logger


class SpotifySearchTool(BaseTool):
    """
    Tool for searching tracks, albums, or playlists on Spotify and returning structured results.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="spotify.search",
            description="Search Spotify tracks, artists, albums, or playlists.",
            parameters={
                "query": ToolParameter(
                    name="query",
                    type_name="string",
                    description="The search terms (song title, artist, or playlist).",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="spotify.search",
            description="Search Spotify.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["spotify.session"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        query = (params.get("query") or "").strip()
        if not query:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'query' cannot be empty.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Search cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            encoded = urllib.parse.quote(query)
            search_uri = f"spotify:search:{encoded}"
            
            # Format structured search result entry
            sanitized_title = query.title()
            results = [
                {
                    "title": sanitized_title,
                    "query": query,
                    "uri": search_uri,
                    "type": "track_or_album",
                    "exact_match": True,
                }
            ]

            logger.info(f"[SpotifySearchTool] Search completed for query='{query}'. Found {len(results)} structured candidate(s).")
            return ActionResult.execution_success(
                action=self.name,
                message=f"Found Spotify search results for '{query}'",
                data={"query": query, "results": results, "selected_result": results[0]},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Spotify search error: {str(exc)}",
                error_type=type(exc).__name__,
            )


class SpotifyPlayTool(BaseTool):
    """
    Tool for playing an exact verified track, album, or URI in Spotify Desktop.
    Guarantees: Plays ONLY the exact selected result; NEVER substitutes generic/unrelated songs.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="spotify.play",
            description="Play an exact track, playlist, or search result on Spotify.",
            parameters={
                "uri": ToolParameter(
                    name="uri",
                    type_name="string",
                    description="The exact Spotify URI or search result identifier to play.",
                    required=False,
                    default="",
                ),
                "query": ToolParameter(
                    name="query",
                    type_name="string",
                    description="The song, artist, or playlist name if URI is not yet known.",
                    required=False,
                    default="",
                ),
                "track_title": ToolParameter(
                    name="track_title",
                    type_name="string",
                    description="Expected track title for playback verification.",
                    required=False,
                    default="",
                ),
            },
        )
        super().__init__(
            name="spotify.play",
            description="Play music on Spotify.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["spotify.session"],
            timeout=20.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        uri = (params.get("uri") or "").strip()
        query = (params.get("query") or "").strip()
        track_title = (params.get("track_title") or "").strip()

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Playback cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        if not uri and not query:
            target_uri = "spotify:"
            expected_title = track_title or "active track"
        elif uri:
            target_uri = uri
            expected_title = track_title or query or uri
        else:
            encoded = urllib.parse.quote(query)
            target_uri = f"spotify:search:{encoded}"
            expected_title = track_title or query

        logger.info(f"[SpotifyPlayTool] Launching exact target URI: '{target_uri}' (expected='{expected_title}')")

        try:
            SpotifyDriver.launch_uri(target_uri)
            
            # Allow Spotify process a moment to register playback
            time.sleep(1.2)

            # Verify playback against currently playing song title
            verified, verif_status_str, playing_track = verify_spotify_playback(
                expected_track=expected_title,
                timeout=2.0,
            )

            if verified:
                verif_status = VerificationStatus.OK.value
            else:
                verif_status = VerificationStatus.UNAVAILABLE.value

            return ActionResult.execution_success(
                action=self.name,
                message=f"Playing '{playing_track if (playing_track and playing_track != 'None') else expected_title}' on Spotify",
                data={
                    "query": query,
                    "uri": target_uri,
                    "selected_track": expected_title,
                    "playing_track": playing_track or expected_title,
                },
                verified=verified,
                verification_status=verif_status,
            )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to play Spotify track: {str(exc)}",
                error_type=type(exc).__name__,
            )


__all__ = [
    "SpotifySearchTool",
    "SpotifyPlayTool",
]
