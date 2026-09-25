"""
Regression tests for Spotify playback routing & confirmation fixes, and Hey Sam wake word detection.
"""

import pytest
import numpy as np

from core.fast_router import fast_classify_intent
from brain.rule_engine import RuleEngine
from core.coordinator.router import FastRouter, RoutingDecision
from tools.adapters.spotify import SpotifyPlayTool
from tools.adapters.whatsapp import WhatsAppSendMessageTool
from tools.adapters.files import FileDeleteTool
from tools.contracts.schemas import PermissionLevel
from wakeword.engine import is_hey_sam_match, is_confirmed_wake_phrase


class TestSpotifyRoutingAndSafety:
    """Verifies that direct and compound Spotify commands route immediately without requiring confirmation."""

    @pytest.mark.parametrize("phrase, expected_query", [
        ("play yeshanagula", "yeshanagula"),
        ("play nee gundelona", "nee gundelona"),
        ("open spotify and play yeshanagula", "yeshanagula"),
        ("open spotify and play nee gundelona", "nee gundelona"),
        ("play yeshanagula on spotify", "yeshanagula"),
        ("play songs by arjit singh", "arjit singh"),
        ("play the song despacito", "despacito"),
        ("listen to yeshanagula", "yeshanagula"),
    ])
    def test_fast_router_spotify_playback(self, phrase: str, expected_query: str):
        res = fast_classify_intent(phrase)
        assert res["classification"] == "ACTION"
        assert res["intent_type"] == "spotify_compound_play"
        assert "spotify" in res["required_resources"]
        assert len(res["plan"]) == 3
        assert res["plan"][0]["action"] == "open_app"
        assert res["plan"][1]["action"] == "spotify_search"
        assert res["plan"][2]["action"] == "spotify_play"
        assert res["plan"][1]["query"].lower() == expected_query.lower()
        assert res["plan"][2]["query"].lower() == expected_query.lower()

    @pytest.mark.parametrize("phrase, expected_query", [
        ("play yeshanagula", "yeshanagula"),
        ("play nee gundelona", "nee gundelona"),
        ("open spotify and play yeshanagula", "yeshanagula"),
        ("play yeshanagula on spotify", "yeshanagula"),
    ])
    def test_rule_engine_spotify_playback(self, phrase: str, expected_query: str):
        rule_engine = RuleEngine()
        res = rule_engine.match(phrase)
        assert res is not None
        assert res.action == "spotify_play"
        assert res.parameters.get("query", "").lower() == expected_query.lower()

    @pytest.mark.parametrize("phrase, expected_query", [
        ("play yeshanagula", "yeshanagula"),
        ("play nee gundelona", "nee gundelona"),
        ("open spotify and play yeshanagula", "yeshanagula"),
        ("play yeshanagula on spotify", "yeshanagula"),
    ])
    def test_coordinator_router_spotify_fast_action(self, phrase: str, expected_query: str):
        router = FastRouter()
        decision = router.route(phrase)
        assert decision == RoutingDecision.FAST_ACTION

        task_info = router.create_fast_task(phrase)
        assert task_info is not None
        assert task_info["tool_name"] == "spotify.play"
        assert task_info["tool_args"].get("query", "").lower() == expected_query.lower()

    def test_spotify_tool_permission_level_is_safe(self):
        tool = SpotifyPlayTool()
        assert tool.permission_level == PermissionLevel.SAFE_WRITE
        assert tool.permission_level != PermissionLevel.CONFIRMATION_REQUIRED

    def test_destructive_actions_retain_confirmation_required(self):
        wa_tool = WhatsAppSendMessageTool()
        assert wa_tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED

        file_del = FileDeleteTool()
        assert file_del.permission_level == PermissionLevel.CONFIRMATION_REQUIRED


class TestWakeWordDetectionAndPhonetics:
    """Verifies strict 'hey sam' wake phrase gating with acoustic/phonetic resilience."""

    @pytest.mark.parametrize("valid_phrase", [
        "hey sam",
        "hey, sam",
        "hey sam.",
        "heysam",
        "hay sam",
        "hi sam",
        "ay sam",
        "hey sem",
        "hey sammy",
        "hey sam play yeshanagula",
        "hey sam what time is it",
    ])
    def test_hey_sam_matching_positive(self, valid_phrase: str):
        assert is_hey_sam_match(valid_phrase) is True

    @pytest.mark.parametrize("invalid_phrase", [
        "sam",
        "hey",
        "play yeshanagula",
        "open spotify",
        "hello samantha",
        "what is the weather",
        "",
        "   ",
        "someone called sam",
        "the team",
    ])
    def test_hey_sam_matching_negative(self, invalid_phrase: str):
        assert is_hey_sam_match(invalid_phrase) is False

    def test_confirmed_wake_phrase_exact(self):
        assert is_confirmed_wake_phrase("hey sam") is True
        assert is_confirmed_wake_phrase("Hey Sam") is True
        assert is_confirmed_wake_phrase("  hey   sam  ") is True
        assert is_confirmed_wake_phrase("sam") is False
        assert is_confirmed_wake_phrase("play music") is False
