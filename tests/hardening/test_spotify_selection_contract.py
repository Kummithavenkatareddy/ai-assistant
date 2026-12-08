"""
Regression Test Suite for Spotify Selection Contract, Generic Playback, and Task Lifecycle.
tests/hardening/test_spotify_selection_contract.py

Covers all 12 regression test requirements from the SAM wrong-track audit:
1. A specific query with a low-scoring unrelated candidate does not start playback.
2. A query returning 'Telugu Love Songs by Spotify' does not invoke 'Play Discover Weekly' for 'Dudesongs'.
3. A specific query whose candidate cannot be matched returns an honest no-match/clarification outcome.
4. Search selection identity is preserved into the playback action and final verification.
5. A wrong actual track is rejected without a success response.
6. 'Play songs in Spotify' follows generic playback semantics and does not compare title against 'songs'.
7. 'Open Spotify' does not trigger search or playback.
8. 'Play Yeshanagula' retains its exact query.
9. Track, playlist, album, and artist results are handled as distinct result types.
10. Missing artist constraints do not make an unrelated title pass verification.
11. Stale or terminal tasks are excluded from new-command matching and recovery; active tasks remain eligible.
12. Existing WhatsApp individual-contact, group-confirmation, rejection, and idempotency tests remain passing.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from capabilities.spotify.matcher import (
    SpotifySearchResult,
    SpotifyResultType,
    SpotifyQueryType,
    parse_query_intent,
    select_search_result,
    is_container_title,
    compute_match_score,
    SPOTIFY_TRACK_NOT_FOUND,
)
from capabilities.spotify.controller import SpotifyController
from capabilities.spotify.tools import SpotifySearchTool, SpotifyPlayTool
from capabilities.spotify.verification import verify_spotify_playback
from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
from persistence.task_state_store import TaskStateStore
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    VALID_TASK_TRANSITIONS,
)


# ==============================================================================
# Requirement 1: Low-scoring unrelated candidate does not start playback
# ==============================================================================
def test_1_specific_query_low_scoring_candidate_does_not_start_playback():
    """Specific query 'dudesongs' against candidate 'Telugu Love Songs by Spotify' (score ~0.32)
    must be rejected by select_search_result and SpotifySearchTool."""
    candidates = [
        {"title": "Telugu Love Songs by Spotify", "artist": "Spotify", "type": "track", "uri": "spotify:track:1"}
    ]
    intent = parse_query_intent("Play Dudesongs.")
    assert intent["title"].lower() == "dudesongs"
    assert not intent["is_collection"]

    selected, status = select_search_result(candidates, intent)
    assert selected is None
    assert status == SPOTIFY_TRACK_NOT_FOUND

    # Search tool must report failure when no candidate meets threshold
    tool = SpotifySearchTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=candidates):
        res = tool.execute({"query": "dudesongs"})
        assert res.is_success is False
        assert "No matching song found" in res.error or res.error_type == "NoResultsFoundError"


# ==============================================================================
# Requirement 2: Telugu Love Songs does not invoke Play Discover Weekly for Dudesongs
# ==============================================================================
def test_2_telugu_love_songs_does_not_invoke_play_discover_weekly_for_dudesongs():
    """Controller must not fall back to candidates[0] ('Play Discover Weekly')
    when searching for 'dudesongs'."""
    mock_el = MagicMock()
    mock_el.CurrentName = "Play Discover Weekly"
    mock_el.CurrentLocalizedControlType = "button"
    mock_el.CurrentBoundingRectangle = MagicMock(left=300, right=400, top=100, bottom=150)

    mock_descendants = MagicMock()
    mock_descendants.Length = 1
    mock_descendants.GetElement.return_value = mock_el

    mock_element = MagicMock()
    mock_element.FindAll.return_value = mock_descendants

    mock_cuia = MagicMock()
    mock_cuia.ElementFromHandle.return_value = mock_element

    with patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.controller.SpotifyController.focus", return_value=True), \
         patch("comtypes.client.CreateObject", return_value=mock_cuia):
        ok, msg = SpotifyController.select_and_play_track_uia("dudesongs", hwnd=1234)
        assert ok is False
        assert "Play Discover Weekly" not in msg
        assert "Could not find a play button" in msg
        mock_el.Click.assert_not_called()


# ==============================================================================
# Requirement 3: Specific query with no match returns honest no-match outcome
# ==============================================================================
def test_3_specific_query_no_match_returns_honest_no_match_outcome():
    """When no candidates meet threshold, system returns SPOTIFY_TRACK_NOT_FOUND,
    never fabricating a match."""
    candidates = [
        {"title": "Random Telugu Song", "artist": "Various", "type": "track"},
        {"title": "Some Other Track", "artist": "Artist B", "type": "track"},
    ]
    intent = parse_query_intent("Play Dudesongs.")
    selected, status = select_search_result(candidates, intent)
    assert selected is None
    assert status == SPOTIFY_TRACK_NOT_FOUND


# ==============================================================================
# Requirement 4: Search selection identity preserved into play and verification
# ==============================================================================
def test_4_search_selection_identity_preserved_into_play_and_verification():
    """Selected result from search (title, artist, type) is passed to play tool
    and checked by playback verification."""
    search_tool = SpotifySearchTool()
    candidates = [
        {"title": "Shape of You", "artist": "Ed Sheeran", "type": "track", "uri": "spotify:track:123"}
    ]
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=candidates):
        res = search_tool.execute({"query": "shape of you"})
        assert res.is_success is True
        selected = res.data.get("selected_result")
        assert selected is not None
        assert selected["title"] == "Shape of You"
        assert selected["artist"] == "Ed Sheeran"

    # Play tool receives selected_result and passes to verification
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Shape of You", {})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "MATCH_FOUND", "Shape of You")) as mock_v:
        play_res = play_tool.execute({
            "track_title": "Shape of You",
            "artist_name": "Ed Sheeran",
            "selected_result": selected,
        })
        assert play_res.is_success is True
        verified_res = play_tool.verify({"selected_result": selected}, play_res)
        assert verified_res.verified is True
        mock_v.assert_called_once()
        _, kwargs = mock_v.call_args
        assert kwargs["expected_track"] == "Shape of You"


# ==============================================================================
# Requirement 5: Wrong actual track is rejected without a success response
# ==============================================================================
def test_5_wrong_actual_track_rejected_without_success_response():
    """If actual playing track is 'Cigarettes After Sex' when expecting 'Dudesongs',
    verification must fail and SpotifyPlayTool verification must report failure."""
    from capabilities.spotify.driver import SpotifyDriver
    SpotifyDriver.set_selected_result(None)

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Caesar Roosevelt - Cigarettes After Sex"):
        verified, status, playing = verify_spotify_playback(
            expected_track="Dudesongs",
            expected_artist=None,
            timeout=0.1,
            result_type="TRACK",
        )
        assert verified is False
        assert status == "VERIFICATION_FAILED"

    # Play tool verification must reject the outcome
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Dudesongs", {})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(False, "VERIFICATION_FAILED", "Caesar Roosevelt - Cigarettes After Sex")):
        exec_res = play_tool.execute({"track_title": "Dudesongs"})
        verified_res = play_tool.verify({"track_title": "Dudesongs"}, exec_res)
        assert verified_res.verified is False
        assert verified_res.verification_status == "FAILED"
        assert "Playback verification failed" in verified_res.error


# ==============================================================================
# Requirement 6: 'Play songs in Spotify' follows generic playback semantics
# ==============================================================================
def test_6_play_songs_in_spotify_generic_playback_semantics():
    """'Play songs in Spotify' routes to generic playback, does not search for literal 'songs',
    and verifies active playback without comparing title to 'songs'."""
    # 1. Canonical RuleEngine routing
    from orchestration.fast_path.rule_engine import RuleEngine
    res = RuleEngine().match("Play songs in Spotify")
    assert res is not None
    assert res.action == "spotify_play"

    # 2. Query classification
    intent = parse_query_intent("play songs in spotify")
    assert intent.get("is_generic") is True
    assert intent.get("query_type") == SpotifyQueryType.GENERIC_MUSIC_REQUEST

    # 3. Verification with generic=True succeeds when ANY track is playing
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Caesar Roosevelt - Cigarettes After Sex"):
        verified, status, playing = verify_spotify_playback(
            expected_track="songs",
            generic=True,
            timeout=0.1,
        )
        assert verified is True
        assert status == "VERIFIED"

    # 4. Verification with generic=True fails when nothing is playing
    with patch("capabilities.spotify.verification.get_spotify_song", return_value=""):
        verified, status, playing = verify_spotify_playback(
            expected_track="songs",
            generic=True,
            timeout=0.1,
        )
        assert verified is False
        assert status in ("NOT_PLAYING", "UNAVAILABLE")


# ==============================================================================
# Requirement 7: 'Open Spotify' does not trigger search or playback
# ==============================================================================
def test_7_open_spotify_does_not_trigger_search_or_playback():
    """'Open Spotify' must generate only an open_app action."""
    from orchestration.fast_path.rule_engine import RuleEngine
    res = RuleEngine().match("Open Spotify")
    assert res is not None
    assert res.action in ("open_app", "open_spotify")
    target = (res.target or res.parameters.get("target") or res.parameters.get("app_name") or "").lower()
    assert target == "spotify" or "spotify" in res.action


# ==============================================================================
# Requirement 8: 'Play Yeshanagula' retains its exact query
# ==============================================================================
def test_8_play_yeshanagula_retains_exact_query():
    """'Play Yeshanagula.' retains exact query 'yeshanagula' without distortion."""
    from orchestration.fast_path.rule_engine import RuleEngine
    res = RuleEngine().match("Play Yeshanagula")
    assert res is not None
    assert res.action == "spotify_play"
    assert res.parameters.get("query", "").lower() == "yeshanagula"

    intent = parse_query_intent("Play Yeshanagula.")
    assert intent["title"].lower() == "yeshanagula"
    assert intent["requested_type"] == SpotifyResultType.TRACK
    assert not intent["is_collection"]


# ==============================================================================
# Requirement 9: Track, playlist, album, and artist results are distinct result types
# ==============================================================================
def test_9_track_playlist_album_artist_handled_as_distinct_result_types():
    """Query parsing distinguishes track, playlist, album, and artist intents;
    container titles like 'Telugu Love Songs by Spotify' are recognized as playlists."""
    # 1. Intent distinctions
    assert parse_query_intent("play despacito")["requested_type"] == SpotifyResultType.TRACK
    assert parse_query_intent("play my workout playlist")["requested_type"] == SpotifyResultType.PLAYLIST
    assert parse_query_intent("play album abbey road")["requested_type"] == SpotifyResultType.ALBUM
    assert parse_query_intent("play artist anirudh")["requested_type"] == SpotifyResultType.ARTIST

    # 2. Container recognition
    assert is_container_title("Telugu Love Songs by Spotify") is True
    assert is_container_title("Discover Weekly") is True
    assert is_container_title("Today's Top Hits") is True
    assert is_container_title("Despacito") is False


# ==============================================================================
# Requirement 10: Missing artist constraints do not make an unrelated title pass verification
# ==============================================================================
def test_10_missing_artist_constraint_does_not_pass_unrelated_title():
    """When user requests 'Dudesongs' without specifying an artist,
    a playing track 'Cigarettes After Sex' must NOT pass verification."""
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Caesar Roosevelt - Cigarettes After Sex"):
        verified, status, playing = verify_spotify_playback(
            expected_track="dudesongs",
            expected_artist=None,
            timeout=0.1,
            result_type="TRACK",
        )
        assert verified is False
        assert status == "VERIFICATION_FAILED"


# ==============================================================================
# Requirement 11: Stale or terminal tasks are excluded from matching and recovery
# ==============================================================================
def test_11_stale_or_terminal_tasks_excluded_from_candidate_matching_and_recovery():
    """TaskStateStore excludes terminal tasks and reaps stale RUNNING/RECOVERING tasks > 300s."""
    store = TaskStateStore()

    # 1. Active fresh task
    active_task = CanonicalTaskState(
        task_id="task_fresh",
        goal="play music",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(active_task)

    # 2. Stale abandoned task (>300s old)
    stale_task = CanonicalTaskState(
        task_id="task_stale_recovering",
        goal="play yeshanagula",
        status=TaskStateEnum.RECOVERING.value,
        created_at=time.time() - 400.0,
        updated_at=time.time() - 400.0,
    )
    store.save_canonical_task(stale_task)

    # 3. Terminal task
    terminal_task = CanonicalTaskState(
        task_id="task_completed",
        goal="open spotify",
        status=TaskStateEnum.COMPLETED.value,
        completed_at=time.time() - 300.0,
    )
    store.save_canonical_task(terminal_task)

    # Candidates should ONLY include the fresh active task
    candidates = store.get_candidate_tasks(include_recently_completed_seconds=0.0)
    cand_ids = [c.task_id for c in candidates]
    assert "task_fresh" in cand_ids
    assert "task_stale_recovering" not in cand_ids
    assert "task_completed" not in cand_ids

    # The stale task was reaped to FAILED
    reaped = store.get_canonical_task("task_stale_recovering")
    assert reaped is not None
    assert reaped.status == TaskStateEnum.FAILED.value

    # Transitioning with descriptive string as 3rd positional argument works safely
    ok, msg, state = store.transition_canonical_task("task_fresh", TaskStateEnum.COMPLETED.value, "Execution completed successfully")
    assert ok is True
    completed = store.get_canonical_task("task_fresh")
    assert completed.status == TaskStateEnum.COMPLETED.value


# ==============================================================================
# Requirement 12: WhatsApp individual-contact, group-confirmation, rejection, and idempotency tests
# ==============================================================================
def test_12_whatsapp_policy_and_idempotency_remain_passing():
    """Verify WhatsApp invariants via canonical ToolCallingLayer + ApprovalManager."""
    from capabilities.whatsapp.tools import WhatsAppSendMessageTool
    from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest
    from security.approval_manager import SecurityViolationError, get_approval_manager

    tool = WhatsAppSendMessageTool()
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)

    # Individual validated contact sends without confirmation
    mock_person = ResolvedWhatsAppRecipient(name="Alice", display_name="Alice", recipient_type="PERSON", status="RESOLVED")
    with patch.object(tool._automation, "resolve_recipient", return_value=mock_person), \
         patch.object(tool._automation, "send_message", return_value=(True, "Sent", {"verified": True})):
        res = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={"contact_name": "Alice", "message": "Hi", "recipient_type": "PERSON"},
            task_id="task_s12_person",
        ))
        assert res.is_success is True

    # Group contact requires confirmation via ToolCallingLayer
    group_args = {"contact_name": "Project Group", "message": "First update", "recipient_type": "GROUP", "is_group": True}
    with patch.object(tool._automation, "send_message") as mock_send:
        pending = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=group_args,
            task_id="task_s12_group",
        ))
        assert pending.is_success is False
        assert pending.execution_status == "WAITING_FOR_CONFIRMATION"
        mock_send.assert_not_called()

    # Approved group contact succeeds when backed by durable ApprovalManager approval
    approval_id = pending.data["approval_id"]
    get_approval_manager().record_human_decision(approval_id=approval_id, approved=True, user_id="test_user")
    with patch.object(tool._automation, "send_message", return_value=(True, "Sent", {"verified": True})):
        res = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=group_args,
            task_id="task_s12_group",
            metadata={"approval_id": approval_id},
        ))
        assert res.is_success is True

    # Caller-supplied confirmed flags are strictly rejected
    with patch.object(tool._automation, "send_message") as mock_send:
        with pytest.raises(SecurityViolationError):
            tool.execute({"contact_name": "Project Group", "message": "Second update", "confirmed": False})
        mock_send.assert_not_called()


# ==============================================================================
# SECTION 6 EXPLICIT REGRESSION TEST SCENARIOS (1 to 15) & INTEGRATION TEST
# ==============================================================================

# ------------------------------------------------------------------------------
# Scenario 1: Exact requested song appears at top of search results and is played
# ------------------------------------------------------------------------------
def test_scenario_1_exact_requested_song_at_top_is_played():
    """Scenario 1: The exact requested song appears at the top of Spotify search
    results and is the item played."""
    top_candidate = {
        "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
        "artist": "Anirudh Ravichander",
        "type": "track",
        "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK",
    }
    candidates = [top_candidate]
    intent = parse_query_intent("Play Yeshanagula song")
    selected, status = select_search_result(candidates, intent)
    assert selected is not None
    assert selected.uri == "spotify:track:0HE9a9ndSFMCELuobaW5yK"
    assert selected.title == top_candidate["title"]
    assert selected.artist == top_candidate["artist"]

    # Play tool receives selected candidate and initiates playback
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, top_candidate["title"], {"track": top_candidate["title"]})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", f"{top_candidate['artist']} - {top_candidate['title']}")):
        res = play_tool.execute({"selected_result": selected.to_dict()})
        assert res.is_success is True
        assert res.data["uri"] == "spotify:track:0HE9a9ndSFMCELuobaW5yK"

        verified_res = play_tool.verify({"selected_result": selected.to_dict()}, res)
        assert verified_res.verified is True
        assert verified_res.verification_status == "VERIFIED"


# ------------------------------------------------------------------------------
# Scenario 2: Multiple results share same title but have different result types
# ------------------------------------------------------------------------------
def test_scenario_2_multiple_results_same_title_different_result_types():
    """Scenario 2: Multiple results share the same title but have different result types
    (Track vs Single/Album vs Playlist). When user requests a song, the Track must be selected."""
    candidates = [
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "album",
            "uri": "spotify:album:4lrQs1uVuyf79sjjuLmU4p",
        },
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "track",
            "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK",
        },
        {
            "title": "Yeshanagula",
            "artist": "Spotify",
            "type": "playlist",
            "uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M",
        },
    ]
    intent = parse_query_intent("Play Yeshanagula song")
    assert intent["requested_type"] == SpotifyResultType.TRACK

    selected, status = select_search_result(candidates, intent)
    assert selected is not None
    # Must pick the Track type, NOT album or playlist
    assert selected.result_type == SpotifyResultType.TRACK
    assert selected.uri == "spotify:track:0HE9a9ndSFMCELuobaW5yK"


# ------------------------------------------------------------------------------
# Scenario 3: Intended result is visible but not currently highlighted
# ------------------------------------------------------------------------------
def test_scenario_3_intended_result_visible_not_currently_highlighted():
    """Scenario 3: In the search overlay, suggestions appear at indices 0-3 while
    the intended result is visible at index 4 (not highlighted). Selection must pick
    the intended result rather than the highlighted top suggestion."""
    candidates = [
        {"title": "yeshanagula song lyrics", "artist": "", "type": "suggestion", "uri": ""},
        {"title": "yeshanagula song ringtone", "artist": "", "type": "suggestion", "uri": ""},
        {"title": "yeshanagula song download", "artist": "", "type": "suggestion", "uri": ""},
        {"title": "yeshanagula audio", "artist": "", "type": "suggestion", "uri": ""},
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "track",
            "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK",
        },
    ]
    intent = parse_query_intent("Play Yeshanagula song")
    selected, status = select_search_result(candidates, intent)
    assert selected is not None
    # Candidate at index 4 must be selected
    assert selected.uri == "spotify:track:0HE9a9ndSFMCELuobaW5yK"
    assert selected.title == "Yeshanagula (From \"The Paradise\") (Telugu)"


# ------------------------------------------------------------------------------
# Scenario 4: Spotify search overlay changes focus or result order before selection
# ------------------------------------------------------------------------------
def test_scenario_4_search_overlay_changes_focus_or_order_before_selection():
    """Scenario 4: If overlay renders items in arbitrary or shifting order, selection
    is deterministic and chooses the best scoring candidate based on identity, not position."""
    candidates = [
        {"title": "Anirudh Hit Collection", "artist": "Various", "type": "playlist", "uri": "spotify:playlist:1"},
        {"title": "Paradise Teaser Theme", "artist": "Anirudh", "type": "track", "uri": "spotify:track:teaser"},
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "track",
            "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK",
        },
        {"title": "Yeshanagula Reprise", "artist": "Other Artist", "type": "track", "uri": "spotify:track:reprise"},
    ]
    intent = parse_query_intent("Play Yeshanagula song")
    selected, status = select_search_result(candidates, intent)
    assert selected is not None
    assert selected.uri == "spotify:track:0HE9a9ndSFMCELuobaW5yK"


# ------------------------------------------------------------------------------
# Scenario 5: Enter opens a result but does not start intended playback
# ------------------------------------------------------------------------------
def test_scenario_5_enter_opens_result_but_does_not_start_playback():
    """Scenario 5: If Enter opens a track page without starting playback (audio remains PAUSED),
    the controller detects that playback did not start and does not report false success."""
    from capabilities.spotify.controller import (
        SpotifyController,
        SPOTIFY_PLAYBACK_NOT_STARTED,
    )

    with patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.controller.SpotifyController.focus", return_value=True), \
         patch("capabilities.spotify.controller.SpotifyController.launch_uri", return_value=True), \
         patch("capabilities.spotify.controller.SpotifyController.get_playback_state", return_value="PAUSED"), \
         patch("capabilities.spotify.controller.SpotifyController.get_playing_track", return_value="Caesar Roosevelt - Cigarettes After Sex"), \
         patch("pyautogui.hotkey"):
        ok, err, meta = SpotifyController.play_track(
            {"title": "Yeshanagula", "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK"},
            hwnd=1234,
        )
        assert ok is False
        assert err == SPOTIFY_PLAYBACK_NOT_STARTED


# ------------------------------------------------------------------------------
# Scenario 6: Specific result selected, generic playback control prevented
# ------------------------------------------------------------------------------
def test_scenario_6_specific_result_selected_generic_control_prevented():
    """Scenario 6: A specific result is selected; generic UI controls (like 'Play Discover Weekly'
    or a generic 'Play' button) must not be clicked."""
    mock_el = MagicMock()
    mock_el.CurrentName = "Play Discover Weekly"
    mock_el.CurrentLocalizedControlType = "button"

    mock_descendants = MagicMock()
    mock_descendants.Length = 1
    mock_descendants.GetElement.return_value = mock_el

    mock_element = MagicMock()
    mock_element.FindAll.return_value = mock_descendants

    mock_cuia = MagicMock()
    mock_cuia.ElementFromHandle.return_value = mock_element

    with patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.controller.SpotifyController.focus", return_value=True), \
         patch("comtypes.client.CreateObject", return_value=mock_cuia):
        ok, msg = SpotifyController.select_and_play_track_uia("Yeshanagula", hwnd=1234)
        assert ok is False
        assert "Play Discover Weekly" not in msg
        mock_el.Click.assert_not_called()


# ------------------------------------------------------------------------------
# Scenario 7: Selected result's identifier is preserved from search through playback
# ------------------------------------------------------------------------------
def test_scenario_7_selected_result_identifier_preserved_search_through_playback():
    """Scenario 7: The selected result's exact URI and metadata are preserved
    from search tool execution into play tool execution and driver dispatch."""
    search_tool = SpotifySearchTool()
    candidates = [
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "track",
            "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK",
        }
    ]
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=candidates):
        search_res = search_tool.execute({"query": "Yeshanagula song"})
        assert search_res.is_success is True
        selected = search_res.data["selected_result"]
        assert selected["uri"] == "spotify:track:0HE9a9ndSFMCELuobaW5yK"
        assert selected["result_type"] == "TRACK"

    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track") as mock_play, \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Anirudh Ravichander - Yeshanagula")):
        mock_play.return_value = (True, "Yeshanagula", {"track": "Yeshanagula"})
        play_res = play_tool.execute({"selected_result": selected})
        assert play_res.is_success is True
        # Verify driver was invoked with the exact selected target containing the URI
        mock_play.assert_called_once()
        target_arg, _ = mock_play.call_args[0][0], mock_play.call_args[0]
        assert target_arg["uri"] == "spotify:track:0HE9a9ndSFMCELuobaW5yK"
        assert target_arg["title"] == "Yeshanagula (From \"The Paradise\") (Telugu)"


# ------------------------------------------------------------------------------
# Scenario 8: Actual playing track differs from intended target, verification fails
# ------------------------------------------------------------------------------
def test_scenario_8_actual_playing_track_differs_verification_fails():
    """Scenario 8: The actual playing track differs from the intended target,
    so verification fails and the task is marked failed."""
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Caesar Roosevelt - Cigarettes After Sex"):
        verified, status, playing = verify_spotify_playback(
            expected_track="Yeshanagula (From \"The Paradise\") (Telugu)",
            expected_artist="Anirudh Ravichander",
            timeout=0.1,
            result_type="TRACK",
        )
        assert verified is False
        assert status == "VERIFICATION_FAILED"
        assert playing == "Caesar Roosevelt - Cigarettes After Sex"

    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Yeshanagula", {})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(False, "VERIFICATION_FAILED", "Caesar Roosevelt - Cigarettes After Sex")):
        res = play_tool.execute({"track_title": "Yeshanagula"})
        verif = play_tool.verify({"track_title": "Yeshanagula"}, res)
        assert verif.verified is False
        assert verif.verification_status == "FAILED"
        assert verif.success is False


# ------------------------------------------------------------------------------
# Scenario 9: No reliable matching result exists, unrelated candidate rejected
# ------------------------------------------------------------------------------
def test_scenario_9_no_reliable_matching_result_unrelated_candidate_rejected():
    """Scenario 9: When no reliable matching result exists, SAM does not play
    an unrelated candidate."""
    candidates = [
        {"title": "Shape of You", "artist": "Ed Sheeran", "type": "track", "uri": "spotify:track:shape"},
        {"title": "Despacito", "artist": "Luis Fonsi", "type": "track", "uri": "spotify:track:despacito"},
    ]
    intent = parse_query_intent("Play xyznonexistenttrack999 song")
    selected, status = select_search_result(candidates, intent)
    assert selected is None
    assert status == SPOTIFY_TRACK_NOT_FOUND

    # Search tool fails honestly
    search_tool = SpotifySearchTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=candidates):
        res = search_tool.execute({"query": "xyznonexistenttrack999 song"})
        assert res.is_success is False
        assert res.error_type == "NoResultsFoundError"


# ------------------------------------------------------------------------------
# Scenario 10: Generic 'Play songs' does not use 'songs' as exact track title
# ------------------------------------------------------------------------------
def test_scenario_10_generic_play_songs_does_not_use_songs_as_exact_title():
    """Scenario 10: Generic 'Play songs' does not search for or compare against
    a track literally named 'songs'."""
    # Canonical RuleEngine routing
    from orchestration.fast_path.rule_engine import RuleEngine
    plan_res = RuleEngine().match("Play songs")
    assert plan_res is not None
    assert plan_res.action == "spotify_play"

    # Query intent
    intent = parse_query_intent("Play songs")
    assert intent.get("is_generic") is True

    # Play tool with generic=True succeeds when any music is playing
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.resume", return_value=(True, "Resumed", {})), \
         patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.driver.SpotifyDriver.get_playing_track", return_value="Anirudh - Hukum"):
        res = play_tool.execute({"generic": True})
        assert res.is_success is True
        assert res.data["generic"] is True
        assert res.data["playing_track"] == "Anirudh - Hukum"


# ------------------------------------------------------------------------------
# Scenario 11: 'Open Spotify' does not unexpectedly start a song
# ------------------------------------------------------------------------------
def test_scenario_11_open_spotify_does_not_start_song():
    """Scenario 11: 'Open Spotify' only issues open_app, never starting playback or search."""
    from orchestration.fast_path.rule_engine import RuleEngine
    res = RuleEngine().match("Open Spotify")
    assert res is not None
    assert res.action in ("open_app", "open_spotify")
    assert "search" not in res.action and "play" not in res.action


# ------------------------------------------------------------------------------
# Scenario 12: Explicitly requested artist considered; absent artist cannot boost
# ------------------------------------------------------------------------------
def test_scenario_12_explicit_artist_considered_absent_artist_cannot_boost():
    """Scenario 12: An explicitly requested artist is considered during matching;
    an absent artist cannot improve the score."""
    candidate_anirudh = {
        "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
        "artist": "Anirudh Ravichander",
        "type": "track",
        "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK",
    }
    candidate_wrong_artist = {
        "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
        "artist": "Taylor Swift",
        "type": "track",
        "uri": "spotify:track:wrong",
    }
    unrelated_candidate = {
        "title": "Random Telugu Track",
        "artist": "Anirudh Ravichander",
        "type": "track",
        "uri": "spotify:track:unrelated",
    }

    # 1. User provides artist: candidate with matching artist beats candidate with conflicting artist
    intent_with_artist = parse_query_intent("Play Yeshanagula by Anirudh")
    assert intent_with_artist["artist"].lower() == "anirudh"
    score_matching_artist = compute_match_score(
        candidate_title=candidate_anirudh["title"],
        query="Yeshanagula",
        candidate_artist=candidate_anirudh["artist"],
        query_artist="Anirudh",
    )
    score_wrong_artist = compute_match_score(
        candidate_title=candidate_wrong_artist["title"],
        query="Yeshanagula",
        candidate_artist=candidate_wrong_artist["artist"],
        query_artist="Anirudh",
    )
    assert score_matching_artist > 0.8
    assert score_wrong_artist < 0.40  # Heavily penalized for conflicting artist
    assert score_matching_artist > score_wrong_artist

    # 2. User omits artist: candidate artist on an unrelated track cannot boost score
    intent_no_artist = parse_query_intent("Play Yeshanagula")
    assert intent_no_artist.get("artist") is None
    score_unrelated = compute_match_score(
        candidate_title=unrelated_candidate["title"],
        query="Yeshanagula",
        candidate_artist=unrelated_candidate["artist"],
        query_artist="",
    )
    assert score_unrelated < 0.40  # Candidate artist cannot boost unrelated title


# ------------------------------------------------------------------------------
# Scenario 13: Failed playback attempt cannot be reported as success
# ------------------------------------------------------------------------------
def test_scenario_13_failed_playback_attempt_cannot_be_reported_as_success():
    """Scenario 13: A failed playback attempt cannot be reported as success."""
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(False, "SPOTIFY_PLAY_FAILED", {})):
        res = play_tool.execute({"track_title": "Yeshanagula"})
        assert res.is_success is False
        assert res.error_type == "SPOTIFY_PLAY_FAILED"


# ------------------------------------------------------------------------------
# Scenario 14: Retry and recovery logic cannot select an unrelated item
# ------------------------------------------------------------------------------
def test_scenario_14_retry_and_recovery_cannot_select_unrelated_item():
    """Scenario 14: Retry and recovery logic cannot select an unrelated item."""
    unrelated_candidates = [
        {"title": "Discover Weekly", "artist": "Spotify", "type": "playlist", "uri": "spotify:playlist:dw"},
        {"title": "Telugu Romance", "artist": "Various", "type": "playlist", "uri": "spotify:playlist:tr"},
    ]
    intent = parse_query_intent("Play Yeshanagula song")

    # On initial attempt or recovery retry, candidate list is vetted strictly
    selected, status = select_search_result(unrelated_candidates, intent)
    assert selected is None
    assert status == SPOTIFY_TRACK_NOT_FOUND


# ------------------------------------------------------------------------------
# Scenario 15: WhatsApp permission, confirmation, and messaging unaffected
# ------------------------------------------------------------------------------
def test_scenario_15_whatsapp_permission_confirmation_messaging_unaffected():
    """Scenario 15: Existing WhatsApp permission, confirmation, and messaging tests
    remain enforced through ToolCallingLayer."""
    from capabilities.whatsapp.tools import WhatsAppSendMessageTool
    from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest

    tool = WhatsAppSendMessageTool()
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)

    # 1. Validated person contact executes without requiring confirmation
    mock_person = ResolvedWhatsAppRecipient(name="Bob", display_name="Bob", recipient_type="PERSON", status="RESOLVED")
    with patch.object(tool._automation, "resolve_recipient", return_value=mock_person), \
         patch.object(tool._automation, "send_message", return_value=(True, "Sent", {"verified": True})):
        res = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={"contact_name": "Bob", "message": "Hello Bob", "recipient_type": "PERSON"},
            task_id="task_s15_person",
        ))
        assert res.is_success is True

    # 2. Group contact requires explicit confirmation
    mock_group = ResolvedWhatsAppRecipient(name="Family", display_name="Family", recipient_type="GROUP", status="RESOLVED")
    with patch.object(tool._automation, "resolve_recipient", return_value=mock_group):
        res = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={"contact_name": "Family", "message": "Hello Family", "recipient_type": "GROUP", "is_group": True},
            task_id="task_s15_group",
        ))
        assert res.is_success is False
        assert res.execution_status == "WAITING_FOR_CONFIRMATION"


# ==============================================================================
# INTEGRATION TEST: Mocked Search -> Selection -> Playback -> Verification Path
# ==============================================================================
def test_integration_search_selection_playback_verification_pipeline():
    """Complete integration test covering:
    Voice/Text query -> Router -> Search -> Selection (with URI) -> Playback -> Verification.
    """
    raw_query = "Play Yeshanagula song"

    # Step 1: Canonical RuleEngine classifies intent and preserves query
    from orchestration.fast_path.rule_engine import RuleEngine
    routed = RuleEngine().match(raw_query)
    assert routed is not None
    assert routed.action == "spotify_play"
    assert "yeshanagula" in routed.parameters.get("query", "").lower()

    # Step 2: SpotifySearchTool executes search and selects intended candidate
    search_tool = SpotifySearchTool()
    raw_candidates = [
        {"title": "yeshanagula song teaser", "artist": "", "type": "suggestion", "uri": ""},
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "track",
            "uri": "spotify:track:0HE9a9ndSFMCELuobaW5yK",
        },
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "album",
            "uri": "spotify:album:4lrQs1uVuyf79sjjuLmU4p",
        },
    ]

    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=raw_candidates):
        q = routed.parameters.get("query", "Yeshanagula song")
        search_res = search_tool.execute({"query": q})
        assert search_res.is_success is True
        search_verified = search_tool.verify({"query": q}, search_res)
        assert search_verified.verified is True

    selected_result = search_res.data["selected_result"]
    assert selected_result["title"] == "Yeshanagula (From \"The Paradise\") (Telugu)"
    assert selected_result["uri"] == "spotify:track:0HE9a9ndSFMCELuobaW5yK"
    assert selected_result["result_type"] == "TRACK"

    # Step 3: SpotifyPlayTool receives selected_result and initiates playback
    play_tool = SpotifyPlayTool()
    playing_track_string = "Anirudh Ravichander - Yeshanagula (From \"The Paradise\") (Telugu)"

    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, selected_result["title"], {"track": playing_track_string})), \
         patch("capabilities.spotify.verification.get_spotify_song", return_value=playing_track_string):
        play_res = play_tool.execute({
            "selected_result": selected_result,
            "track_title": selected_result["title"],
        })
        assert play_res.is_success is True
        assert play_res.data["uri"] == "spotify:track:0HE9a9ndSFMCELuobaW5yK"

        # Step 4: Verification confirms actual playing item against intended result
        verified_play_res = play_tool.verify({"selected_result": selected_result}, play_res)
        assert verified_play_res.verified is True
        assert verified_play_res.verification_status == "VERIFIED"
        assert verified_play_res.data["playing"] is True
        assert "Yeshanagula" in verified_play_res.data["playing_track"]


# ==============================================================================
# SECTION 7: Authoritative 15 Regression Requirements Verification
# ==============================================================================

def test_req1_i_wanna_be_matches_i_wanna_be_yours_strong_candidate():
    """1. 'I wanna be' matches 'I Wanna Be Yours' when it is a sufficiently strong candidate."""
    from capabilities.spotify.matcher import compute_match_score, select_search_result, parse_query_intent
    score = compute_match_score("I Wanna Be Yours", "I wanna be")
    assert score >= 0.85, f"Expected score >= 0.85 for partial title prefix, got {score}"

    candidates = [
        {"title": "I Wanna Be Yours", "artist": "Arctic Monkeys", "type": "track", "uri": "spotify:track:1"},
        {"title": "Unrelated Other Song", "artist": "Various", "type": "track", "uri": "spotify:track:2"},
    ]
    intent = parse_query_intent("Play I wanna be")
    selected, status = select_search_result(candidates, intent)
    assert selected is not None
    assert selected.title == "I Wanna Be Yours"
    assert status == "OK"


def test_req2_i_wanna_be_song_removes_intent_suffix_from_normalized_content_query():
    """2. 'I wanna be song' removes the intent suffix from the normalized content query."""
    from capabilities.spotify.matcher import normalize_query, parse_query_intent
    norm_1 = normalize_query("I wanna be song")
    assert norm_1 == "I wanna be", f"Expected 'I wanna be', got '{norm_1}'"

    intent_1 = parse_query_intent("Play I wanna be song")
    assert intent_1["normalized_query"] == "I wanna be"
    assert intent_1["raw_utterance"] == "Play I wanna be song"

    norm_2 = normalize_query("play yeshanagula song")
    assert norm_2 == "yeshanagula"

    norm_3 = normalize_query("Play the song I wanna be yours")
    assert norm_3 == "I wanna be yours"

    norm_4 = normalize_query("Play my Telugu melodies playlist")
    assert norm_4 == "Telugu melodies"


def test_req3_unrelated_track_does_not_win_merely_because_it_is_first_candidate():
    """3. An unrelated track does not win merely because it is the first candidate."""
    from capabilities.spotify.matcher import select_search_result, parse_query_intent, SPOTIFY_TRACK_NOT_FOUND
    candidates = [
        {"title": "Despacito", "artist": "Luis Fonsi", "type": "track", "uri": "spotify:track:unrelated"}
    ]
    intent = parse_query_intent("Play I wanna be")
    selected, status = select_search_result(candidates, intent)
    assert selected is None
    assert status == SPOTIFY_TRACK_NOT_FOUND


def test_req4_yeshanagula_song_cannot_select_ammayi():
    """4. 'yeshanagula song' cannot select 'Ammayi' as a successful match."""
    from capabilities.spotify.matcher import select_search_result, parse_query_intent, compute_match_score, SPOTIFY_TRACK_NOT_FOUND
    score = compute_match_score("Ammayi (From \"ANIMAL\") [TELUGU]", "yeshanagula")
    assert score < 0.30, f"Expected low score for Ammayi against Yeshanagula, got {score}"

    candidates = [
        {"title": "Ammayi (From \"ANIMAL\") [TELUGU]", "artist": "Sid Sriram", "type": "track", "uri": "spotify:track:ammayi"}
    ]
    intent = parse_query_intent("play yeshanagula song")
    selected, status = select_search_result(candidates, intent)
    assert selected is None
    assert status == SPOTIFY_TRACK_NOT_FOUND


def test_req5_correct_yeshanagula_result_selected_when_present():
    """5. The correct 'Yeshanagula (From \"The Paradise\") (Telugu)' result is selected when present."""
    from capabilities.spotify.matcher import select_search_result, parse_query_intent
    candidates = [
        {"title": "Ammayi (From \"ANIMAL\") [TELUGU]", "artist": "Sid Sriram", "type": "track"},
        {
            "title": "Yeshanagula (From \"The Paradise\") (Telugu)",
            "artist": "Anirudh Ravichander",
            "type": "track",
            "uri": "spotify:track:correct_yesh"
        },
    ]
    intent = parse_query_intent("play yeshanagula song")
    selected, status = select_search_result(candidates, intent)
    assert selected is not None
    assert selected.title == "Yeshanagula (From \"The Paradise\") (Telugu)"
    assert selected.uri == "spotify:track:correct_yesh"


def test_req6_playlist_request_selects_playlist_not_similarly_named_track():
    """6. A playlist request selects a playlist, not a similarly named track."""
    from capabilities.spotify.matcher import select_search_result, parse_query_intent, SpotifyResultType
    candidates = [
        {"title": "Telugu Melodies", "artist": "Various", "type": "track", "uri": "spotify:track:telugu"},
        {"title": "Telugu Melodies", "owner": "Spotify", "type": "playlist", "result_type": "PLAYLIST", "uri": "spotify:playlist:telugu"},
    ]
    intent = parse_query_intent("Play Telugu melodies playlist")
    assert intent["requested_type"] == SpotifyResultType.PLAYLIST

    selected, status = select_search_result(candidates, intent)
    assert selected is not None
    assert selected.result_type == SpotifyResultType.PLAYLIST
    assert selected.uri == "spotify:playlist:telugu"


def test_req7_playlist_playback_can_succeed_when_playing_track_has_different_title():
    """7. Playlist playback can succeed when the playing track has a different title from the playlist."""
    from capabilities.spotify.matcher import match_playback_metadata
    selected_playlist = {
        "title": "Telugu Melodies",
        "type": "playlist",
        "result_type": "PLAYLIST",
    }
    actual_playing = "Sid Sriram - Samajavaragamana"
    matched, reason, details = match_playback_metadata(selected_playlist, actual_playing)
    assert matched is True
    assert reason == "VERIFIED"
    assert details["result"] == "PASS"


def test_req8_artist_and_album_requests_respect_intended_content_types():
    """8. Artist and album requests respect their intended content types."""
    from capabilities.spotify.matcher import select_search_result, parse_query_intent, SpotifyResultType
    # Album request
    candidates_album = [
        {"title": "Animal", "artist": "Various Artists", "type": "track"},
        {"title": "Animal", "artist": "Various Artists", "type": "album", "result_type": "ALBUM", "uri": "spotify:album:animal"},
    ]
    intent_album = parse_query_intent("Play the album Animal")
    assert intent_album["requested_type"] == SpotifyResultType.ALBUM
    sel_alb, _ = select_search_result(candidates_album, intent_album)
    assert sel_alb is not None
    assert sel_alb.result_type == SpotifyResultType.ALBUM

    # Artist request
    candidates_artist = [
        {"title": "Anirudh Hit Song", "artist": "Anirudh Ravichander", "type": "track"},
        {"title": "Anirudh Ravichander", "type": "artist", "result_type": "ARTIST", "uri": "spotify:artist:anirudh"},
    ]
    intent_artist = parse_query_intent("Play artist Anirudh")
    assert intent_artist["requested_type"] == SpotifyResultType.ARTIST
    sel_art, _ = select_search_result(candidates_artist, intent_artist)
    assert sel_art is not None
    assert sel_art.result_type == SpotifyResultType.ARTIST


def test_req9_generic_play_songs_does_not_search_for_literal_song_called_songs():
    """9. Generic 'play songs' does not search for a literal song called 'songs'."""
    from capabilities.spotify.matcher import classify_spotify_query, compute_match_score, SpotifyQueryType
    q_type = classify_spotify_query("play songs")
    assert q_type == SpotifyQueryType.GENERIC_MUSIC_REQUEST

    score = compute_match_score("Songs", "songs", query_type=SpotifyQueryType.GENERIC_MUSIC_REQUEST)
    assert score <= 0.15, f"Expected penalization of literal 'Songs' for generic query, got {score}"


def test_req10_ambiguous_results_trigger_clarification_where_appropriate():
    """10. Ambiguous results trigger clarification where appropriate."""
    from capabilities.spotify.matcher import select_search_result, parse_query_intent, SPOTIFY_AMBIGUOUS_RESULT
    from capabilities.spotify.tools import SpotifySearchTool
    candidates = [
        {"title": "Hello", "artist": "Adele", "type": "track", "uri": "spotify:track:adele"},
        {"title": "Hello", "artist": "Lionel Richie", "type": "track", "uri": "spotify:track:lionel"},
    ]
    intent = parse_query_intent("play hello")
    selected, status = select_search_result(candidates, intent)
    assert selected is None
    assert status == SPOTIFY_AMBIGUOUS_RESULT

    tool = SpotifySearchTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=candidates):
        res = tool.execute({"query": "hello"})
        assert res.is_success is False
        assert res.error_type == "AmbiguousResultError"
        assert "clarify" in res.error.lower()


def test_req11_selected_result_identity_is_preserved_through_playback():
    """11. The selected result identity is preserved through playback."""
    from capabilities.spotify.tools import SpotifySearchTool, SpotifyPlayTool
    candidates = [
        {"title": "I Wanna Be Yours", "artist": "Arctic Monkeys", "type": "track", "uri": "spotify:track:arctic_uri"}
    ]
    search_tool = SpotifySearchTool()
    play_tool = SpotifyPlayTool()

    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=candidates):
        s_res = search_tool.execute({"query": "I wanna be song"})
        assert s_res.is_success is True
        selected = s_res.data["selected_result"]
        assert selected["uri"] == "spotify:track:arctic_uri"
        assert selected["title"] == "I Wanna Be Yours"

    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "I Wanna Be Yours", {"track": "Arctic Monkeys - I Wanna Be Yours"})):
        p_res = play_tool.execute({
            "selected_result": selected,
            "track_title": selected["title"],
        })
        assert p_res.is_success is True
        assert p_res.data["uri"] == "spotify:track:arctic_uri"
        assert p_res.data["selected_track"] == "I Wanna Be Yours"


def test_req12_verifier_rejects_playback_of_unrelated_track():
    """12. The verifier rejects playback of an unrelated track."""
    from capabilities.spotify.verification import verify_spotify_playback
    selected = {
        "title": "I Wanna Be Yours",
        "artist": "Arctic Monkeys",
        "type": "track",
        "result_type": "TRACK",
    }
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Sid Sriram - Ammayi"):
        verified, reason, track = verify_spotify_playback(
            expected_track=selected["title"],
            timeout=0.5,
            result_type="TRACK",
            selected_candidate=selected,
        )
        assert verified is False
        assert reason in ("TITLE_MISMATCH", "VERIFICATION_FAILED")


def test_req13_search_success_cannot_be_inferred_from_mere_presence_of_candidates():
    """13. Search success cannot be inferred from the mere presence of candidates."""
    from capabilities.spotify.tools import SpotifySearchTool
    candidates_88 = [
        {"title": f"Unrelated Track {i}", "artist": f"Artist {i}", "type": "track", "uri": f"spotify:track:{i}"}
        for i in range(88)
    ]
    search_tool = SpotifySearchTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=candidates_88):
        res = search_tool.execute({"query": "play yeshanagula song"})
        assert res.is_success is False
        assert res.error_type == "NoResultsFoundError"


def test_req14_existing_spotify_task_lifecycle_and_recovery_tests_continue_to_pass():
    """14. Existing Spotify task lifecycle and recovery tests continue to pass."""
    from persistence.task_state_store import TaskStateStore
    from contracts.task_state import CanonicalTaskState, TaskStateEnum
    store = TaskStateStore()
    t1 = CanonicalTaskState(task_id="spotify_t1", status=TaskStateEnum.RUNNING.value, active_tool="spotify.play")
    store.save_canonical_task(t1)
    retrieved = store.get_canonical_task("spotify_t1")
    assert retrieved is not None
    assert retrieved.status == TaskStateEnum.RUNNING.value

    # Transition to completed
    ok, msg, state = store.transition_canonical_task("spotify_t1", TaskStateEnum.COMPLETED.value, "Playback verified")
    assert ok is True
    assert store.get_canonical_task("spotify_t1").status == TaskStateEnum.COMPLETED.value


def test_req15_whatsapp_recipient_resolution_confirmation_permission_unaffected():
    """15. WhatsApp recipient-resolution, confirmation, and permission guarantees via canonical runtime."""
    from capabilities.whatsapp.tools import WhatsAppSendMessageTool
    from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest
    from security.approval_manager import SecurityViolationError, get_approval_manager

    # Verify underspecified "send a message" does not dispatch a blind WhatsApp send
    assert parse_whatsapp_intent("send a message") is None

    # Verify group recipient requires explicit confirmation through ToolCallingLayer
    tool = WhatsAppSendMessageTool()
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)
    mock_group = ResolvedWhatsAppRecipient(name="Family Group", display_name="Family Group", recipient_type="GROUP", status="RESOLVED")
    group_args = {"contact_name": "Family Group", "message": "Important update", "recipient_type": "GROUP", "is_group": True}
    with patch.object(tool._automation, "resolve_recipient", return_value=mock_group):
        res = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=group_args,
            task_id="task_req15_grp",
        ))
        assert res.is_success is False
        assert res.execution_status == "WAITING_FOR_CONFIRMATION"

    # Forged caller confirmation flag rejected; durable approval proceeds
    with pytest.raises(SecurityViolationError):
        tool.execute({"contact_name": "Family Group", "message": "Important update", "confirmed": True})

    approval_id = res.data["approval_id"]
    get_approval_manager().record_human_decision(approval_id=approval_id, approved=True, user_id="test_user")
    with patch.object(tool._automation, "resolve_recipient", return_value=mock_group), \
         patch.object(tool._automation, "send_message", return_value=(True, "Message delivered", {"verified": True})):
        res_confirmed = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=group_args,
            task_id="task_req15_grp",
            metadata={"approval_id": approval_id},
        ))
        assert res_confirmed.is_success is True


# ==============================================================================
# Section 9: Regression Tests for State-Aware Playback, Top-Result Prominence,
# Genre/Collection Semantics, and Synthetic URI Protection
# ==============================================================================

def test_sec9_1_correct_result_selected_and_passed_to_playback_driver():
    """9.1: The correct result is selected and passed to the playback driver."""
    from capabilities.spotify.controller import SpotifyController
    from capabilities.spotify.tools import SpotifyPlayTool

    candidates = [
        {
            "title": "Talk To You (ft. 54 Ultra)",
            "artist": "ANOTR, 54 Ultra",
            "type": "track",
            "result_type": "TRACK",
            "uri": "spotify:track:talktoyou123",
            "id": "cand_0",
            "index": 0,
        },
        {
            "title": "Talk To Me",
            "artist": "Stevie Nicks",
            "type": "track",
            "result_type": "TRACK",
            "uri": "spotify:track:talktome456",
            "id": "cand_1",
            "index": 1,
        }
    ]
    selected, status = SpotifyController.select_result("play talk to you", candidates=candidates)
    assert status == "OK"
    assert selected is not None
    assert "Talk To You" in selected["title"]
    assert selected["artist"] == "ANOTR, 54 Ultra"

    # Pass to playback driver tool
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "ANOTR - Talk To You (ft. 54 Ultra)", {"track": "ANOTR - Talk To You (ft. 54 Ultra)"})) as mock_play:
        res = play_tool.execute({"selected_result": selected, "track_title": selected["title"]})
        assert res.is_success is True
        mock_play.assert_called_once()
        called_arg = mock_play.call_args[0][0]
        assert called_arg["title"] == "Talk To You (ft. 54 Ultra)"
        assert called_arg["artist"] == "ANOTR, 54 Ultra"


def test_sec9_2_synthetic_search_uri_not_treated_as_real_track_uri():
    """9.2: A synthetic search URI is not treated as a real Spotify track URI."""
    from capabilities.spotify.controller import SpotifyController
    from capabilities.spotify.tools import SpotifyPlayTool

    synth_result = {
        "title": "Talk To You (ft. 54 Ultra)",
        "artist": "ANOTR, 54 Ultra",
        "type": "track",
        "result_type": "TRACK",
        "uri": "spotify:search:Talk%20To%20You%20%28ft.%2054%20Ultra%29",
        "is_synthetic_uri": True,
        "search_query_uri": "spotify:search:Talk%20To%20You%20%28ft.%2054%20Ultra%29",
    }

    # In SpotifyPlayTool.execute, synthetic URI must be sanitized so launch_uri is never passed search URI as a track
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "ANOTR - Talk To You (ft. 54 Ultra)", {"track": "ANOTR - Talk To You (ft. 54 Ultra)"})) as mock_play:
        res = play_tool.execute({"selected_result": synth_result})
        assert res.is_success is True
        passed_res = mock_play.call_args[0][0]
        # Real track URI must NOT be a spotify:search:... string
        assert not passed_res.get("uri", "").startswith("spotify:search:")
        assert passed_res.get("is_synthetic_uri") is True

    # In play_track, launch_uri must NOT be invoked with spotify:search:...
    with patch("capabilities.spotify.controller.SpotifyController.focus"), \
         patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=123), \
         patch("capabilities.spotify.controller.SpotifyController.get_playing_track", side_effect=["", "ANOTR - Talk To You"]), \
         patch("capabilities.spotify.controller.SpotifyController.get_playback_state", return_value="PLAYING"), \
         patch("capabilities.spotify.controller.SpotifyController.select_and_play_track_uia", return_value=(True, "Play Talk To You")), \
         patch("capabilities.spotify.controller.SpotifyController.launch_uri") as mock_launch:
        ok, track, meta = SpotifyController.play_track(synth_result, hwnd=123)
        assert ok is True
        # launch_uri must not be called with synthetic search URI
        mock_launch.assert_not_called()


def test_sec9_3_uia_succeeds_but_previous_track_remains_fails():
    """9.3: UI Automation invocation succeeds but playback remains on the previous track."""
    from capabilities.spotify.controller import SpotifyController, SPOTIFY_TRACK_PLAYBACK_FAILED
    from capabilities.spotify.tools import SpotifyPlayTool

    selected = {
        "title": "Talk To You (ft. 54 Ultra)",
        "artist": "ANOTR, 54 Ultra",
        "type": "track",
        "result_type": "TRACK",
        "uri": "",
    }

    # Initial track was Arctic Monkeys; after invocation, Arctic Monkeys is STILL playing
    with patch("capabilities.spotify.controller.SpotifyController.focus"), \
         patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=123), \
         patch("capabilities.spotify.controller.SpotifyController.get_playing_track", return_value="Arctic Monkeys - I Wanna Be Yours"), \
         patch("capabilities.spotify.controller.SpotifyController.get_playback_state", return_value="PLAYING"), \
         patch("capabilities.spotify.controller.SpotifyController.select_and_play_track_uia", return_value=(True, "Talk To You (ft. 54 Ultra)")), \
         patch("capabilities.spotify.controller.SpotifyController._invoke_page_play_button", return_value=False), \
         patch("time.sleep"):
        ok, err_code, meta = SpotifyController.play_track(selected, hwnd=123)
        assert ok is False
        assert err_code == SPOTIFY_TRACK_PLAYBACK_FAILED
        assert meta["reason"] == "PREVIOUS_TRACK_STILL_PLAYING"
        assert meta["previous_track"] == "Arctic Monkeys - I Wanna Be Yours"

    # PlayTool execution must also fail and not claim success
    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(False, SPOTIFY_TRACK_PLAYBACK_FAILED, meta)):
        res = play_tool.execute({"selected_result": selected})
        assert res.is_success is False
        assert res.error_type == SPOTIFY_TRACK_PLAYBACK_FAILED


def test_sec9_4_new_track_starts_and_verifier_confirms():
    """9.4: A new track starts and the verifier confirms the correct item."""
    from capabilities.spotify.controller import SpotifyController
    from capabilities.spotify.verification import verify_spotify_playback

    selected = {
        "title": "Talk To You (ft. 54 Ultra)",
        "artist": "ANOTR, 54 Ultra",
        "type": "track",
        "result_type": "TRACK",
    }

    # Initial track: Arctic Monkeys; after invocation: transitions to ANOTR - Talk To You
    with patch("capabilities.spotify.controller.SpotifyController.focus"), \
         patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=123), \
         patch("capabilities.spotify.controller.SpotifyController.get_playing_track", side_effect=[
             "Arctic Monkeys - I Wanna Be Yours",  # initial
             "Arctic Monkeys - I Wanna Be Yours",  # during loop call 1
             "ANOTR - Talk To You (ft. 54 Ultra)", # during loop call 2: transition!
         ]), \
         patch("capabilities.spotify.controller.SpotifyController.get_playback_state", return_value="PLAYING"), \
         patch("capabilities.spotify.controller.SpotifyController.select_and_play_track_uia", return_value=(True, "Play Talk To You")), \
         patch("time.sleep"):
        ok, playing, meta = SpotifyController.play_track(selected, hwnd=123)
        assert ok is True
        assert "Talk To You" in playing

    # Verification confirms
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="ANOTR - Talk To You (ft. 54 Ultra)"):
        v_ok, v_reason, v_track = verify_spotify_playback(
            expected_track=selected["title"],
            timeout=1.0,
            result_type="TRACK",
            selected_candidate=selected,
        )
        assert v_ok is True
        assert "Talk To You" in v_track


def test_sec9_5_wrong_track_remains_active_and_task_fails():
    """9.5: The wrong track remains active and the task fails."""
    from capabilities.spotify.controller import SpotifyController, SPOTIFY_TRACK_PLAYBACK_FAILED
    from capabilities.spotify.verification import verify_spotify_playback

    selected = {
        "title": "Talk To You (ft. 54 Ultra)",
        "artist": "ANOTR, 54 Ultra",
        "type": "track",
        "result_type": "TRACK",
    }

    # Spotify plays an unrelated track (e.g. Sid Sriram - Ammayi)
    with patch("capabilities.spotify.controller.SpotifyController.focus"), \
         patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=123), \
         patch("capabilities.spotify.controller.SpotifyController.get_playing_track", return_value="Sid Sriram - Ammayi"), \
         patch("capabilities.spotify.controller.SpotifyController.get_playback_state", return_value="PLAYING"), \
         patch("capabilities.spotify.controller.SpotifyController.select_and_play_track_uia", return_value=(True, "Play Talk To You")), \
         patch("time.sleep"):
        ok, err, meta = SpotifyController.play_track(selected, hwnd=123)
        assert ok is False
        assert err == SPOTIFY_TRACK_PLAYBACK_FAILED

    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Sid Sriram - Ammayi"):
        v_ok, v_reason, _ = verify_spotify_playback(
            expected_track=selected["title"],
            timeout=0.5,
            result_type="TRACK",
            selected_candidate=selected,
        )
        assert v_ok is False


def test_sec9_6_correct_track_begins_after_bounded_transition_delay():
    """9.6: The correct track begins after a bounded transition delay."""
    from capabilities.spotify.controller import SpotifyController

    selected = {
        "title": "Talk To You (ft. 54 Ultra)",
        "artist": "ANOTR, 54 Ultra",
        "type": "track",
        "result_type": "TRACK",
    }

    # Calls: 1 (initial check), 2 (first poll, still old track), 3 (second poll, new track arrives)
    with patch("capabilities.spotify.controller.SpotifyController.focus"), \
         patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=123), \
         patch("capabilities.spotify.controller.SpotifyController.get_playing_track", side_effect=[
             "Old Track - Some Artist",
             "Old Track - Some Artist",
             "ANOTR - Talk To You (ft. 54 Ultra)",
         ]), \
         patch("capabilities.spotify.controller.SpotifyController.get_playback_state", return_value="PLAYING"), \
         patch("capabilities.spotify.controller.SpotifyController.select_and_play_track_uia", return_value=(True, "Play")), \
         patch("capabilities.spotify.controller.SpotifyController._invoke_page_play_button", return_value=True), \
         patch("time.sleep"):
        ok, playing, meta = SpotifyController.play_track(selected, hwnd=123)
        assert ok is True
        assert "Talk To You" in playing


def test_sec9_7_stale_or_mismatched_uia_element_cannot_be_selected():
    """9.7: A stale or mismatched UI element cannot be treated as the selected result."""
    from capabilities.spotify.controller import SpotifyController

    mock_el = MagicMock()
    mock_el.CurrentName = "Play Liked Songs"
    mock_el.CurrentLocalizedControlType = "button"
    mock_el.CurrentBoundingRectangle = MagicMock(left=300, right=400, top=100, bottom=150)

    mock_descendants = MagicMock()
    mock_descendants.Length = 1
    mock_descendants.GetElement.return_value = mock_el

    mock_element = MagicMock()
    mock_element.FindAll.return_value = mock_descendants

    mock_cuia = MagicMock()
    mock_cuia.ElementFromHandle.return_value = mock_element

    with patch("capabilities.spotify.controller.SpotifyController.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.controller.SpotifyController.focus", return_value=True), \
         patch("comtypes.client.CreateObject", return_value=mock_cuia):
        ok, msg = SpotifyController.select_and_play_track_uia("talk to you", hwnd=1234)
        assert ok is False
        assert "Could not find a play button" in msg


def test_sec9_8_flexible_partial_title_matching_without_artist():
    """9.8: Flexible partial-title matching works when the artist is unspecified,
    prioritizing Spotify top result (Candidate #0) over obscure matches with equal title."""
    from capabilities.spotify.matcher import parse_query_intent, select_search_result

    # Scenario from user report:
    # "play i wanna be" without explicit artist
    # Candidate 0: "I Wanna Be Yours" by Arctic Monkeys (Spotify Top Result, high prominence)
    # Candidate 4: "I Wanna Be" by Jeamy Smith (Obscure exact title match)
    candidates = [
        {"title": "I Wanna Be Yours", "artist": "Arctic Monkeys", "type": "track", "index": 0, "uri": "spotify:track:0"},
        {"title": "I Wanna Be", "artist": "Jeamy Smith", "type": "track", "index": 4, "uri": "spotify:track:4"},
    ]
    intent = parse_query_intent("play i wanna be")
    assert not intent.get("artist")

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    # Candidate 0 must win due to Top-Result prominence boost when no artist constraint is specified
    assert selected.title == "I Wanna Be Yours"
    assert selected.artist == "Arctic Monkeys"


def test_sec9_9_explicit_artist_constraints_preserved():
    """9.9: Explicit artist constraints are preserved and strictly enforced."""
    from capabilities.spotify.matcher import parse_query_intent, select_search_result

    candidates = [
        {"title": "I Wanna Be Yours", "artist": "Arctic Monkeys", "type": "track", "index": 0, "uri": "spotify:track:0"},
        {"title": "I Wanna Be", "artist": "Jeamy Smith", "type": "track", "index": 4, "uri": "spotify:track:4"},
    ]
    # User explicitly requested Jeamy Smith
    intent = parse_query_intent("play i wanna be by jeamy smith")
    assert intent.get("artist") == "jeamy smith"

    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    # Must select Jeamy Smith when requested
    assert selected.title == "I Wanna Be"
    assert selected.artist == "Jeamy Smith"


def test_sec9_10_genre_collection_semantics_no_literal_track_title():
    """9.10: Genre/playlist playback does not require an exact track-title match."""
    from capabilities.spotify.matcher import parse_query_intent, select_search_result, SpotifyQueryType
    from capabilities.spotify.verification import verify_spotify_playback

    intent = parse_query_intent("play telugu songs")
    assert intent["is_collection"] is True
    assert intent["is_genre"] is True
    assert intent["query_type"] == SpotifyQueryType.PLAYLIST_QUERY

    candidates = [
        {"title": "Telugu Hits 2026", "owner": "Spotify", "type": "playlist", "result_type": "PLAYLIST", "uri": "spotify:playlist:teluguhits"}
    ]
    selected, status = select_search_result(candidates, intent)
    assert status == "OK"
    assert selected is not None
    assert selected.result_type == SpotifyResultType.PLAYLIST

    # Verification must pass with any active track from the playlist, not requiring title to be "Telugu songs"
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Thaman S - Guntur Kaaram"):
        v_ok, v_reason, v_track = verify_spotify_playback(
            expected_track=selected.title,
            timeout=1.0,
            result_type="PLAYLIST",
            selected_candidate=selected.to_dict(),
        )
        assert v_ok is True
        assert v_track == "Thaman S - Guntur Kaaram"


def test_sec9_11_playlist_playback_verifies_collection_semantics():
    """9.11: Playlist playback verifies playlist/content semantics rather than
    comparing the playlist name to the current track title."""
    from capabilities.spotify.verification import verify_spotify_playback

    playlist_candidate = {
        "title": "Today's Top Hits",
        "result_type": "PLAYLIST",
        "type": "playlist",
        "uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M",
    }

    # Currently playing an actual song from Today's Top Hits: "Sabrina Carpenter - Espresso"
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="Sabrina Carpenter - Espresso"):
        v_ok, v_reason, v_track = verify_spotify_playback(
            expected_track="Today's Top Hits",
            timeout=1.0,
            result_type="PLAYLIST",
            selected_candidate=playlist_candidate,
        )
        assert v_ok is True
        assert v_track == "Sabrina Carpenter - Espresso"


def test_sec9_12_failed_playback_attempt_cannot_be_marked_successful():
    """9.12: A failed playback attempt cannot be marked successful."""
    from capabilities.spotify.tools import SpotifyPlayTool
    from capabilities.spotify.controller import SPOTIFY_TRACK_PLAYBACK_FAILED

    play_tool = SpotifyPlayTool()
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(False, SPOTIFY_TRACK_PLAYBACK_FAILED, {"error": SPOTIFY_TRACK_PLAYBACK_FAILED})):
        res = play_tool.execute({"track_title": "Talk To You"})
        assert res.is_success is False
        assert res.verified is False
        assert "Spotify playback failed" in res.error


def test_sec9_13_security_permission_spotify_actions_are_explicitly_safe():
    """9.13: Explicit intentional handling for supported Spotify actions in PermissionManager
    without unhandled dangerous action fallback warnings."""
    from security.permission_manager import PermissionManager, RiskLevel

    pm = PermissionManager()
    assert pm.evaluate({"action": "spotify.search"}).risk == RiskLevel.SAFE
    assert pm.evaluate({"action": "spotify.play"}).risk == RiskLevel.SAFE
    assert pm.evaluate({"action": "spotify.pause"}).risk == RiskLevel.SAFE
    assert pm.evaluate({"action": "spotify.next"}).risk == RiskLevel.SAFE
    assert pm.evaluate({"action": "spotify.previous"}).risk == RiskLevel.SAFE



