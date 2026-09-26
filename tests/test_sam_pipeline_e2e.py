"""
End-to-End Verification Test Suite for Sam Windows Agent.

Verifies:
1. Multi-turn voice pipeline: "Hey Sam open Spotify" (prefix stripping + action routing),
   "Now play songs" (transition phrase acceptance in WAITING_FOR_USER), and active session attention acknowledgment.
2. Watchdog & Task Lifecycle: safe transition from PROCESSING to WAITING_FOR_USER upon task completion or timeout.
3. Clean Event Bus: zero duplicate event dispatches across core EventBus and UIEventBus.
4. 5 Canonical External Endpoints: openrouter, gemini, openai, local_1, local_2.
5. 3D Particle Spherical ORB visualizer state-driven rendering and audio reactivity.
"""

import time
import pytest
import numpy as np
from unittest.mock import MagicMock, patch

from core.event_bus import get_event_bus
from ui.events.event_bus import get_ui_event_bus
from core.fast_router import fast_classify_intent
from speech.intentional_speech_gate import get_intentional_speech_gate, SpeechDecision
from voice_runtime.conversation_session import ConversationSession, ConversationSessionState
from config.settings import (
    get_llm_fallback_order,
    get_llm_providers_config,
    get_local_endpoint_1,
    get_local_endpoint_2,
)
from ai.gateway import _get_fallback_queue
from ui.visualizer import SamVisualizerWidget, Particle3D


# ==============================================================================
# 1. Event Bus Unification (Zero Duplicate Delivery)
# ==============================================================================

def test_event_bus_no_duplicate_dispatch():
    """Verifies that publishing an event on core EventBus delivers exactly 1x to UI subscribers."""
    core_bus = get_event_bus()
    ui_bus = get_ui_event_bus()

    received_core = []
    received_ui = []

    def on_core(etype, data):
        received_core.append((etype, data))

    def on_ui(etype, data):
        received_ui.append((etype, data))

    test_ev = "TEST_UNIQUE_DISPATCH_EVENT"
    core_bus.subscribe(test_ev, on_core)
    ui_bus.subscribe(test_ev, on_ui)

    try:
        core_bus.publish(test_ev, {"value": 42})
        assert len(received_core) == 1, f"Expected 1 core event, got {len(received_core)}"
        assert len(received_ui) == 1, f"Expected 1 UI event, got {len(received_ui)}"
    finally:
        core_bus.unsubscribe(test_ev, on_core)
        ui_bus.unsubscribe(test_ev, on_ui)


# ==============================================================================
# 2. Intent Routing & Addressing Prefix Stripping
# ==============================================================================

def test_fast_router_prefix_stripping():
    """Verifies 'hey sam open spotify' strips prefix and resolves to action open_app: spotify."""
    res_raw = fast_classify_intent("hey sam open spotify")
    assert res_raw["classification"] == "ACTION"
    assert res_raw["intent_type"] == "open_app"
    assert res_raw["plan"][0]["target"] == "spotify"

    # Also with comma
    res_comma = fast_classify_intent("Hey Sam, open Spotify")
    assert res_comma["classification"] == "ACTION"
    assert res_comma["intent_type"] == "open_app"

    # Pure attention call remains chat greeting
    res_greet = fast_classify_intent("hey sam")
    assert res_greet["classification"] == "CHAT"


def test_intentional_speech_gate_now_play_songs():
    """Verifies 'Now play songs' is ACCEPTED in WAITING_FOR_USER state."""
    gate = get_intentional_speech_gate()
    res = gate.evaluate(
        transcript="Now play songs",
        conversation_state="WAITING_FOR_USER",
        turn_count=1,
    )
    assert res.accepted
    assert res.decision == SpeechDecision.ACCEPT
    assert res.transcript == "Now play songs"


# ==============================================================================
# 3. Multi-Turn ConversationSession Behavior
# ==============================================================================

class DummySTT:
    def __init__(self, responses):
        self.responses = list(responses)
        self.name = "dummy_stt"

    def transcribe(self, audio):
        if self.responses:
            return self.responses.pop(0)
        return ""


def test_conversation_session_multiturn_flow():
    """
    Verifies multi-turn lifecycle:
    Turn 1: 'Hey Sam, open Spotify' -> stripped to 'open Spotify' -> submitted -> PROCESSING.
    Task finishes -> transitions to WAITING_FOR_USER.
    Turn 2: 'Now play songs' -> accepted in WAITING_FOR_USER -> submitted.
    """
    submitted_commands = []

    def mock_sink(text, meta):
        submitted_commands.append((text, meta))
        return "req-test"

    dummy_stt = DummySTT([
        "Hey Sam, open Spotify",
        "Now play songs",
    ])
    stt_router = MagicMock()
    stt_router.get_provider.return_value = dummy_stt

    session = ConversationSession(
        inactivity_timeout_seconds=5.0,
        stt_router=stt_router,
        agent_input_sink=mock_sink,
    )
    session._wake_response_enabled = False
    session.turn_manager.min_silence_ms = 40
    session.activate()

    assert session.state == ConversationSessionState.ACTIVE_LISTENING

    speech_chunk = np.ones(1280, dtype=np.float32) * 0.15
    silence_chunk = np.zeros(1280, dtype=np.float32)

    # Simulate Turn 1: "Hey Sam, open Spotify"
    session.on_audio_frame(speech_chunk, 0.15)
    time.sleep(0.05)
    session.on_audio_frame(silence_chunk, 0.0)
    t_end1 = time.time() + 2.0
    while time.time() < t_end1 and len(submitted_commands) < 1:
        time.sleep(0.05)

    assert len(submitted_commands) == 1
    assert submitted_commands[0][0] == "open Spotify"
    assert session.state == ConversationSessionState.PROCESSING

    # Simulate task completion event
    session._on_task_finished("TASK_COMPLETED", {"task_id": "req-test"})
    assert session.state == ConversationSessionState.WAITING_FOR_USER

    # Simulate Turn 2: "Now play songs" without saying wake word again
    session.on_audio_frame(speech_chunk, 0.15)
    time.sleep(0.05)
    session.on_audio_frame(silence_chunk, 0.0)
    t_end2 = time.time() + 2.0
    while time.time() < t_end2 and len(submitted_commands) < 2:
        time.sleep(0.05)

    assert len(submitted_commands) == 2
    assert submitted_commands[1][0] in ("Now play songs", "play songs")
    assert session.state == ConversationSessionState.PROCESSING

    session.stop()
    assert session.state == ConversationSessionState.IDLE


def test_conversation_session_watchdog_timeout():
    """Verifies that the 15-second watchdog safely recovers stuck PROCESSING states."""
    session = ConversationSession(inactivity_timeout_seconds=5.0)
    session._set_state(ConversationSessionState.PROCESSING)
    assert session.state == ConversationSessionState.PROCESSING

    # Manually trigger watchdog timeout
    session._on_processing_watchdog_timeout()
    assert session.state == ConversationSessionState.WAITING_FOR_USER
    session.stop()


# ==============================================================================
# 4. 5 Canonical External Endpoints & Gateway Fallback
# ==============================================================================

def test_canonical_5_providers_configuration():
    """Verifies exactly 5 external endpoints and fallback order."""
    fb_order = get_llm_fallback_order()
    expected_order = ["openrouter", "gemini", "openai", "local_1", "local_2"]
    assert fb_order == expected_order

    providers_cfg = get_llm_providers_config()
    for prov in ("openrouter", "gemini", "openai", "local_1", "local_2"):
        assert prov in providers_cfg
        assert providers_cfg[prov]["enabled"] is True
        assert "endpoint" in providers_cfg[prov]
        assert "model" in providers_cfg[prov]

    # Verify external URLs
    assert get_local_endpoint_1().startswith("http")
    assert get_local_endpoint_2().startswith("http")


def test_gateway_fallback_queue():
    """Verifies gateway fallback queue construction respects the 5 providers."""
    with patch.dict("os.environ", {
        "OPENROUTER_API_KEY": "test-key-or",
        "GEMINI_API_KEY": "test-key-gem",
        "OPENAI_API_KEY": "test-key-oai",
    }):
        queue = _get_fallback_queue()
        assert "openrouter" in queue
        assert "gemini" in queue
        assert "openai" in queue
        assert "local_1" in queue
        assert "local_2" in queue


# ==============================================================================
# 5. 3D Particle Spherical ORB Widget
# ==============================================================================

def test_sam_visualizer_orb_states_and_reactivity():
    """Verifies that SamVisualizerWidget initializes 3D particles and updates state smoothly."""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])

    widget = SamVisualizerWidget()
    assert len(widget._particles) == 136
    assert len(widget._edges) > 50

    # Test state normalization
    widget.set_state("ACTIVE_LISTENING")
    assert widget.state == "LISTENING"

    widget.set_state("PROCESSING")
    assert widget.state == "THINKING"

    widget.set_state("TASK_STARTED")
    assert widget.state == "EXECUTING"

    widget.set_state("SPEAKING")
    assert widget.state == "SPEAKING"

    widget.set_state("SUCCESS")
    assert widget.state == "DONE"

    widget.set_state("ERROR")
    assert widget.state == "ERROR"

    widget.set_state("IDLE")
    assert widget.state == "IDLE"

    # Test amplitude smoothing
    widget.set_amplitude(0.8)
    assert widget._target_amplitude > 0.0
    widget._on_tick()
    assert widget._amplitude > 0.0

    widget._timer.stop()
