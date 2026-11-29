"""
Focused Unit Tests for Spotify Song Matching, Candidate Selection, and Playback Verification.
tests/workflows/test_spotify_song_matching_verification.py

Explicitly validates:
Case 1 — Exact title
    User: play love -> Spotify: Love -> match
Case 2 — Metadata suffix
    Selected: Love -> Currently playing: Love (Official Audio) -> match
Case 3 — Artist variation
    Selected: Love — Eminem -> Currently playing: Eminem - Love -> match
Case 4 — Wrong artist
    Selected: Love — Eminem -> Currently playing: Love — Different Artist -> reject
Case 5 — Mix/container problem
    User: play love by eminem -> Candidate 'Love Mix' not selected when 'Love' track exists.
    Playing a mix when track was requested fails playback verification.
Case 6 — User query vs actual Spotify metadata
    User: play bagundu po -> Selected: Bagundhi Po -> Currently playing: Bagundhi Po - Sid Sriram -> match
Case 7 — Capitalization / punctuation
    Selected: Best Friend (Rex Orange County) -> Currently playing: Rex Orange County - Best Friend -> match
Case 8 — Wrong track
    Selected: Song A — Artist A -> Currently playing: Song B — Artist B -> reject
Case 9 — Explicit mix request
    User: play my love mix -> Selects playlist/mix container appropriately
Case 10 — Remastered & Feature suffix handling
    Selected: In the End -> Currently playing: Linkin Park - In the End (Remastered 2020) -> match
"""

import pytest
from unittest.mock import patch, MagicMock

from capabilities.spotify.matcher import (
    SpotifySearchResult,
    SpotifyResultType,
    parse_query_intent,
    select_search_result,
    clean_metadata_title,
    is_container_title,
    parse_spotify_window_title,
    compute_match_score,
    match_playback_metadata,
    SPOTIFY_TRACK_NOT_FOUND,
)
from capabilities.spotify.verification import verify_spotify_playback


# ==============================================================================
# Case 1: Exact title
# User: play love
# Spotify: Love
# Expected: match
# ==============================================================================
def test_case_1_exact_title():
    intent = parse_query_intent("play love")
    assert intent["requested_type"] == SpotifyResultType.TRACK
    assert intent["title"] == "love"

    candidates = [
        {"title": "Love", "artist": "Kendrick Lamar", "type": "track", "uri": "spotify:track:love1"},
        {"title": "Love Mix", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:love_mix"},
    ]
    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.title == "Love"
    assert selected.result_type == SpotifyResultType.TRACK

    # Verify playback against selected candidate
    is_match, reason, details = match_playback_metadata(selected, "Love")
    assert is_match is True
    assert reason == "VERIFIED"
    assert details["result"] == "PASS"

    # End-to-end verifier
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Love"):
        ok, v_status, track = verify_spotify_playback(selected_candidate=selected, timeout=0.1)
        assert ok is True
        assert v_status == "VERIFIED"
        assert track == "Love"


# ==============================================================================
# Case 2: Metadata suffix
# Selected: Love
# Currently playing: Love (Official Audio)
# Expected: match
# ==============================================================================
def test_case_2_metadata_suffix():
    selected = SpotifySearchResult(
        title="Love",
        artist="",
        result_type=SpotifyResultType.TRACK,
    )
    is_match, reason, details = match_playback_metadata(selected, "Love (Official Audio)")
    assert is_match is True
    assert reason == "VERIFIED"
    assert details["result"] == "PASS"
    assert details["title_similarity"] >= 0.95

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Love (Official Audio)"):
        ok, v_status, track = verify_spotify_playback(selected_candidate=selected, timeout=0.1)
        assert ok is True
        assert v_status == "VERIFIED"


# ==============================================================================
# Case 3: Artist variation
# Selected: Love — Eminem
# Currently playing: Eminem - Love
# Expected: match
# ==============================================================================
def test_case_3_artist_variation():
    selected = SpotifySearchResult(
        title="Love",
        artist="Eminem",
        result_type=SpotifyResultType.TRACK,
    )
    is_match, reason, details = match_playback_metadata(selected, "Eminem - Love")
    assert is_match is True
    assert reason == "VERIFIED"
    assert details["result"] == "PASS"
    assert details["artist_match"] is True

    # Also test reversed format: Love — Eminem
    is_match_rev, _, details_rev = match_playback_metadata(selected, "Love — Eminem")
    assert is_match_rev is True
    assert details_rev["artist_match"] is True

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Eminem - Love"):
        ok, v_status, track = verify_spotify_playback(selected_candidate=selected, timeout=0.1)
        assert ok is True
        assert v_status == "VERIFIED"


# ==============================================================================
# Case 4: Wrong artist
# Selected: Love — Eminem
# Currently playing: Love — Different Artist
# Expected: reject
# ==============================================================================
def test_case_4_wrong_artist():
    selected = SpotifySearchResult(
        title="Love",
        artist="Eminem",
        result_type=SpotifyResultType.TRACK,
    )
    # Playing track has matching title 'Love' but conflicting artist 'Different Artist'
    is_match, reason, details = match_playback_metadata(selected, "Love — Different Artist")
    assert is_match is False
    assert reason == "ARTIST_MISMATCH"
    assert details["result"] == "FAIL"
    assert details["artist_match"] is False

    # Also test 'Different Artist - Love'
    is_match2, reason2, details2 = match_playback_metadata(selected, "Different Artist - Love")
    assert is_match2 is False
    assert reason2 == "ARTIST_MISMATCH"
    assert details2["artist_match"] is False

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Different Artist - Love"):
        ok, v_status, track = verify_spotify_playback(selected_candidate=selected, timeout=0.1)
        assert ok is False
        assert v_status == "VERIFICATION_FAILED"


# ==============================================================================
# Case 5: Mix / container problem
# User: play love by eminem
# Search result: Love Mix
# Expected: Do not automatically select the mix if a suitable individual track exists.
# Also: playing an unrelated track from a mix must fail track verification.
# ==============================================================================
def test_case_5_mix_container_problem():
    intent = parse_query_intent("play love by eminem")
    assert intent["requested_type"] == SpotifyResultType.TRACK
    assert intent["title"] == "love"
    assert intent["artist"] == "eminem"

    candidates = [
        {"title": "Love Mix", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:love_mix"},
        {"title": "Love The Way You Lie", "artist": "Eminem", "type": "track", "uri": "spotify:track:eminem_love"},
        {"title": "Love", "artist": "Kendrick Lamar", "type": "track", "uri": "spotify:track:kendrick_love"},
    ]

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    # Must NOT select 'Love Mix' when an Eminem track exists
    assert selected.title != "Love Mix"
    assert selected.artist == "Eminem"
    assert selected.result_type == SpotifyResultType.TRACK

    # If playing a mix resulted in an unrelated track, verification must reject
    selected_target = SpotifySearchResult(title="Love", artist="Eminem", result_type=SpotifyResultType.TRACK)
    is_match, reason, details = match_playback_metadata(selected_target, "Aditya Rikhari - Jaana Samjho Na")
    assert is_match is False
    assert details["result"] == "FAIL"

    # Also playing 'Love Mix' when a TRACK was requested must fail container check
    is_match_mix, reason_mix, details_mix = match_playback_metadata(selected_target, "Love Mix")
    assert is_match_mix is False
    assert reason_mix == "CONTAINER_MISMATCH"


# ==============================================================================
# Case 6: User query vs actual Spotify metadata
# User: play bagundu po
# Selected: Bagundhi Po
# Currently playing: Bagundhi Po - Sid Sriram
# Expected: match
# ==============================================================================
def test_case_6_user_query_vs_actual_metadata():
    intent = parse_query_intent("play bagundu po")
    assert intent["requested_type"] == SpotifyResultType.TRACK

    candidates = [
        {"title": "Bagundhi Po", "artist": "Sid Sriram", "type": "track", "uri": "spotify:track:bagundhi"},
        {"title": "Telugu Hits", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:hits"},
    ]
    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.title == "Bagundhi Po"

    # Playback shows 'Bagundhi Po - Sid Sriram'
    is_match, reason, details = match_playback_metadata(selected, "Bagundhi Po - Sid Sriram")
    assert is_match is True
    assert reason == "VERIFIED"
    assert details["result"] == "PASS"

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Sid Sriram - Bagundhi Po"):
        ok, v_status, track = verify_spotify_playback(selected_candidate=selected, timeout=0.1)
        assert ok is True
        assert v_status == "VERIFIED"


# ==============================================================================
# Case 7: Capitalization / punctuation
# Selected: Best Friend
# Currently playing: Rex Orange County - Best Friend
# Expected: match
# ==============================================================================
def test_case_7_capitalization_and_punctuation():
    selected = SpotifySearchResult(
        title="Best Friend",
        artist="Rex Orange County",
        result_type=SpotifyResultType.TRACK,
    )
    is_match, reason, details = match_playback_metadata(selected, "Rex Orange County - Best Friend")
    assert is_match is True
    assert reason == "VERIFIED"
    assert details["result"] == "PASS"
    assert details["artist_match"] is True

    # Test all caps / punctuation variations
    is_match2, _, _ = match_playback_metadata(selected, "rex orange county — BEST FRIEND")
    assert is_match2 is True

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Rex Orange County - Best Friend"):
        ok, v_status, track = verify_spotify_playback(selected_candidate=selected, timeout=0.1)
        assert ok is True
        assert v_status == "VERIFIED"


# ==============================================================================
# Case 8: Wrong track
# Selected: Song A — Artist A
# Currently playing: Song B — Artist B
# Expected: reject
# ==============================================================================
def test_case_8_wrong_track():
    selected = SpotifySearchResult(
        title="Song A",
        artist="Artist A",
        result_type=SpotifyResultType.TRACK,
    )
    is_match, reason, details = match_playback_metadata(selected, "Artist B - Song B")
    assert is_match is False
    assert details["result"] == "FAIL"

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Artist B - Song B"):
        ok, v_status, track = verify_spotify_playback(selected_candidate=selected, timeout=0.1)
        assert ok is False
        assert v_status == "VERIFICATION_FAILED"


# ==============================================================================
# Case 9: Explicit mix request
# User: play my love mix
# Expected: Selects container/mix
# ==============================================================================
def test_case_9_explicit_mix_request():
    intent = parse_query_intent("play my love mix")
    assert intent["requested_type"] == SpotifyResultType.PLAYLIST

    candidates = [
        {"title": "Love", "artist": "Kendrick Lamar", "type": "track", "uri": "spotify:track:1"},
        {"title": "Love Mix", "owner": "Spotify", "type": "playlist", "uri": "spotify:playlist:1"},
    ]
    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.title == "Love Mix"


# ==============================================================================
# Case 10: Remastered & Feature suffix handling
# Selected: In the End
# Currently playing: Linkin Park - In the End (Remastered 2020)
# Expected: match
# ==============================================================================
def test_case_10_remaster_and_feature_suffix():
    selected = SpotifySearchResult(
        title="In the End",
        artist="Linkin Park",
        result_type=SpotifyResultType.TRACK,
    )
    is_match, reason, details = match_playback_metadata(selected, "Linkin Park - In the End (Remastered 2020)")
    assert is_match is True
    assert reason == "VERIFIED"
    assert details["result"] == "PASS"

    # With feature tag
    selected_feat = SpotifySearchResult(
        title="Empire State of Mind",
        artist="JAY-Z",
        result_type=SpotifyResultType.TRACK,
    )
    is_match2, _, _ = match_playback_metadata(selected_feat, "JAY-Z - Empire State of Mind (feat. Alicia Keys)")
    assert is_match2 is True
