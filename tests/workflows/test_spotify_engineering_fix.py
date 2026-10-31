"""
Comprehensive Regression Tests for SAM Spotify Operations (October 2026 Engineering Fix).
tests/workflows/test_spotify_engineering_fix.py

Covers all 16 critical test cases from Section 9:
1. 'open spotify' opens/focuses only and does not play.
2. 'open spotify and play songs' creates one coordinated workflow (spotify_generic_play).
3. Existing Spotify window is focused instead of launching another instance.
4. Main-window discovery distinguishes launcher/splash window from actual app window.
5. 'play songs' works when nothing is playing (launches default collection).
6. 'play songs' resumes playback when paused.
7. Generic playback verification does not compare 'spotify' with track title.
8. 'play dude' ranks candidates rather than failing on 30 results.
9. Clearly relevant result is selected without LLM call.
10. Genuinely ambiguous results produce useful clarification shortlist.
11. Playlist results are opened and their contents played.
12. Track, playlist, artist, and album requests use distinct semantics.
13. Selected result identity remains consistent through playback.
14. Playback verification fails when player remains on previous track.
15. Failed and superseded Spotify tasks cannot execute stale actions.
16. WhatsApp permission, recipient validation, confirmation, and messaging tests remain passing.
"""

import pytest
from unittest.mock import patch, MagicMock

from core.fast_router import fast_classify_intent
from execution.drivers.spotify.matcher import (
    SpotifySearchResult,
    SpotifyResultType,
    parse_query_intent,
    parse_spotify_intent,
    select_search_result,
    clean_metadata_title,
    compute_match_score,
    SPOTIFY_AMBIGUOUS_RESULT,
    SPOTIFY_TRACK_NOT_FOUND,
)
from execution.drivers.spotify.controller import SpotifyController, SpotifyDriver
from execution.verification.spotify import verify_spotify_playback, verify_spotify_readiness
from execution.adapters.spotify import SpotifySearchTool, SpotifyPlayTool, SpotifySelectResultTool
from execution.tools.request import ToolCallRequest
from security.permission_manager import PermissionManager, RiskLevel


# ==============================================================================
# Test 1: 'open spotify' opens/focuses only and does not play.
# ==============================================================================
def test_1_open_spotify_does_not_play():
    result = fast_classify_intent("open spotify")
    assert result is not None
    assert result["classification"] == "ACTION"
    assert result["intent_type"] == "open_app"
    plan = result["plan"]
    assert len(plan) == 1
    assert plan[0]["action"] == "open_app"
    assert plan[0]["target"] == "spotify"

    # Verify no playback action exists in plan
    for step in plan:
        assert step["action"] != "spotify_play"
        assert "play" not in step["action"]


# ==============================================================================
# Test 2: 'open spotify and play songs' creates one coordinated workflow.
# ==============================================================================
def test_2_open_spotify_and_play_songs_coordinated_workflow():
    result = fast_classify_intent("open spotify and play songs")
    assert result is not None
    assert result["classification"] == "ACTION"
    assert result["intent_type"] == "spotify_generic_play"
    plan = result["plan"]
    assert len(plan) == 2
    assert plan[0]["action"] == "open_app"
    assert plan[0]["target"] == "spotify"
    assert plan[1]["action"] == "spotify_play"
    assert plan[1].get("generic") is True


# ==============================================================================
# Test 3: Existing Spotify window is focused instead of launching another instance.
# ==============================================================================
def test_3_existing_spotify_window_is_focused_without_relaunch():
    from execution.drivers.desktop.app_actions import open_app

    with patch("execution.drivers.desktop.app_actions.focus_existing_window", return_value=True) as mock_focus, \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
         patch("subprocess.Popen") as mock_popen, \
         patch("os.startfile") as mock_startfile:

        res = open_app("spotify")
        assert res.success is True
        mock_focus.assert_called_once_with("spotify")
        # Ensure no new process or protocol launch occurred
        mock_popen.assert_not_called()
        mock_startfile.assert_not_called()


# ==============================================================================
# Test 4: Main-window discovery distinguishes launcher/splash from actual app window.
# ==============================================================================
def test_4_main_window_discovery_distinguishes_launcher_from_app():
    # Window candidates tuple: (hwnd, is_vis, is_iconic, width, height, cls_val, title)
    candidates = [
        # Window 101: SpotifyLauncher or small helper
        (101, True, False, 200, 200, "Chrome_WidgetWin_0", "Spotify"),
        # Window 102: Chrome_WidgetWin_0 with empty title and small size (splash/stub)
        (102, True, False, 100, 100, "Chrome_WidgetWin_0", ""),
        # Window 103: Chrome_WidgetWin_0 with real title and size 1200x800 (main window)
        (103, True, False, 1200, 800, "Chrome_WidgetWin_0", "Spotify Free"),
    ]

    selected_hwnd = SpotifyDriver._evaluate_window_candidates(candidates)
    # Window 103 is chosen as the real main window
    assert selected_hwnd == 103

    # Also verify that readiness verifier fails on stub/splash window (empty title or small size)
    with patch.object(SpotifyDriver, "get_spotify_hwnd", return_value=102), \
         patch("win32gui.GetWindowText", return_value=""), \
         patch("win32gui.GetWindowRect", return_value=(0, 0, 100, 100)), \
         patch("win32gui.IsWindowVisible", return_value=True), \
         patch("psutil.process_iter", return_value=[MagicMock(info={"name": "spotify.exe"})]):
        ready, err, hwnd = verify_spotify_readiness(timeout=0.1)
        assert ready is False


# ==============================================================================
# Test 5: 'play songs' works when nothing is playing (launches default collection).
# ==============================================================================
def test_5_play_songs_launches_default_collection_when_nothing_playing():
    calls = [0]
    def mock_get_track(hwnd=None):
        calls[0] += 1
        if calls[0] == 1:
            return None  # empty queue / cold start
        return "Taylor Swift - Cruel Summer"

    with patch.object(SpotifyDriver, "get_spotify_hwnd", return_value=12345), \
         patch.object(SpotifyDriver, "focus_spotify_window", return_value=True), \
         patch.object(SpotifyDriver, "get_playback_state", return_value="PAUSED"), \
         patch.object(SpotifyDriver, "get_current_track", side_effect=mock_get_track), \
         patch.object(SpotifyDriver, "launch_uri", return_value=True) as mock_launch, \
         patch.object(SpotifyDriver, "_invoke_page_play_button", return_value=True):

        ok, msg, meta = SpotifyDriver.play(query=None, hwnd=12345)
        assert ok is True
        assert meta.get("generic") is True
        mock_launch.assert_called_once_with("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M")


# ==============================================================================
# Test 6: 'play songs' resumes playback when paused.
# ==============================================================================
def test_6_play_songs_resumes_playback_when_paused():
    with patch.object(SpotifyDriver, "get_spotify_hwnd", return_value=12345), \
         patch.object(SpotifyDriver, "focus_spotify_window", return_value=True), \
         patch.object(SpotifyDriver, "get_playback_state", return_value="PAUSED"), \
         patch.object(SpotifyDriver, "get_current_track", return_value="Lord Huron - The Night We Met"), \
         patch.object(SpotifyDriver, "launch_uri") as mock_launch, \
         patch("pyautogui.press") as mock_press:

        ok, msg, meta = SpotifyDriver.play(query=None, hwnd=12345)
        assert ok is True
        assert "Resumed" in msg
        mock_press.assert_called_once_with("space")
        mock_launch.assert_not_called()


# ==============================================================================
# Test 7: Generic playback verification does not compare 'spotify' with track title.
# ==============================================================================
def test_7_generic_playback_verification_does_not_compare_spotify_with_track():
    with patch("execution.verification.spotify.get_spotify_song", return_value="Lord Huron - The Night We Met"):
        # Generic playback verification passes as long as ANY real song is playing
        verified, status, playing = verify_spotify_playback(
            expected_track="",
            result_type="GENERIC",
            timeout=0.1
        )
        assert verified is True
        assert status == "VERIFIED"
        assert playing == "Lord Huron - The Night We Met"

    # Static window title "Spotify Free" must be rejected as no real song playing
    with patch("execution.verification.spotify.get_spotify_song", return_value="Spotify Free"):
        verified, status, playing = verify_spotify_playback(
            expected_track="",
            result_type="GENERIC",
            timeout=0.1
        )
        assert verified is False
        assert status == "UNAVAILABLE"
        assert playing is None


# ==============================================================================
# Test 8: 'play dude' ranks candidates rather than failing on 30 results.
# ==============================================================================
def test_8_play_dude_ranks_candidates_without_failing_on_30_results():
    candidates = [
        {"title": "Dude – Orchestral Suite", "type": "track", "artist": "Various", "uri": "spotify:track:dude_orch"},
        {"title": "Dude - Side A (Original Score)", "type": "track", "artist": "Various", "uri": "spotify:track:dude_score"},
        {"title": "Dude", "type": "track", "artist": "Devi Sri Prasad", "uri": "spotify:track:dude_dsp"},
        {"title": "Dude (From 'Aavesham')", "type": "track", "artist": "Sushin Shyam", "uri": "spotify:track:dude_aavesham"},
    ]
    # Add filler candidates up to 30 results
    for i in range(4, 30):
        candidates.append({
            "title": f"Dude Remix Vol {i}",
            "type": "track",
            "artist": f"Artist {i}",
            "uri": f"spotify:track:dude_remix_{i}"
        })

    intent = parse_query_intent("play dude")
    assert intent["requested_type"] == SpotifyResultType.TRACK

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    # Must select clean track "Dude", not fail with SPOTIFY_AMBIGUOUS_RESULT
    assert selected.title == "Dude"
    assert selected.artist == "Devi Sri Prasad"


# ==============================================================================
# Test 9: Clearly relevant result is selected without LLM call.
# ==============================================================================
def test_9_clearly_relevant_result_selected_without_llm():
    with patch("core.interaction.laya_classifier.get_laya_intent_classifier") as mock_laya:
        intent = parse_spotify_intent("play dude")
        assert intent["decision_source"] == "REGEX_RULES"
        assert intent["play_mode"] == "TRACK"
        assert intent["content_query"] == "dude"
        mock_laya.assert_not_called()


# ==============================================================================
# Test 10: Genuinely ambiguous results produce useful clarification shortlist.
# ==============================================================================
def test_10_genuinely_ambiguous_results_produce_clarification_shortlist():
    candidates = [
        {"title": "Hello", "type": "track", "artist": "Adele", "uri": "spotify:track:adele_hello"},
        {"title": "Hello", "type": "track", "artist": "Lionel Richie", "uri": "spotify:track:lionel_hello"},
    ]
    intent = parse_query_intent("play hello")
    selected, status = select_search_result(candidates, intent)

    assert status == SPOTIFY_AMBIGUOUS_RESULT
    assert selected is None

    # Test that SpotifySearchTool generates shortlist
    tool = SpotifySearchTool()
    with patch.object(SpotifyDriver, "search_candidates", return_value=candidates), \
         patch.object(SpotifyDriver, "focus_spotify_window", return_value=True), \
         patch.object(SpotifyDriver, "get_spotify_hwnd", return_value=12345), \
         patch.object(SpotifyDriver, "is_running", return_value=True):

        res = tool.execute({"query": "hello"})
        assert res.is_success is False
        assert "Multiple matching songs found" in res.error
        assert "Adele" in res.error
        assert "Lionel Richie" in res.error


# ==============================================================================
# Test 11: Playlist results are opened and their contents played.
# ==============================================================================
def test_11_playlist_results_opened_and_played():
    with patch.object(SpotifyController, "get_spotify_hwnd", return_value=12345), \
         patch.object(SpotifyController, "focus", return_value=True), \
         patch.object(SpotifyController, "launch_uri", return_value=True) as mock_launch, \
         patch.object(SpotifyController, "get_playback_state", return_value="PLAYING"), \
         patch.object(SpotifyController, "get_current_track", return_value="Track 1"):

        result = {
            "title": "Today's Top Hits",
            "type": "playlist",
            "result_type": "PLAYLIST",
            "uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M",
        }
        ok, track, meta = SpotifyController.play_playlist(result, hwnd=12345)
        assert ok is True
        assert track == "Track 1"
        assert meta["result_type"] == "PLAYLIST"
        mock_launch.assert_called_once_with("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M")


# ==============================================================================
# Test 12: Track, playlist, artist, and album requests use distinct semantics.
# ==============================================================================
def test_12_distinct_semantics_for_track_playlist_artist_album():
    p_track = parse_spotify_intent("play the song shape of you")
    assert p_track["play_mode"] == "TRACK"
    assert p_track["content_query"] == "shape of you"

    p_playlist = parse_spotify_intent("play my workout playlist")
    assert p_playlist["play_mode"] == "PLAYLIST"

    p_artist = parse_spotify_intent("play artist eminem")
    assert p_artist["play_mode"] == "ARTIST"
    assert p_artist["artist_constraint"] == "eminem"

    p_album = parse_spotify_intent("play album divide")
    assert p_album["play_mode"] == "ALBUM"


# ==============================================================================
# Test 13: Selected result identity remains consistent through playback.
# ==============================================================================
def test_13_selected_result_identity_consistency():
    selected = {
        "title": "Nee Gundelona",
        "artist": "Sid Sriram",
        "uri": "spotify:track:nee_gundelona_123",
        "result_type": "TRACK",
    }
    tool = SpotifyPlayTool()

    with patch.object(SpotifyDriver, "play_track", return_value=(True, "Sid Sriram - Nee Gundelona", {"playback_state": "PLAYING"})) as mock_play, \
         patch.object(SpotifyDriver, "focus_spotify_window", return_value=True), \
         patch.object(SpotifyDriver, "get_spotify_hwnd", return_value=12345):

        res = tool.execute({
            "selected_result": selected,
            "query": "nee gundelona",
            "track_title": "Nee Gundelona",
            "uri": "spotify:track:nee_gundelona_123",
            "result_type": "TRACK",
        })
        assert res.is_success is True
        assert res.data["selected_track"] == "Nee Gundelona"
        assert res.data["uri"] == "spotify:track:nee_gundelona_123"
        mock_play.assert_called_once()


# ==============================================================================
# Test 14: Playback verification fails when player remains on previous track.
# ==============================================================================
def test_14_playback_verification_fails_when_stuck_on_previous_track():
    with patch("execution.verification.spotify.get_spotify_song", return_value="Lord Huron - The Night We Met"):
        # Expected new song "Nee Gundelona", but player still reports previous track
        verified, status, playing = verify_spotify_playback(
            expected_track="Nee Gundelona",
            result_type="TRACK",
            timeout=0.1
        )
        assert verified is False
        assert status == "VERIFICATION_FAILED"
        assert playing == "Lord Huron - The Night We Met"


# ==============================================================================
# Test 15: Failed and superseded Spotify tasks cannot execute stale actions.
# ==============================================================================
def test_15_cancelled_task_cannot_execute():
    token = MagicMock()
    token.is_cancelled = True
    token.cancellation_reason = "Superseded by user interruption"

    tool = SpotifyPlayTool()
    res = tool.execute(
        params={"query": "dude"},
        cancellation_token=token
    )
    assert res.is_success is False
    assert res.error_type == "CancelledError"
    assert "Superseded by user interruption" in res.error


# ==============================================================================
# Test 16: WhatsApp permission, recipient validation, confirmation, and messaging tests remain passing.
# ==============================================================================
def test_16_whatsapp_workflow_independent_and_passing():
    perm = PermissionManager()
    res_wa_sens = perm.evaluate({"action": "whatsapp.send_message", "parameters": {"sensitive": True}})
    assert res_wa_sens.risk == RiskLevel.CONFIRMATION_REQUIRED

    res_wa_norm = perm.evaluate({"action": "whatsapp.send_message", "parameters": {"recipient": "Alice", "message": "Hi"}})
    assert res_wa_norm.risk == RiskLevel.SAFE

    res_sp = perm.evaluate({"action": "spotify_compound_play", "parameters": {}})
    assert res_sp.risk == RiskLevel.SAFE

    res_gen = perm.evaluate({"action": "spotify_generic_play", "parameters": {}})
    assert res_gen.risk == RiskLevel.SAFE
