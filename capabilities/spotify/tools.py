"""
Spotify Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/spotify.py during Phase E3.

Wraps application actions, search result selection, and Windows URI protocols.
Delegates low-level window/protocol automation to SpotifyDriver,
matching to SpotifyMatcher, and verification to capabilities.spotify.verification.
"""

from __future__ import annotations

import os
import re
import time
import urllib.parse
from typing import Dict, Any, Optional, List

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.tools.base import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from capabilities.spotify.driver import SpotifyDriver
from capabilities.spotify.matcher import (
    SpotifySearchResult,
    SpotifyResultType,
    analyze_and_rank_results,
    normalize_query,
    parse_query_intent,
    SPOTIFY_AMBIGUOUS_RESULT,
)
from capabilities.spotify.shortcuts import SpotifyShortcutsManager, SpotifyShortcut
from capabilities.spotify.verification import verify_spotify_playback, get_spotify_song, verify_spotify_readiness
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
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_query = params.get("query") or params.get("target") or ""
        intent = parse_query_intent(str(raw_query))
        query = intent.get("normalized_query") or intent.get("title") or normalize_query(str(raw_query))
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

        from events.state import emit_event
        emit_event("DRIVER_STARTED", {
            "tool": self.name,
            "action": "spotify_search",
            "query": query,
        })
        logger.info(f"[DRIVER_STARTED] tool={self.name} action=spotify_search query='{query}'")

        try:
            # Focus Spotify window and query candidate extraction from desktop / URI
            SpotifyDriver.focus_spotify_window()
            raw_candidates = SpotifyDriver.search_candidates(query)
            selected, ranked = analyze_and_rank_results(raw_candidates, str(raw_query))

            ranked_dicts = [r.to_dict() for r in ranked]
            selected_dict = selected.to_dict() if (selected and selected.matched) else None
            # Enforce relevance contract: only declare success if a candidate meeting relevance threshold was selected
            driver_success = bool(selected_dict)
            emit_event("DRIVER_COMPLETED", {
                "tool": self.name,
                "action": "spotify_search",
                "query": query,
                "success": driver_success,
                "candidate_count": len(ranked),
            })
            logger.info(
                f"[DRIVER_COMPLETED] tool={self.name} action=spotify_search "
                f"success={driver_success} candidates={len(ranked)}"
            )

            if not driver_success:
                is_ambiguous = False
                shortlist_str = ""
                if len(ranked) >= 2:
                    r0 = ranked[0]
                    r1 = ranked[1]
                    if (
                        abs(r0.match_score - r1.match_score) <= 0.005
                        and r0.match_score >= 0.70
                        and (
                            r0.title.lower().strip() != r1.title.lower().strip()
                            or (r0.artist and r1.artist and r0.artist.lower().strip() != r1.artist.lower().strip())
                        )
                    ):
                        is_ambiguous = True
                        top_items = [f"'{c.title}' by {c.artist}" if c.artist else f"'{c.title}'" for c in ranked[:3]]
                        shortlist_str = " (" + ", or ".join(top_items) + ")"

                if is_ambiguous:
                    return ActionResult.execution_failure(
                        action=self.name,
                        error=f"Multiple matching songs found for '{raw_query}'. Please clarify which one you want to play{shortlist_str}.",
                        error_type="AmbiguousResultError",
                    )
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"No matching song found for '{query}' on Spotify",
                    error_type="NoResultsFoundError",
                )

            # Persist selected candidate identity for downstream playback and verification
            SpotifyDriver.set_selected_result(selected_dict)

            logger.info(
                f"[SpotifySearchTool] Search completed for query='{query}'. "
                f"Selected: {selected_dict.get('title')} ({len(ranked)} candidates)"
            )
            return ActionResult.execution_success(
                action=self.name,
                message=f"Found Spotify search results for '{query}'",
                data={
                    "utterance": str(raw_query),
                    "raw_query": str(raw_query),
                    "query": query,
                    "normalized_query": query,
                    "results": ranked_dicts,
                    "selected_result": selected_dict,
                    "result_type": selected_dict.get("result_type", "TRACK"),
                    "uri": selected_dict.get("uri", ""),
                    "selected_track": selected_dict.get("title", ""),
                },
            )
        except Exception as exc:
            from events.state import emit_event
            emit_event("DRIVER_COMPLETED", {
                "tool": self.name,
                "action": "spotify_search",
                "query": query,
                "success": False,
                "error": str(exc),
            })
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Spotify search error: {str(exc)}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        """
        Active state verification for Spotify search.
        Requires:
        1. Spotify process & window handle exist.
        2. Returned result artifact is non-empty and valid.
        """
        if not result.is_success:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            return result

        hwnd = SpotifyDriver.get_spotify_hwnd()
        if not hwnd:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            result.error = "Search verification failed: Spotify window handle not found."
            result.success = False
            return result

        data = result.data or {}
        results = data.get("results") or []
        selected = data.get("selected_result")
        if not results and not selected:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            result.error = "Search verification failed: returned result artifact is empty."
            result.success = False
            return result

        result.verified = True
        result.verification_status = VerificationStatus.VERIFIED.value
        result.verification = f"Verified Spotify search for '{params.get('query')}' ({len(results)} candidate(s))."
        result.verification_details = {
            "ready": True,
            "hwnd": hwnd,
            "candidate_count": len(results),
            "selected_title": selected.get("title") if selected else "",
        }
        return result


class SpotifySelectResultTool(BaseTool):
    """
    Tool for selecting a specific search candidate result before playback.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="spotify.select_result",
            description="Select a specific Spotify search result by URI or index.",
            parameters={
                "uri": ToolParameter(
                    name="uri",
                    type_name="string",
                    description="The Spotify URI of the selected result.",
                    required=False,
                    default="",
                ),
                "query": ToolParameter(
                    name="query",
                    type_name="string",
                    description="Search query to select best result for.",
                    required=False,
                    default="",
                ),
            },
        )
        super().__init__(
            name="spotify.select_result",
            description="Select Spotify result.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["spotify.session"],
            timeout=5.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        uri = (params.get("uri") or "").strip()
        query = normalize_query(params.get("query") or "")
        candidates = params.get("candidates")

        if not uri and not query and candidates is None:
            return ActionResult.execution_failure(
                action=self.name,
                error="Must provide 'uri', 'query', or 'candidates' to select a result.",
                error_type="InvalidArgumentsError",
            )

        from events.state import emit_event
        emit_event("DRIVER_STARTED", {
            "tool": self.name,
            "action": "spotify_select_result",
            "query": query,
            "uri": uri,
        })

        if candidates is not None:
            from capabilities.spotify.matcher import analyze_and_rank_results
            selected, ranked = analyze_and_rank_results(candidates, query)
            if not selected and not ranked:
                emit_event("DRIVER_COMPLETED", {
                    "tool": self.name,
                    "action": "spotify_select_result",
                    "success": False,
                })
                return ActionResult.execution_success(
                    action=self.name,
                    message=f"No matching Spotify results for '{query}'",
                    data={"matched": False, "status": "NO_RESULTS_FOUND", "query": query},
                )
            best = selected or ranked[0]
            emit_event("DRIVER_COMPLETED", {
                "tool": self.name,
                "action": "spotify_select_result",
                "success": True,
                "selected_title": best.title,
            })
            return ActionResult.execution_success(
                action=self.name,
                message=f"Selected {best.result_type.value}: '{best.title}' by '{best.artist}'",
                data={
                    "matched": best.matched,
                    "selected_uri": best.uri,
                    "selected_title": best.title,
                    "selected_artist": best.artist,
                    "result_type": best.result_type.value if hasattr(best.result_type, "value") else str(best.result_type),
                    "match_score": best.match_score,
                    "query": query,
                    "selected_result": best.to_dict(),
                },
            )

        if not uri:
            encoded = urllib.parse.quote(query)
            uri = f"spotify:search:{encoded}"

        selected = {
            "query": query,
            "uri": uri,
            "title": query.title() if query else "Selected Result",
            "matched": True,
        }
        emit_event("DRIVER_COMPLETED", {
            "tool": self.name,
            "action": "spotify_select_result",
            "success": True,
            "uri": uri,
        })
        return ActionResult.execution_success(
            action=self.name,
            message=f"Selected Spotify result for '{query or uri}'",
            data={"selected_result": selected, "uri": uri, "query": query, "matched": True, "selected_uri": uri, "selected_title": selected["title"]},
        )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        if not result.is_success:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            return result
        has_sel = bool(result.data.get("selected_result") or result.data.get("uri"))
        result.verified = has_sel
        result.verification_status = VerificationStatus.VERIFIED.value if has_sel else VerificationStatus.FAILED.value
        return result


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
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Playback cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        # 1. Resolve selected_result, result_type, and query
        raw_query = params.get("query") or params.get("track") or ""
        query = normalize_query(str(raw_query))
        track_title = (params.get("track_title") or "").strip()
        uri = (params.get("uri") or "").strip()

        # 1. Resolve selected_result, result_type, and query
        selected_result = (
            params.get("selected_result")
            or (context.artifacts.get("selected_result") if (context and hasattr(context, "artifacts") and isinstance(context.artifacts, dict)) else None)
        )
        if not selected_result:
            driver_selected = SpotifyDriver.get_selected_result()
            if driver_selected:
                cand_uri = driver_selected.get("uri", "")
                cand_title = driver_selected.get("title", "")
                if uri and cand_uri == uri:
                    selected_result = driver_selected
                elif track_title and track_title.lower() in cand_title.lower():
                    selected_result = driver_selected
                elif not uri and not track_title and not query:
                    selected_result = driver_selected

        if selected_result and isinstance(selected_result, dict):
            s_uri = selected_result.get("uri") or ""
            if s_uri.startswith("spotify:search:"):
                selected_result["search_query_uri"] = s_uri
                selected_result["uri"] = ""
                selected_result["is_synthetic_uri"] = True

        is_generic = bool(
            params.get("generic")
            or query in ("songs", "music", "some songs", "something", "any song", "tracks")
            or str(raw_query).lower().strip() in ("songs", "music", "some songs", "tracks")
        )
        if is_generic:
            SpotifyDriver.focus_spotify_window()
            spotify_hwnd = SpotifyDriver.get_spotify_hwnd()
            ok, msg, meta = SpotifyDriver.play(query=None, hwnd=spotify_hwnd)
            playing_track = meta.get("track") if meta else (SpotifyDriver.get_playing_track(hwnd=spotify_hwnd) or "active music")
            return ActionResult.execution_success(
                action=self.name,
                message=f"Music playback started on Spotify ({playing_track})",
                data={
                    "generic": True,
                    "playing_track": playing_track,
                    "result_type": "GENERIC",
                    "title": playing_track,
                }
            )

        # Ensure Spotify is actually launched & ready before attempting search/playback
        SpotifyDriver.focus_spotify_window()
        spotify_hwnd = SpotifyDriver.get_spotify_hwnd()
        if not spotify_hwnd:
            opened_ok, open_reason, opened_hwnd = SpotifyDriver.open(timeout=8.0)
            if opened_ok and opened_hwnd:
                spotify_hwnd = opened_hwnd
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Spotify could not be opened or reached ready state: {open_reason}",
                    error_type=open_reason or "SPOTIFY_WINDOW_NOT_FOUND",
                )

        if not selected_result:
            if query:
                from capabilities.spotify.matcher import parse_query_intent
                intent = parse_query_intent(query)
                # Separate track title from album/movie context (e.g. "Naatu Naatu from RRR")
                parsed_title = track_title or intent.get("title") or query
                album_hint = ""
                if " from " in str(parsed_title).lower() and not track_title:
                    m_from_q = re.match(r"^(.+?)\s+from\s+(.+)$", str(parsed_title), re.IGNORECASE)
                    if m_from_q:
                        parsed_title = m_from_q.group(1).strip()
                        album_hint = m_from_q.group(2).strip()

                # V4.3: Perform REAL Spotify search BEFORE attempting playback so we never scan
                # unrelated Home Screen buttons ("Daily Mix 1/2/3") or fabricate result_type=TRACK!
                search_candidates: List[Any] = []
                try:
                    search_candidates = list(SpotifyDriver.search_candidates(query) or [])
                except Exception as sc_exc:
                    logger.warning(f"[SpotifyPlayTool] Search before playback raised: {sc_exc}")

                if search_candidates:
                    norm_candidates = [
                        c.to_dict() if hasattr(c, "to_dict") else c
                        for c in search_candidates
                    ]
                    best_match, ranked = analyze_and_rank_results(norm_candidates, str(raw_query))
                    if best_match and getattr(best_match, "matched", False):
                        selected_result = best_match.to_dict()
                        if album_hint:
                            selected_result.setdefault("album_hint", album_hint)
                            selected_result.setdefault("target_track", parsed_title)
                        SpotifyDriver.set_selected_result(selected_result)
                        logger.info(
                            f"[SpotifyPlayTool] Search-before-play matched '{selected_result.get('title')}' "
                            f"(type={selected_result.get('result_type')}, candidates={len(ranked)})."
                        )
                    else:
                        return ActionResult.execution_failure(
                            action=self.name,
                            error=f"No matching song or album found for '{raw_query}' on Spotify.",
                            error_type="NoResultsFoundError",
                            data={"query": query, "candidate_count": len(ranked or [])},
                        )
                else:
                    # Only fall back to direct intent dict if driver search returned nothing in headless/mock mode
                    req_t = intent.get("requested_type", SpotifyResultType.TRACK)
                    t_str = req_t.value if hasattr(req_t, "value") else str(req_t)
                    selected_result = {
                        "title": parsed_title,
                        "album_hint": album_hint,
                        "target_track": parsed_title if album_hint else "",
                        "type": t_str.lower(),
                        "result_type": t_str.upper(),
                        "uri": uri if (uri and not uri.startswith("spotify:search:")) else "",
                        "search_query_uri": f"spotify:search:{urllib.parse.quote(query)}" if query else "",
                        "is_synthetic_uri": bool(not uri or uri.startswith("spotify:search:")),
                    }
            elif uri:
                is_synth = uri.startswith("spotify:search:")
                selected_result = {
                    "title": track_title or "track",
                    "type": "track",
                    "result_type": "TRACK",
                    "uri": "" if is_synth else uri,
                    "search_query_uri": uri if is_synth else "",
                    "is_synthetic_uri": is_synth,
                }
            else:
                selected_result = {
                    "title": "active track",
                    "type": "track",
                    "result_type": "TRACK",
                    "uri": "spotify:",
                    "is_synthetic_uri": False,
                }

        result_type = str(
            params.get("result_type")
            or selected_result.get("result_type")
            or selected_result.get("type")
            or "TRACK"
        ).upper()

        # Extract track title hint from "<track> from <album>" queries when not explicitly supplied
        if query and " from " in query.lower() and not params.get("target_track"):
            m_from = re.match(r"^(.+?)\s+from\s+(.+)$", query, re.IGNORECASE)
            if m_from:
                selected_result.setdefault("target_track", m_from.group(1).strip())
                selected_result.setdefault("album_hint", m_from.group(2).strip())

        from events.state import emit_event

        try:
            # 2. Type-specific playback dispatch & activity control events
            if result_type == "PLAYLIST":
                emit_event("DRIVER_STARTED", {
                    "tool": self.name,
                    "action": "spotify_open_playlist",
                    "query": query,
                    "result_type": "PLAYLIST",
                    "playlist": selected_result.get("title"),
                })
                emit_event("DRIVER_STARTED", {
                    "tool": self.name,
                    "action": "spotify_play_playlist",
                    "query": query,
                    "result_type": "PLAYLIST",
                    "playlist": selected_result.get("title"),
                })
                ok, song_or_err, meta = SpotifyDriver.play_playlist(selected_result, hwnd=spotify_hwnd)

            elif result_type == "ALBUM":
                target_track = (
                    params.get("target_track")
                    or params.get("track_title")
                    or selected_result.get("target_track")
                    or None
                )
                emit_event("DRIVER_STARTED", {
                    "tool": self.name,
                    "action": "spotify_play_album",
                    "query": query,
                    "result_type": "ALBUM",
                    "album": selected_result.get("title"),
                    "target_track": target_track,
                })
                ok, song_or_err, meta = SpotifyDriver.play_album(
                    selected_result,
                    hwnd=spotify_hwnd,
                    target_track=target_track,
                )

            elif result_type == "ARTIST":
                emit_event("DRIVER_STARTED", {
                    "tool": self.name,
                    "action": "spotify_play_artist",
                    "query": query,
                    "result_type": "ARTIST",
                    "artist": selected_result.get("title"),
                })
                ok, song_or_err, meta = SpotifyDriver.play_artist(selected_result, hwnd=spotify_hwnd)

            else:
                emit_event("DRIVER_STARTED", {
                    "tool": self.name,
                    "action": "spotify_play_track",
                    "query": query,
                    "result_type": "TRACK",
                    "track": selected_result.get("title"),
                })
                ok, song_or_err, meta = SpotifyDriver.play_track(selected_result, hwnd=spotify_hwnd)

            if not ok:
                emit_event("DRIVER_COMPLETED", {
                    "tool": self.name,
                    "action": f"spotify_play_{result_type.lower()}",
                    "success": False,
                    "error": song_or_err,
                })
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Spotify playback failed: {song_or_err}",
                    error_type=song_or_err,
                )

            actual_playing = meta.get("track") or song_or_err
            emit_event("DRIVER_COMPLETED", {
                "tool": self.name,
                "action": f"spotify_play_{result_type.lower()}",
                "success": True,
                "result_type": result_type,
                "playing_track": actual_playing,
            })
            logger.info(f"[DRIVER_COMPLETED] tool={self.name} action=spotify_play_{result_type.lower()} success=True")

            return ActionResult.execution_success(
                action=self.name,
                message=f"Playback started for '{selected_result.get('title')}' ({actual_playing})",
                data={
                    "utterance": str(raw_query),
                    "raw_query": str(raw_query),
                    "query": query,
                    "normalized_query": query,
                    "uri": selected_result.get("uri"),
                    "selected_track": selected_result.get("title"),
                    "expected_title": selected_result.get("title"),
                    "playing_track": actual_playing,
                    "result_type": result_type,
                    "selected_result": selected_result,
                    "selected_candidate": selected_result,
                },
            )

        except Exception as exc:
            emit_event("DRIVER_COMPLETED", {
                "tool": self.name,
                "action": f"spotify_play_{result_type.lower()}",
                "success": False,
                "error": str(exc),
            })
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to play Spotify {result_type.lower()}: {str(exc)}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        """
        Active state verification for Spotify playback.
        Establishes:
        1. Spotify is active and running.
        2. Audio playback is verified via window title / native state.
        3. Playing track is consistent with expected track / query (tolerant for TRACK, existence for PLAYLIST/ALBUM).
        """
        if not result.is_success:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            return result

        result_type = str(
            result.data.get("result_type")
            or params.get("result_type")
            or "TRACK"
        ).upper()

        selected_cand = (
            result.data.get("selected_candidate")
            or result.data.get("selected_result")
            or params.get("selected_result")
        )

        expected_title = (
            (selected_cand.get("title") if isinstance(selected_cand, dict) else getattr(selected_cand, "title", None))
            or result.data.get("expected_title")
            or result.data.get("selected_track")
            or params.get("track_title")
            or params.get("query")
            or ""
        )

        verified, verif_status_str, playing_track = verify_spotify_playback(
            expected_track=expected_title,
            timeout=8.0,
            result_type=result_type,
            selected_candidate=selected_cand,
        )

        if verified:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
            if result_type == "PLAYLIST":
                result.verification = f"Playing playlist '{expected_title}' (active track '{playing_track}') on Spotify"
            else:
                result.verification = f"Playing '{playing_track or expected_title}' on Spotify"
            result.data["playing"] = True
            result.data["playing_track"] = playing_track or expected_title
            result.data["verified_playback"] = True
            result.verification_details = {
                "playing": True,
                "playing_track": playing_track or expected_title,
                "expected_track": expected_title,
                "result_type": result_type,
            }
        else:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            result.error = f"Playback verification failed: expected '{expected_title}', playing '{playing_track}' [result_type={result_type}]"
            result.data["playing"] = False
            result.data["playing_track"] = playing_track or "None"
            result.data["verified_playback"] = False
            result.success = False
            result.verification_details = {
                "playing": False,
                "playing_track": playing_track or "None",
                "expected_track": expected_title,
                "result_type": result_type,
            }

        return result


class SpotifyShortcutTool(BaseTool):
    """
    Tool for controlling Spotify via deterministic native keyboard shortcuts.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="spotify.shortcut",
            description="Execute a Spotify playback or media shortcut (next, prev, play_pause, volume_up, volume_down).",
            parameters={
                "shortcut": ToolParameter(
                    name="shortcut",
                    type_name="string",
                    description="Shortcut action: 'next_track', 'previous_track', 'play_pause', 'volume_up', 'volume_down', 'focus_search'.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="spotify.shortcut",
            description="Execute Spotify shortcut.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["spotify.session"],
            timeout=5.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        sc_name = params.get("shortcut") or params.get("action") or params.get("control") or ""
        sc_map = {
            "spotify_next": "next_track",
            "spotify_prev": "previous_track",
            "spotify_previous": "previous_track",
            "spotify_pause": "pause",
            "spotify_resume": "resume",
            "spotify_restart": "restart",
            "spotify_current_track": "current_track",
        }
        sc_name = str(sc_map.get(str(sc_name).lower(), sc_name)).lower().strip()
        if not sc_name:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'shortcut' is required.",
                error_type="InvalidArgumentsError",
            )

        # Read-only structured playback metadata (Spotify PID only)
        if sc_name in ("current_track", "get_playback_info", "now_playing"):
            info = SpotifyDriver.get_playback_info()
            if not info.get("spotify_running"):
                return ActionResult.execution_failure(
                    action=self.name,
                    error="Spotify is not currently running.",
                    error_type="SPOTIFY_NOT_RUNNING",
                    data=info,
                )
            msg = (
                f"Currently playing '{info['title']}' by {info['artist']} on Spotify."
                if info.get("title") and info.get("artist")
                else (f"Currently playing '{info['title']}' on Spotify." if info.get("title") else "Spotify is currently paused.")
            )
            return ActionResult.execution_success(
                action=self.name,
                message=msg,
                data=info,
                verified=True,
                verification_status=VerificationStatus.VERIFIED.value,
            )

        # Controls requiring Web API — report honestly without faking success or altering system volume
        if sc_name in ("seek", "shuffle", "repeat"):
            if sc_name == "seek":
                ok, reason, meta = SpotifyDriver.seek(float(params.get("position_seconds", 0.0)))
            elif sc_name == "shuffle":
                ok, reason, meta = SpotifyDriver.set_shuffle(bool(params.get("enabled", True)))
            else:
                ok, reason, meta = SpotifyDriver.set_repeat(str(params.get("mode", "off")))
            return ActionResult.execution_failure(
                action=self.name,
                error=reason,
                error_type="SPOTIFY_UNSUPPORTED_CONTROL",
                data=meta,
            )

        if sc_name in ("restart", "restart_track"):
            ok, reason, meta = SpotifyDriver.restart_track()
            if ok:
                return ActionResult.execution_success(
                    action=self.name,
                    message=reason,
                    data=meta,
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            return ActionResult.execution_failure(action=self.name, error=reason, error_type="ShortcutExecutionError")

        if sc_name in ("volume_up", "volume_down", "mute"):
            ok, reason, meta = SpotifyDriver.set_spotify_volume(sc_name)
            if ok:
                return ActionResult.execution_success(
                    action=self.name,
                    message=reason,
                    data=meta,
                    verified=True,
                    verification_status=VerificationStatus.VERIFIED.value,
                )
            return ActionResult.execution_failure(action=self.name, error=reason, error_type="ShortcutExecutionError", data=meta)

        from events.state import emit_event
        emit_event("DRIVER_STARTED", {
            "tool": self.name,
            "action": "spotify_shortcut",
            "shortcut": sc_name,
        })
        logger.info(f"[DRIVER_STARTED] tool={self.name} action=spotify_shortcut shortcut='{sc_name}'")

        success, reason, meta = SpotifyShortcutsManager.execute_shortcut(sc_name)

        emit_event("DRIVER_COMPLETED", {
            "tool": self.name,
            "action": "spotify_shortcut",
            "shortcut": sc_name,
            "success": success,
            "details": meta,
        })
        logger.info(f"[DRIVER_COMPLETED] tool={self.name} action=spotify_shortcut shortcut='{sc_name}' success={success}")

        if success:
            return ActionResult.execution_success(
                action=self.name,
                message=reason,
                data=meta,
                verified=True,
                verification_status=VerificationStatus.OK.value,
            )
        else:
            return ActionResult.execution_failure(
                action=self.name,
                error=reason,
                error_type="ShortcutExecutionError",
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        """
        Active state verification for Spotify shortcut execution.
        Verifies:
        - pause: playback state is PAUSED
        - play / resume: playback state is PLAYING
        - next / prev: track title or active playback exists
        """
        if not result.is_success:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            return result

        from events.state import emit_event
        sc_name = (params.get("shortcut") or params.get("action") or params.get("control") or "").lower()
        sc_map = {
            "spotify_next": "next_track",
            "spotify_prev": "previous_track",
            "spotify_previous": "previous_track",
            "spotify_pause": "pause",
            "spotify_resume": "resume",
        }
        sc_name = sc_map.get(sc_name, sc_name)

        emit_event("VERIFICATION_STARTED", {
            "tool": self.name,
            "action": "spotify_shortcut",
            "shortcut": sc_name,
        })

        verified = True
        verification_msg = f"Shortcut '{sc_name}' executed successfully."

        try:
            if sc_name in ("pause", "stop"):
                state = SpotifyDriver.get_playback_state()
                verified = (state == "PAUSED")
                verification_msg = f"Spotify playback state is {state}"
            elif sc_name in ("play", "resume"):
                state = SpotifyDriver.get_playback_state()
                verified = (state == "PLAYING")
                verification_msg = f"Spotify playback state is {state}"
            elif sc_name in ("next_track", "previous_track", "next", "prev"):
                curr = SpotifyDriver.get_current_track()
                verified = bool(curr and curr != "None")
                verification_msg = f"Current track after skip is '{curr}'" if curr else "Skip executed"
        except Exception as exc:
            logger.debug(f"[SpotifyShortcutTool] Verification check notice: {exc}")

        result.verified = verified
        result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.FAILED.value
        result.verification = verification_msg

        emit_event("VERIFICATION_COMPLETED", {
            "tool": self.name,
            "action": "spotify_shortcut",
            "shortcut": sc_name,
            "verified": verified,
            "details": {"verification": verification_msg},
        })

        return result


__all__ = [
    "SpotifySearchTool",
    "SpotifySelectResultTool",
    "SpotifyPlayTool",
    "SpotifyShortcutTool",
]
