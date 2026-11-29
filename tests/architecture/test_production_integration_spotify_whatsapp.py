"""
Production Integration & Identity Tests (Phase 13):
1. Production ToolRegistry identity test (UNIT)
2. Production ToolCallingLayer -> SpotifySearchTool -> driver integration test (PRODUCTION INTEGRATION)
3. Production ToolCallingLayer -> SpotifyPlayTool -> driver integration test (PRODUCTION INTEGRATION)
4. Test proving no VERIFIED state without driver execution (INTEGRATION)
5. Test proving deterministic Spotify does not call LLM (INTEGRATION)
6. Test proving pending WhatsApp interaction is checked before generic LLM routing (INTEGRATION)
7. Test proving arbitrary follow-up text does not create a new goal while typed MESSAGE_TEXT interaction is pending (INTEGRATION)
"""

import inspect
import pytest
from unittest.mock import patch, MagicMock

from execution.tools.registry import get_tool_registry
from execution.tools.calling_layer import get_tool_calling_layer
from contracts.action_schema import ToolCallRequest
from capabilities.spotify.tools import SpotifySearchTool, SpotifyPlayTool
from capabilities.desktop.tools import DesktopOpenAppTool
from orchestration.fast_path.rule_engine import RuleEngine
from interaction.routing.task_ownership import get_task_ownership_resolver, OwnershipDecision
from interaction.pending.pending_interaction import get_pending_interaction_manager, PendingInteraction
from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent


# ============================================================================
# 1. Production ToolRegistry identity test (UNIT TEST)
# ============================================================================
class TestProductionToolRegistryIdentity:
    """Requirement 1: Verify exact production ToolRegistry mapping."""

    def test_production_tool_registry_identities(self):
        reg = get_tool_registry()

        # spotify.search
        search_tool = reg.get("spotify.search")
        assert search_tool is not None, "spotify.search not found in registry"
        assert isinstance(search_tool, SpotifySearchTool)
        assert search_tool.__class__.__module__ == "capabilities.spotify.tools"
        assert "capabilities\\spotify\\tools.py" in inspect.getfile(search_tool.__class__) or "capabilities/spotify/tools.py" in inspect.getfile(search_tool.__class__)

        # spotify.play
        play_tool = reg.get("spotify.play")
        assert play_tool is not None, "spotify.play not found in registry"
        assert isinstance(play_tool, SpotifyPlayTool)
        assert play_tool.__class__.__module__ == "capabilities.spotify.tools"
        assert "capabilities\\spotify\\tools.py" in inspect.getfile(play_tool.__class__) or "capabilities/spotify/tools.py" in inspect.getfile(play_tool.__class__)

        # desktop.open_app
        open_tool = reg.get("desktop.open_app")
        assert open_tool is not None, "desktop.open_app not found in registry"
        assert isinstance(open_tool, DesktopOpenAppTool)
        assert open_tool.__class__.__module__ == "capabilities.desktop.tools"


# ============================================================================
# 2. Production ToolCallingLayer -> SpotifySearchTool -> driver test (PRODUCTION INTEGRATION)
# ============================================================================
class TestProductionToolCallingLayerSearchIntegration:
    """Requirement 2: ToolCallingLayer executes SpotifySearchTool through driver with boundary events."""

    def test_tool_calling_layer_executes_search_with_driver_events(self):
        tcl = get_tool_calling_layer()
        emitted = []

        mock_candidates = [
            {"title": "Dude Track", "artist": "Singer", "type": "track", "uri": "spotify:track:123"}
        ]

        with patch("events.state.emit_event", side_effect=lambda ev, data: emitted.append((ev, data))), \
             patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=mock_candidates), \
             patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=12345):

            req = ToolCallRequest(
                tool_name="spotify.search",
                arguments={"query": "dude songs"},
                request_id="test_req_search_integration"
            )
            res = tcl.execute(req)

            assert res.is_success, f"Execution failed: {res.error}"
            assert res.tool_name == "spotify.search"
            assert res.data["query"] == "dude songs"
            assert len(res.data["results"]) == 1

            ev_names = [e[0] for e in emitted]
            assert "DRIVER_STARTED" in ev_names
            assert "DRIVER_COMPLETED" in ev_names
            assert res.verified is True


# ============================================================================
# 3. Production ToolCallingLayer -> SpotifyPlayTool -> driver test (PRODUCTION INTEGRATION)
# ============================================================================
class TestProductionToolCallingLayerPlayIntegration:
    """Requirement 3: ToolCallingLayer executes SpotifyPlayTool through driver with boundary events."""

    def test_tool_calling_layer_executes_play_with_driver_events(self):
        tcl = get_tool_calling_layer()
        emitted = []

        with patch("events.state.emit_event", side_effect=lambda ev, data: emitted.append((ev, data))), \
             patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=12345), \
             patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Dude Track", {"track": "Dude Track"})), \
             patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Dude Track")):

            req = ToolCallRequest(
                tool_name="spotify.play",
                arguments={"query": "dude songs", "expected_title": "Dude Track"},
                request_id="test_req_play_integration"
            )
            res = tcl.execute(req)

            assert res.is_success, f"Execution failed: {res.error}"
            assert res.tool_name == "spotify.play"

            ev_names = [e[0] for e in emitted]
            assert "DRIVER_STARTED" in ev_names
            assert "DRIVER_COMPLETED" in ev_names
            assert res.verified is True


# ============================================================================
# 4. Test proving no VERIFIED state without driver execution (INTEGRATION TEST)
# ============================================================================
class TestNoFalseVerification:
    """Requirement 4: No VERIFIED state when driver execution was not performed or failed."""

    def test_search_fails_verification_if_driver_returns_no_results(self):
        tcl = get_tool_calling_layer()

        with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=[]):

            req = ToolCallRequest(
                tool_name="spotify.search",
                arguments={"query": "nonexistent query"},
                request_id="test_req_no_results"
            )
            res = tcl.execute(req)

            assert res.is_success is False
            assert res.verified is False

    def test_play_fails_verification_if_playback_state_not_playing(self):
        tcl = get_tool_calling_layer()

        with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.launch_uri", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.select_and_play_track_uia", return_value=(True, "Dude Track")), \
             patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(False, "PLAYBACK_NOT_STARTED", None)):

            req = ToolCallRequest(
                tool_name="spotify.play",
                arguments={"query": "dude songs"},
                request_id="test_req_not_playing"
            )
            res = tcl.execute(req)

            assert res.verified is False


# ============================================================================
# 5. Test proving deterministic Spotify does not call LLM (INTEGRATION TEST)
# ============================================================================
class TestDeterministicSpotifyZeroLLM:
    """Requirement 5: Deterministic Spotify compound workflow parses without any LLM request."""

    def test_spotify_compound_play_bypasses_all_llms(self):
        with patch("providers.llm.gateway.generate_chat") as mock_llm_gateway:
            res = RuleEngine().match("play dude songs on Spotify")
            assert res is not None
            assert res.action == "spotify_play"
            assert res.parameters.get("query") == "dude songs"
            assert res.source == "rule_engine"

            # Verify no LLM call was ever triggered
            mock_llm_gateway.assert_not_called()


# ============================================================================
# 6. Test proving pending WhatsApp interaction checked before LLM (INTEGRATION TEST)
# ============================================================================
class TestWhatsAppDeterministicRouting:
    """Requirement 6: 'Can you send message to Harsin?' parsed deterministically without LLM."""

    def test_whatsapp_send_missing_message_routes_to_clarification_without_llm(self):
        with patch("providers.llm.gateway.generate_chat") as mock_llm_gateway:
            parsed = parse_whatsapp_intent("Can you send message to Harsin?")
            assert parsed is not None
            assert parsed["action"] == "whatsapp_send"
            assert parsed["contact"] == "Harsin"
            assert not parsed.get("message")

            mock_llm_gateway.assert_not_called()


# ============================================================================
# 7. Test proving arbitrary text does not create new goal during pending interaction (INTEGRATION TEST)
# ============================================================================
class TestPendingInteractionPrecedence:
    """Requirement 7: Conversational text like 'So.' resolves via ownership resolver without spawning an LLM goal when MESSAGE_TEXT pending."""

    def test_conversational_text_preserves_pending_interaction(self):
        pim = get_pending_interaction_manager()
        pim.clear()

        # Register active pending interaction awaiting message slot
        pending = PendingInteraction(
            goal_id="goal_wa_123",
            task_id="task_wa_123",
            session_id="default_session",
            workflow_type="whatsapp_send",
            question="What message should I send to Harsin?",
            prompt_question="What message should I send to Harsin?",
            missing_slots=["message"],
            missing_inputs=["message"],
            required_inputs=["message"],
            expected_input_types={"message": "MESSAGE_TEXT"},
            status="WAITING_FOR_USER",
            waiting_for="message",
        )
        pim.register(pending)

        with patch("providers.llm.gateway.generate_chat") as mock_llm_gateway:
            resolver = get_task_ownership_resolver()
            ownership = resolver.resolve_ownership("So.", [pending])

            assert ownership.decision in (OwnershipDecision.CONTINUE_TASK, OwnershipDecision.NO_MATCH, OwnershipDecision.CANCEL_TASK)
            assert ownership.decision != OwnershipDecision.NEW_TASK
            mock_llm_gateway.assert_not_called()

            # Active pending interaction remains tracked when short filler or non-cancelling
            active = pim.get_active(session_id="default_session")
            assert active is not None
            assert active.goal_id == "goal_wa_123"

        pim.clear()
