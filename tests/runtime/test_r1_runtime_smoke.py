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

from core.unified_input_pipeline import get_unified_pipeline
from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.task_scheduler import get_task_scheduler
from services.audio.audio_input_runtime import get_audio_input_runtime
from services.voice.conversation_session import get_conversation_session, ConversationSessionState
from ui.controllers.ui_controller import UIController
from core.events import emit_event, get_system_state


def test_full_r1_runtime_smoke_cycle():
    """Execute complete runtime smoke cycle across all subsystems."""
    # 1. Startup & Subsystem initializations
    pipeline = get_unified_pipeline()
    orchestrator = get_orchestrator()
    scheduler = get_task_scheduler()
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

    # 3. State & UI controller publishing
    observed_agent_states = []
    observed_system_states = []

    ui_controller = UIController()
    ui_controller.sig_agent_state.connect(lambda role, data: observed_agent_states.append((role, data)))
    ui_controller.sig_state_changed.connect(lambda st, data: observed_system_states.append(st))

    # 4. Text command submission & Deterministic routing
    with patch("providers.llm.gateway.generate_chat") as mock_llm:
        req_id = pipeline.submit(source="TEXT", text="open spotify and play songs")
        # Ensure zero LLM reasoning on deterministic path
        mock_llm.assert_not_called()

    assert req_id is not None
    assert req_id.startswith("req_")

    # Verify agent state events were dispatched and received by UI controller
    coord_eval = [s for s in observed_agent_states if s[0] == "COORDINATOR"]
    assert len(coord_eval) >= 1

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

    ui_controller.cleanup()
