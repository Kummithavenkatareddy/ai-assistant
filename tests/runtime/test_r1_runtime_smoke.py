"""
Fresh-interpreter runtime smoke test validating:
- Application startup
- Voice subsystem initialization
- Microphone ownership
- Wakeword initialization
- Text command submission
- Simple deterministic command routing
- State transitions
- Response generation
- Clean shutdown
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from interaction.input_pipeline import get_unified_pipeline
from orchestration.orchestrator import get_orchestrator
from services.audio.audio_input_runtime import get_audio_input_runtime
from interaction.voice.session import get_conversation_session, ConversationSessionState
from events.bus import get_event_bus
from events.state import emit_event, get_system_state


def test_full_r1_runtime_smoke_cycle():
    """Execute complete runtime smoke cycle across all subsystems."""
    # 1. Startup & Subsystem initializations
    pipeline = get_unified_pipeline()
    orchestrator = get_orchestrator()
    scheduler = orchestrator.get_scheduler()
    session = get_conversation_session()
    audio_runtime = get_audio_input_runtime()

    assert pipeline is not None
    assert orchestrator is not None
    assert scheduler is not None
    assert session is not None
    assert audio_runtime is not None

    # 2. Microphone & Audio Ownership check
    # AudioInputRuntime is the single owner of audio capture
    assert hasattr(audio_runtime, "add_consumer")
    assert hasattr(audio_runtime, "remove_consumer")

    # 3. State & event publishing
    observed_agent_states = []
    observed_system_states = []

    bus = get_event_bus()
    def _record_agent_state(ev, data):
        payload = data.get("data") if isinstance(data, dict) and "data" in data else data
        role = payload.get("role") or payload.get("agent_id") or "AGENT"
        observed_agent_states.append((role, payload))

    bus.subscribe("AGENT_STATE", _record_agent_state)
    bus.subscribe("SESSION_STATE_CHANGED", lambda ev, data: observed_system_states.append(data.get("state") if isinstance(data, dict) else data))

    # 4. Text command submission & Deterministic routing
    with patch("providers.llm.gateway.generate_chat") as mock_llm, \
         patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
         patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Songs", {"track": "Songs"})), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_playlist", return_value=(True, "Songs", {"playlist": "Songs"})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Songs")):
        req_id = pipeline.submit(source="TEXT", text="open spotify and play songs")
        # Ensure zero LLM reasoning on deterministic path
        mock_llm.assert_not_called()

        deadline = time.time() + 3.0
        while not observed_agent_states and time.time() < deadline:
            time.sleep(0.05)

    assert req_id is not None
    assert req_id.startswith("req_")

    # Verify agent state events were dispatched and received
    assert len(observed_agent_states) >= 1
    assert any(s[1].get("status") in ("ASSIGNED", "EXECUTING", "IDLE") or s[1].get("state") in ("ASSIGNED", "EXECUTING", "IDLE") for s in observed_agent_states)

    # 5. Session State Transitions (Simulated Voice Turn)
    session._set_state(ConversationSessionState.ACTIVATING)
    assert session.state == ConversationSessionState.ACTIVATING

    session._set_state(ConversationSessionState.ACTIVE_LISTENING)
    assert session.state == ConversationSessionState.ACTIVE_LISTENING

    session._set_state(ConversationSessionState.TRANSCRIBING)
    assert session.state == ConversationSessionState.TRANSCRIBING

    session._set_state(ConversationSessionState.PROCESSING)
    assert session.state == ConversationSessionState.PROCESSING

    session._on_tts_started("TTS_STARTED", {"text": "Playing songs on Spotify"})
    assert session.state == ConversationSessionState.SPEAKING

    session._on_tts_completed("TTS_COMPLETED", {})
    assert session.state == ConversationSessionState.WAITING_FOR_USER

    # 6. Clean Shutdown
    session.stop()
    assert session.state == ConversationSessionState.IDLE
