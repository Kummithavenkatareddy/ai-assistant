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
from execution.tools.request import ToolCallRequest
from execution.adapters.spotify import SpotifySearchTool, SpotifyPlayTool
from execution.adapters.desktop import DesktopOpenAppTool
from core.fast_router import fast_classify_intent
from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction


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
        assert search_tool.__class__.__module__ == "execution.adapters.spotify"
        assert "execution\\adapters\\spotify.py" in inspect.getfile(search_tool.__class__) or "execution/adapters/spotify.py" in inspect.getfile(search_tool.__class__)

        # spotify.play
        play_tool = reg.get("spotify.play")
        assert play_tool is not None, "spotify.play not found in registry"
        assert isinstance(play_tool, SpotifyPlayTool)
        assert play_tool.__class__.__module__ == "execution.adapters.spotify"
        assert "execution\\adapters\\spotify.py" in inspect.getfile(play_tool.__class__) or "execution/adapters/spotify.py" in inspect.getfile(play_tool.__class__)

        # desktop.open_app
        open_tool = reg.get("desktop.open_app")
        assert open_tool is not None, "desktop.open_app not found in registry"
        assert isinstance(open_tool, DesktopOpenAppTool)
        assert open_tool.__class__.__module__ == "execution.adapters.desktop"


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

        with patch("core.events.emit_event", side_effect=lambda ev, data: emitted.append((ev, data))), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.search_candidates", return_value=mock_candidates), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=12345):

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

        with patch("core.events.emit_event", side_effect=lambda ev, data: emitted.append((ev, data))), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.launch_uri", return_value=True), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.select_and_play_track_uia", return_value=(True, "Dude Track")), \
             patch("execution.adapters.spotify.verify_spotify_playback", return_value=(True, "VERIFIED", "Dude Track")):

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

        with patch("execution.drivers.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.search_candidates", return_value=[]):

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

        with patch("execution.drivers.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.launch_uri", return_value=True), \
             patch("execution.drivers.spotify.driver.SpotifyDriver.select_and_play_track_uia", return_value=(True, "Dude Track")), \
             patch("execution.adapters.spotify.verify_spotify_playback", return_value=(False, "PLAYBACK_NOT_STARTED", None)):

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
    """Requirement 5: Deterministic Spotify compound workflow executes without any LLM request."""

    def test_spotify_compound_play_bypasses_all_llms(self):
        with patch("providers.llm.gateway.generate_chat") as mock_llm_gateway:
            res = fast_classify_intent("play dude songs on Spotify")
            assert res["classification"] == "ACTION"
            assert res["intent_type"] == "spotify_compound_play"
            assert len(res["plan"]) == 3
            assert [step["action"] for step in res["plan"]] == ["open_app", "spotify_search", "spotify_play"]

            orchestrator = get_orchestrator()
            decision = orchestrator.process_turn(
                text="play dude songs on Spotify",
                source="VOICE",
                request_id="test_req_zero_llm"
            )

            assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
            assert decision.delegate == "TaskScheduler"
            assert decision.intent_type == "spotify_compound_play"

            # Verify no LLM call was ever triggered
            mock_llm_gateway.assert_not_called()


# ============================================================================
# 6. Test proving pending WhatsApp interaction checked before LLM (INTEGRATION TEST)
# ============================================================================
class TestWhatsAppDeterministicRouting:
    """Requirement 6: 'Can you send message to Harsin?' routed deterministically without LLM."""

    def test_whatsapp_send_missing_message_routes_to_clarification_without_llm(self):
        with patch("providers.llm.gateway.generate_chat") as mock_llm_gateway:
            res = fast_classify_intent("Can you send message to Harsin?")
            assert res["classification"] == "ACTION"
            assert res["intent_type"] == "clarification_needed"
            assert res["missing_slots"] == ["message"]
            assert res["known_entities"]["contact"] == "Harsin"

            orchestrator = get_orchestrator()
            decision = orchestrator.process_turn(
                text="Can you send message to Harsin?",
                source="VOICE",
                request_id="test_req_wa_routing"
            )

            assert decision.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
            assert decision.intent_type == "clarification_needed"
            assert "Harsin" in decision.deterministic_response

            mock_llm_gateway.assert_not_called()


# ============================================================================
# 7. Test proving arbitrary text does not create new goal during pending interaction (INTEGRATION TEST)
# ============================================================================
class TestPendingInteractionPrecedence:
    """Requirement 7: Conversational text like 'So.' does NOT spawn an LLM goal when MESSAGE_TEXT pending."""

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
        )
        pim.register(pending)

        with patch("providers.llm.gateway.generate_chat") as mock_llm_gateway:
            orchestrator = get_orchestrator()
            decision = orchestrator.process_turn(
                text="So.",
                source="VOICE",
                request_id="test_req_so_filler",
                metadata={"session_id": "default_session"}
            )

            # Precedence rule: conversational filler does NOT create NEW_TASK
            assert decision.decision_type in (OrchestrationDecisionType.CLARIFICATION_REQUIRED, OrchestrationDecisionType.NO_ACTION)
            assert decision.decision_type != OrchestrationDecisionType.NEW_TASK
            mock_llm_gateway.assert_not_called()

            # Active pending interaction must remain active
            active = pim.get_active(session_id="default_session")
            assert active is not None
            assert active.goal_id == "goal_wa_123"

        pim.clear()
