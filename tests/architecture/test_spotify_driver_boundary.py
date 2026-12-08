"""
Architecture Regression Suite: Spotify Driver Boundary & Goal Result Aggregation
Tests verifying Items 16.A through 16.I from the control-plane specification:
  A. spotify.search produces a real execution result before verification.
  B. spotify.play produces a real execution result before verification.
  C. search verification cannot pass on tool invocation alone.
  D. playback verification cannot pass unless playback state is actually valid.
  E. goal result aggregation uses all required task results.
  F. "play dude songs" produces a playback response, not "App opened."
  G. failed Spotify verification causes the goal to fail.
  H. Activity Console does not show VERIFIED prematurely.
  I. selected-track/result artifact propagates from search to play where supported.
"""

import pytest
from unittest.mock import patch, MagicMock
from contracts.action_result import ActionResult, VerificationStatus
from capabilities.spotify.tools import SpotifySearchTool, SpotifyPlayTool, SpotifySelectResultTool
from interaction.conversation.manager import ConversationManager, get_conversation_manager
from contracts.goal import GoalResult, GoalStatus
from orchestration.goal import Goal


# ============================================================================
# Test A: spotify.search produces real execution result before verification
# ============================================================================
class TestSpotifySearchDriverBoundary:
    """Requirement 16.A: spotify.search produces a real execution result before verification."""

    def test_search_emits_driver_started_and_completed(self):
        tool = SpotifySearchTool()
        emitted_events = []

        def mock_emit(evt, payload):
            emitted_events.append((evt, payload))

        mock_candidates = [
            {"title": "Dude", "artist": "Sushin Shyam", "type": "track", "uri": "spotify:track:dude123"}
        ]

        with patch("events.state.emit_event", side_effect=mock_emit), \
             patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=mock_candidates):

            result = tool.execute({"query": "dude songs"})

            assert result.is_success, f"Search failed: {result.error}"
            assert result.data["query"] == "dude songs"
            assert len(result.data["results"]) == 1
            assert result.data["selected_result"]["title"] == "Dude"

            event_names = [e[0] for e in emitted_events]
            assert "DRIVER_STARTED" in event_names, "DRIVER_STARTED was not emitted"
            assert "DRIVER_COMPLETED" in event_names, "DRIVER_COMPLETED was not emitted"

            idx_start = event_names.index("DRIVER_STARTED")
            idx_comp = event_names.index("DRIVER_COMPLETED")
            assert idx_start < idx_comp, "DRIVER_STARTED must precede DRIVER_COMPLETED"

            start_payload = emitted_events[idx_start][1]
            assert start_payload["action"] == "spotify_search"
            assert start_payload["query"] == "dude songs"


# ============================================================================
# Test B: spotify.play produces real execution result before verification
# ============================================================================
class TestSpotifyPlayDriverBoundary:
    """Requirement 16.B: spotify.play produces a real execution result before verification."""

    def test_play_emits_driver_started_and_completed(self):
        tool = SpotifyPlayTool()
        emitted_events = []

        def mock_emit(evt, payload):
            emitted_events.append((evt, payload))

        with patch("events.state.emit_event", side_effect=mock_emit), \
             patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=12345), \
             patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Play Dude", {"track": "Play Dude"})):

            result = tool.execute({
                "query": "dude songs",
                "uri": "spotify:track:dude123",
                "track_title": "Dude"
            })

            assert result.is_success
            assert result.data["uri"] == "spotify:track:dude123"
            assert result.data["selected_track"] == "Dude"

            event_names = [e[0] for e in emitted_events]
            assert "DRIVER_STARTED" in event_names
            assert "DRIVER_COMPLETED" in event_names

            idx_start = event_names.index("DRIVER_STARTED")
            idx_comp = event_names.index("DRIVER_COMPLETED")
            assert idx_start < idx_comp


# ============================================================================
# Test C: Search verification cannot pass on tool invocation alone
# ============================================================================
class TestSearchVerificationActiveState:
    """Requirement 16.C: search verification cannot pass on tool invocation alone."""

    def test_verification_fails_if_window_not_found(self):
        tool = SpotifySearchTool()
        fake_result = ActionResult.execution_success(
            action="spotify.search",
            data={"results": [{"title": "Dude"}], "selected_result": {"title": "Dude"}}
        )

        with patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=None):
            verified_result = tool.verify({"query": "dude"}, fake_result)
            assert not verified_result.verified
            assert verified_result.verification_status == VerificationStatus.FAILED.value
            assert not verified_result.is_success

    def test_verification_fails_if_result_artifact_empty(self):
        tool = SpotifySearchTool()
        fake_result = ActionResult.execution_success(
            action="spotify.search",
            data={"results": [], "selected_result": None}
        )

        with patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=12345):
            verified_result = tool.verify({"query": "dude"}, fake_result)
            assert not verified_result.verified
            assert verified_result.verification_status == VerificationStatus.FAILED.value

    def test_verification_passes_when_hwnd_and_results_present(self):
        tool = SpotifySearchTool()
        fake_result = ActionResult.execution_success(
            action="spotify.search",
            data={"results": [{"title": "Dude"}], "selected_result": {"title": "Dude"}}
        )

        with patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=12345):
            verified_result = tool.verify({"query": "dude"}, fake_result)
            assert verified_result.verified
            assert verified_result.verification_status == VerificationStatus.VERIFIED.value


# ============================================================================
# Test D: Playback verification cannot pass unless playback state is actually valid
# ============================================================================
class TestPlaybackVerificationActiveState:
    """Requirement 16.D: playback verification cannot pass unless playback state is actually valid."""

    def test_playback_fails_when_no_audio_playing(self):
        tool = SpotifyPlayTool()
        raw_res = ActionResult.execution_success(
            action="spotify.play",
            data={"expected_title": "Dude", "query": "dude songs"}
        )

        with patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(False, "UNAVAILABLE", None)):
            verified_result = tool.verify({"query": "dude songs"}, raw_res)
            assert not verified_result.verified
            assert verified_result.verification_status == VerificationStatus.FAILED.value
            assert not verified_result.is_success
            assert verified_result.data["playing"] is False

    def test_playback_fails_when_track_mismatch(self):
        tool = SpotifyPlayTool()
        raw_res = ActionResult.execution_success(
            action="spotify.play",
            data={"expected_title": "Dude", "query": "dude songs"}
        )

        with patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(False, "VERIFICATION_FAILED", "Unrelated Song")):
            verified_result = tool.verify({"query": "dude songs"}, raw_res)
            assert not verified_result.verified
            assert verified_result.verification_status == VerificationStatus.FAILED.value
            assert not verified_result.is_success

    def test_playback_passes_when_state_matches(self):
        tool = SpotifyPlayTool()
        raw_res = ActionResult.execution_success(
            action="spotify.play",
            data={"expected_title": "Dude", "query": "dude songs"}
        )

        with patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Dude")):
            verified_result = tool.verify({"query": "dude songs"}, raw_res)
            assert verified_result.verified
            assert verified_result.verification_status == VerificationStatus.VERIFIED.value
            assert verified_result.data["playing"] is True
            assert verified_result.data["playing_track"] == "Dude"


# ============================================================================
# Test E: Goal result aggregation uses all required task results
# ============================================================================
class TestGoalResultAggregation:
    """Requirement 16.E: goal result aggregation uses all required task results."""

    def test_build_goal_result_contains_all_milestones(self):
        goal = Goal(
            goal_text="play dude songs",
            plan=[
                {"action": "open_app", "target": "spotify"},
                {"action": "spotify_search", "query": "dude songs"},
                {"action": "spotify_play", "query": "dude songs"},
            ],
            intent="spotify_compound_play",
            requested_query="dude songs",
            status=GoalStatus.COMPLETED
        )
        goal.task_queue = []
        goal.completed_tasks = ["open_app:spotify", "spotify_search:dude songs", "spotify_play:dude songs"]
        goal.execution_results = [
            {"action": "open_app", "success": True, "verified": True, "verification_status": "VERIFIED"},
            {
                "action": "spotify_search",
                "success": True,
                "verified": True,
                "verification_status": "VERIFIED",
                "data": {"query": "dude songs", "selected_result": {"title": "Dude", "uri": "spotify:track:dude123"}}
            },
            {
                "action": "spotify_play",
                "success": True,
                "verified": True,
                "verification_status": "VERIFIED",
                "data": {"playing": True, "playing_track": "Dude"}
            },
        ]

        gr = goal.build_goal_result()
        assert gr.status == "VERIFIED"
        assert gr.intent == "spotify_compound_play"
        assert gr.requested_query == "dude songs"
        assert gr.verification.get("spotify_ready") is True
        assert gr.verification.get("search_verified") is True
        assert gr.verification.get("playback_verified") is True
        assert gr.artifacts.get("selected_track") == {"title": "Dude", "uri": "spotify:track:dude123"}
        assert gr.artifacts.get("playing_track") == "Dude"


# ============================================================================
# Test F: "play dude songs" produces a playback response, not "App opened."
# ============================================================================
class TestDeterministicResponseSelection:
    """Requirement 16.F: "play dude songs" produces a playback response, not "App opened." """

    def test_play_dude_songs_returns_playback_response(self):
        conv_mgr = get_conversation_manager()
        exec_results = [
            {"action": "desktop.open_app", "app": "spotify", "success": True, "verified": True},
            {"action": "spotify.search", "query": "dude songs", "success": True, "verified": True},
            {"action": "spotify.play", "query": "dude songs", "success": True, "verified": True, "data": {"playing_track": "Dude"}},
        ]
        gr = GoalResult(
            goal_id="g1",
            status="VERIFIED",
            intent="spotify_compound_play",
            requested_query="dude songs",
            verification={"spotify_ready": True, "search_verified": True, "playback_verified": True},
            artifacts={"selected_track": {"title": "Dude"}},
        )

        resp = conv_mgr.generate_execution_response(
            "play dude songs",
            exec_results,
            goal_status="COMPLETED",
            goal_result=gr,
        )

        assert "App opened" not in resp
        assert "Spotify opened" not in resp
        assert "Playing" in resp
        assert "Spotify" in resp

    def test_open_spotify_returns_app_opened(self):
        conv_mgr = get_conversation_manager()
        exec_results = [
            {"action": "desktop.open_app", "app": "spotify", "target": "spotify", "success": True, "verified": True},
        ]
        gr = GoalResult(
            goal_id="g2",
            status="VERIFIED",
            intent="open_app",
            artifacts={"target_app": "spotify"},
        )

        resp = conv_mgr.generate_execution_response(
            "open Spotify",
            exec_results,
            goal_status="COMPLETED",
            goal_result=gr,
        )

        assert resp == "Spotify opened."

    def test_play_songs_on_spotify_returns_playback_response(self):
        conv_mgr = get_conversation_manager()
        exec_results = [
            {"action": "desktop.open_app", "app": "spotify", "success": True, "verified": True},
            {"action": "spotify.search", "query": "songs", "success": True, "verified": True},
            {"action": "spotify.play", "query": "songs", "success": True, "verified": True},
        ]
        gr = GoalResult(
            goal_id="g3",
            status="VERIFIED",
            intent="spotify_compound_play",
            requested_query="songs",
            verification={"spotify_ready": True, "search_verified": True, "playback_verified": True},
        )

        resp = conv_mgr.generate_execution_response(
            "play songs on Spotify",
            exec_results,
            goal_status="COMPLETED",
            goal_result=gr,
        )

        assert "Playing" in resp
        assert "Spotify" in resp
        assert "App opened" not in resp


# ============================================================================
# Test G: Failed Spotify verification causes the goal to fail
# ============================================================================
class TestFailedVerificationFailsGoal:
    """Requirement 16.G: failed Spotify verification causes the goal to fail."""

    def test_playback_unverified_causes_goal_failure(self):
        goal = Goal(
            goal_text="play dude songs",
            plan=[],
            intent="spotify_compound_play",
            status=GoalStatus.COMPLETED
        )
        goal.task_queue = []
        goal.completed_tasks = ["open_app:spotify", "spotify_search:dude songs", "spotify_play:dude songs"]
        # Playback verification failed
        goal.execution_results = [
            {"action": "open_app", "success": True, "verified": True},
            {"action": "spotify_search", "success": True, "verified": True},
            {"action": "spotify_play", "success": True, "verified": False, "verification_status": "FAILED"},
        ]

        gr = goal.build_goal_result()
        assert gr.status == "FAILED", f"Goal should have failed due to unverified playback, but got {gr.status}"

    def test_search_unverified_causes_goal_failure(self):
        goal = Goal(
            goal_text="play dude songs",
            plan=[],
            intent="spotify_compound_play",
            status=GoalStatus.COMPLETED
        )
        goal.task_queue = []
        goal.completed_tasks = ["open_app:spotify", "spotify_search:dude songs"]
        goal.execution_results = [
            {"action": "open_app", "success": True, "verified": True},
            {"action": "spotify_search", "success": True, "verified": False, "verification_status": "FAILED"},
        ]

        gr = goal.build_goal_result()
        assert gr.status == "FAILED"


# ============================================================================
# Test H: Canonical Tool Verification Fails Closed When Unverified
# ============================================================================
class TestActivityConsoleSemantics:
    """Requirement 16.H: Verification failure must not report COMPLETED."""

    def test_step_failure_when_verification_fails(self):
        from orchestration.scheduling.scheduler import DeterministicScheduler
        from orchestration.task_graph.task import Task

        scheduler = DeterministicScheduler(max_workers=1)
        try:
            task = Task(task_id="t_verify_fail", goal="play dude songs", tool_name="spotify.play")
            unverified_res = ActionResult(
                success=True,
                action="spotify.play",
                verified=False,
                verification_status=VerificationStatus.FAILED,
                error="Window title did not match expected song",
            )
            with patch.object(
                scheduler.verifier_agent,
                "verify_task",
                return_value=ActionResult(
                    success=True,
                    action="spotify.play",
                    verified=False,
                    verification_status=VerificationStatus.FAILED.value,
                    error="Window title did not match expected song",
                ),
            ):
                final_res = scheduler._verify_assigned_step(task, unverified_res)
                assert final_res.verified is False
        finally:
            scheduler.shutdown(wait=False)


# ============================================================================
# Test I: Selected-track / URI parameters preserved through SpotifyPlayTool
# ============================================================================
class TestArtifactPropagationSearchToPlay:
    """Requirement 16.I: selected-track/URI propagates cleanly to SpotifyPlayTool."""

    def test_selected_track_artifact_propagated_to_play_tool_args(self):
        tool = SpotifyPlayTool()
        with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=12345), \
             patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Dude (From Aavesham)", {"track": "Dude (From Aavesham)"})) as mock_play:
            res = tool.execute({
                "query": "dude songs",
                "uri": "spotify:track:777dude",
                "track_title": "Dude (From Aavesham)",
            })
            assert res.is_success is True
            assert res.data["uri"] == "spotify:track:777dude"
            assert res.data["selected_track"] == "Dude (From Aavesham)"
