"""
Focused Unit Tests for Spotify Result Type Handling and Playback Semantics.
tests/workflows/test_spotify_result_type_handling.py

Verifies:
1. Mixed results: [TRACK, PLAYLIST, TRACK] with TRACK intent must select TRACK.
2. Mixed results: [PLAYLIST, TRACK] with TRACK intent must still select TRACK.
3. PLAYLIST intent must select PLAYLIST.
4. Track playback verification requires exact selected track.
5. Playlist playback verification does NOT require an exact predetermined track.
6. Playlist opened but not playing must fail (SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING).
7. Playlist play followed by actual playback must pass.
8. Album intent selects ALBUM.
9. Track intent must never accidentally select PLAYLIST.
10. Existing: 'play dude songs' must continue passing.
"""

import pytest
from unittest.mock import patch, MagicMock
from execution.drivers.spotify.matcher import (
    SpotifySearchResult,
    SpotifyResultType,
    parse_query_intent,
    select_search_result,
    SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING,
    SPOTIFY_TRACK_NOT_FOUND,
    SPOTIFY_PLAYLIST_NOT_FOUND,
    SPOTIFY_ALBUM_NOT_FOUND,
)
from execution.drivers.spotify.controller import SpotifyController
from execution.verification.spotify import verify_spotify_playback


# 1. Mixed results: [TRACK, PLAYLIST, TRACK] with TRACK intent must select TRACK.
def test_mixed_results_track_playlist_track():
    candidates = [
        {"title": "Pattuma", "artist": "Anirudh", "type": "track", "uri": "spotify:track:1"},
        {"title": "Telugu Love Songs 2026", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:1"},
        {"title": "Urike Urike", "artist": "Sid Sriram", "type": "track", "uri": "spotify:track:2"},
    ]
    intent = parse_query_intent("play telugu love songs")
    assert intent["requested_type"] == SpotifyResultType.TRACK

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.result_type == SpotifyResultType.TRACK
    assert selected.title in ("Pattuma", "Urike Urike")


# 2. Mixed results: [PLAYLIST, TRACK] with TRACK intent must still select TRACK.
def test_mixed_results_playlist_first_selects_track():
    candidates = [
        {"title": "Telugu Love Songs 2026", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:1"},
        {"title": "Urike Urike", "artist": "Sid Sriram", "type": "track", "uri": "spotify:track:2"},
    ]
    intent = parse_query_intent("play telugu love songs")
    assert intent["requested_type"] == SpotifyResultType.TRACK

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.result_type == SpotifyResultType.TRACK
    assert selected.title == "Urike Urike"


# 3. PLAYLIST intent must select PLAYLIST.
def test_playlist_intent_selects_playlist():
    candidates = [
        {"title": "Urike Urike", "artist": "Sid Sriram", "type": "track", "uri": "spotify:track:2"},
        {"title": "Workout Beats 2026", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:1"},
    ]
    intent = parse_query_intent("play my workout playlist")
    assert intent["requested_type"] == SpotifyResultType.PLAYLIST

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.result_type == SpotifyResultType.PLAYLIST
    assert selected.title == "Workout Beats 2026"


# 4. Track playback verification requires exact selected track.
def test_track_playback_verification_requires_exact_track():
    with patch("execution.verification.spotify.get_spotify_song", return_value="Afusic - Pal Pal"):
        # Expecting 'Pattuma' but playing 'Pal Pal' -> must fail
        verified, status, playing = verify_spotify_playback(
            expected_track="Pattuma",
            timeout=0.1,
            result_type="TRACK",
        )
        assert verified is False
        assert status == "VERIFICATION_FAILED"
        assert playing == "Afusic - Pal Pal"

    with patch("execution.verification.spotify.get_spotify_song", return_value="Anirudh - Pattuma"):
        # Expecting 'Pattuma' and playing 'Pattuma' -> must pass
        verified, status, playing = verify_spotify_playback(
            expected_track="Pattuma",
            timeout=0.1,
            result_type="TRACK",
        )
        assert verified is True
        assert status == "VERIFIED"
        assert playing == "Anirudh - Pattuma"


# 5. Playlist playback verification does NOT require an exact predetermined track.
def test_playlist_playback_verification_does_not_require_predetermined_track():
    with patch("execution.verification.spotify.get_spotify_song", return_value="Sid Sriram - Undiporaadhey"):
        # For playlist playback, playing_track does not need to equal playlist title 'Telugu All Time Hits'
        verified, status, playing = verify_spotify_playback(
            expected_track="Telugu All Time Hits",
            timeout=0.1,
            result_type="PLAYLIST",
        )
        assert verified is True
        assert status == "VERIFIED"
        assert playing == "Sid Sriram - Undiporaadhey"


# 6. Playlist opened but not playing must fail.
def test_playlist_opened_but_not_playing_fails():
    with patch.object(SpotifyController, "get_spotify_hwnd", return_value=12345), \
         patch.object(SpotifyController, "focus", return_value=True), \
         patch.object(SpotifyController, "launch_uri", return_value=True), \
         patch.object(SpotifyController, "get_playback_state", return_value="PAUSED"), \
         patch.object(SpotifyController, "get_current_track", return_value=None):

        result = {
            "title": "Workout Beats",
            "type": "playlist",
            "result_type": "PLAYLIST",
            "uri": "spotify:playlist:workout123",
        }
        ok, err_code, meta = SpotifyController.play_playlist(result, hwnd=12345)
        assert ok is False
        assert err_code == SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING
        assert meta["result_type"] == "PLAYLIST"
        assert meta["opened"] is True


# 7. Playlist play followed by actual playback must pass.
def test_playlist_play_followed_by_playback_passes():
    with patch.object(SpotifyController, "get_spotify_hwnd", return_value=12345), \
         patch.object(SpotifyController, "focus", return_value=True), \
         patch.object(SpotifyController, "launch_uri", return_value=True), \
         patch.object(SpotifyController, "get_playback_state", return_value="PLAYING"), \
         patch.object(SpotifyController, "get_current_track", return_value="Eminem - Till I Collapse"):

        result = {
            "title": "Workout Beats",
            "type": "playlist",
            "result_type": "PLAYLIST",
            "uri": "spotify:playlist:workout123",
        }
        ok, track, meta = SpotifyController.play_playlist(result, hwnd=12345)
        assert ok is True
        assert track == "Eminem - Till I Collapse"
        assert meta["playback_state"] == "PLAYING"
        assert meta["result_type"] == "PLAYLIST"
        assert meta["playlist"] == "Workout Beats"


# 8. Album intent selects ALBUM.
def test_album_intent_selects_album():
    candidates = [
        {"title": "Shape of You", "artist": "Ed Sheeran", "type": "track", "uri": "spotify:track:1"},
        {"title": "Divide", "artist": "Ed Sheeran", "type": "album", "uri": "spotify:album:1"},
        {"title": "Ed Sheeran Playlist", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:1"},
    ]
    intent = parse_query_intent("play album Divide")
    assert intent["requested_type"] == SpotifyResultType.ALBUM

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.result_type == SpotifyResultType.ALBUM
    assert selected.title == "Divide"


# 9. Track intent must never accidentally select PLAYLIST.
def test_track_intent_never_selects_playlist():
    candidates = [
        {"title": "Telugu Hits Playlist", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:1"},
        {"title": "Top Romance Playlist", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:2"},
    ]
    intent = parse_query_intent("play telugu love songs")
    assert intent["requested_type"] == SpotifyResultType.TRACK

    selected, status = select_search_result(candidates, intent)
    # Must fail with SPOTIFY_TRACK_NOT_FOUND rather than silently picking a playlist
    assert selected is None
    assert status == SPOTIFY_TRACK_NOT_FOUND


# 10. Existing: 'play dude songs' must continue passing.
def test_play_dude_songs_selects_track():
    candidates = [
        {"title": "Dude (From 'Aavesham')", "artist": "Sushin Shyam", "type": "track", "uri": "spotify:track:1"},
        {"title": "Dude Songs Collection", "owner": "User1", "type": "playlist", "uri": "spotify:playlist:1"},
    ]
    intent = parse_query_intent("play dude songs")
    assert intent["requested_type"] == SpotifyResultType.TRACK

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.result_type == SpotifyResultType.TRACK
    assert selected.title == "Dude (From 'Aavesham')"
