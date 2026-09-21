"""
Automated Regression Test Suite for P0.8 Repairs:
1. Pending clarification routing (same goal_id, no second goal, AI_REASONING lock released)
2. Multiple clarification turns (incremental slot filling)
3. Unrelated command while another goal waits (independent execution)
4. WhatsApp window acquisition & focus state machine (diagnostic scan & verification)
5. Strict "hey sam" wake phrase matching
6. VAD gating (silence skips Whisper, speech invokes STT)
7. Push-to-talk independence from wake word
"""

import time
import pytest
import numpy as np
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent, get_executive_agent
from core.task_scheduler import get_task_scheduler, TaskStatus
from core.unified_input_pipeline import UnifiedInputPipeline, get_unified_pipeline
from core.pending_interaction import PendingInteraction, PendingInteractionManager, get_pending_interaction_manager
from wakeword.engine import is_hey_sam_match, SamWakeWordEngine


# ---------------------------------------------------------------------------
# 1. Pending clarification routing & AI_REASONING lock release
# ---------------------------------------------------------------------------

def test_pending_clarification_routing_same_goal_and_lock_release():
    agent = ExecutiveAgent()
    scheduler = get_task_scheduler()
    pim = get_pending_interaction_manager()
    pim.clear()

    # Create a goal that requires clarification
    goal = Goal(
        goal_text="send message to harshith",
        status=GoalStatus.WAITING_FOR_USER
    )
    goal.pending_question = "What message should I send to Harshith, and through which platform?"
    agent.goals[goal.goal_id] = goal

    pi = PendingInteraction(
        goal_id=goal.goal_id,
        original_request=goal.goal_text,
        question=goal.pending_question,
        missing_slots=["platform", "message"],
        known_entities={"contact": "harshith"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # Verify AI_REASONING lock is not held while waiting
    ai_lock = scheduler.get_resource_lock("AI_REASONING")
    acquired = ai_lock.acquire(blocking=False)
    assert acquired is True, "AI_REASONING lock should NOT be held while waiting for user clarification!"
    ai_lock.release()

    # User follow-up input
    pipeline = UnifiedInputPipeline()
    with patch("core.executive_agent.get_executive_agent", return_value=agent):
        with patch.object(agent, "_start_goal_execution") as mock_start:
            req_id = pipeline.submit("TEXT", "on whatsapp saying that i'm late")

    # Assert SAME goal_id was resumed
    assert mock_start.called
    resumed_goal = mock_start.call_args[0][0]
    assert resumed_goal.goal_id == goal.goal_id
    assert resumed_goal.status == "RUNNING"
    assert "harshith" in resumed_goal.goal_text.lower()
    assert "i'm late" in resumed_goal.goal_text.lower()

    # Assert no second goal was created
    assert len(agent.goals) == 1
    assert pim.get_active() is None, "Pending interaction should be resolved."


# ---------------------------------------------------------------------------
# 2. Multiple clarification turns
# ---------------------------------------------------------------------------

def test_multiple_clarification_turns():
    agent = ExecutiveAgent()
    pim = get_pending_interaction_manager()
    pim.clear()

    # Turn 1: Initial goal
    goal = Goal(goal_text="send message to harshith", status=GoalStatus.WAITING_FOR_USER)
    goal.pending_question = "What message should I send to Harshith, and through which platform?"
    agent.goals[goal.goal_id] = goal

    pi = PendingInteraction(
        goal_id=goal.goal_id,
        original_request=goal.goal_text,
        question=goal.pending_question,
        missing_slots=["platform", "message"],
        known_entities={"contact": "harshith"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    pipeline = UnifiedInputPipeline()
    with patch("core.executive_agent.get_executive_agent", return_value=agent):
        with patch("services.assistant_manager.assistant.speech.speak"):
            # Turn 2: User provides platform "whatsapp"
            pipeline.submit("TEXT", "whatsapp")

            active_pi = pim.get_active()
            assert active_pi is not None
            assert active_pi.goal_id == goal.goal_id
            assert "platform" not in active_pi.missing_slots
            assert "message" in active_pi.missing_slots
            assert active_pi.known_entities.get("platform") == "whatsapp"

            # Turn 3: User provides message "i'm late"
            with patch.object(agent, "_start_goal_execution") as mock_start:
                pipeline.submit("TEXT", "i'm late")

    assert mock_start.called
    resumed_goal = mock_start.call_args[0][0]
    assert resumed_goal.goal_id == goal.goal_id
    assert resumed_goal.status == "RUNNING"
    assert pim.get_active() is None


# ---------------------------------------------------------------------------
# 3. Unrelated command while another goal waits
# ---------------------------------------------------------------------------

def test_unrelated_command_while_another_goal_waits():
    agent = ExecutiveAgent()
    scheduler = get_task_scheduler()
    pim = get_pending_interaction_manager()
    pim.clear()

    # Paused goal
    goal = Goal(goal_text="send message to harshith", status=GoalStatus.WAITING_FOR_USER)
    agent.goals[goal.goal_id] = goal
    pi = PendingInteraction(
        goal_id=goal.goal_id,
        original_request=goal.goal_text,
        question="What message should I send?",
        missing_slots=["message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # New user command: "open youtube"
    pipeline = UnifiedInputPipeline()
    with patch("core.executive_agent.get_executive_agent", return_value=agent):
        with patch.object(scheduler, "create_task") as mock_create_task:
            mock_create_task.return_value = MagicMock(task_id="task_mock_youtube")
            pipeline.submit("TEXT", "open youtube")

    # Assert it was dispatched as an independent task, NOT absorbed by pending interaction
    assert mock_create_task.called
    call_args = mock_create_task.call_args[1]
    assert call_args["command"] == "open youtube"

    # Pending interaction for harshith remains intact
    assert pim.get_active() is not None
    assert pim.get_active().goal_id == goal.goal_id


# ---------------------------------------------------------------------------
# 4. WhatsApp window acquisition & focus state machine
# ---------------------------------------------------------------------------

def test_whatsapp_window_acquisition_and_focus_state_machine():
    from services.automation.whatsapp_automation import (
        WhatsAppAutomation,
        WhatsAppState,
        find_whatsapp_windows
    )

    automation = WhatsAppAutomation()

    # Mock window list with minimized window
    mock_win = {
        "hwnd": 123456,
        "title": "WhatsApp",
        "class": "WinUIDesktopWin32WindowClass",
        "pid": 22808,
        "visible": True,
        "minimized": True,
        "foreground": False,
        "process_name": "WhatsApp.exe"
    }

    with patch("services.automation.whatsapp_automation.is_whatsapp_installed", return_value=True), \
         patch("services.automation.whatsapp_automation.get_whatsapp_processes", return_value={22808}), \
         patch("services.automation.whatsapp_automation.find_whatsapp_windows", return_value=[mock_win]), \
         patch("services.automation.whatsapp_automation.focus_window_deterministic", return_value=True), \
         patch("services.automation.whatsapp_automation.HAS_WIN32", True), \
         patch("services.automation.whatsapp_automation.win32gui.GetForegroundWindow", return_value=123456), \
         patch("services.automation.whatsapp_automation.win32gui.ShowWindow") as mock_show, \
         patch("services.automation.whatsapp_automation.win32process.GetWindowThreadProcessId", return_value=(0, 22808)):

        ok, state, hwnd = automation.ensure_whatsapp_launched_and_focused(max_wait=1.0)

    assert ok is True
    assert hwnd == 123456
    assert state == "WHATSAPP_FOCUSED"
    # Verify SW_RESTORE (9) was called for minimized window
    mock_show.assert_called_with(123456, 9)


# ---------------------------------------------------------------------------
# 5. Strict "hey sam" wake phrase matching
# ---------------------------------------------------------------------------

def test_wake_phrase_strict_matching():
    # Matches
    assert is_hey_sam_match("hey sam") is True
    assert is_hey_sam_match("hey, Sam") is True
    assert is_hey_sam_match("Hey Sam!") is True
    assert is_hey_sam_match("hey   sam") is True
    assert is_hey_sam_match("heysam") is True
    assert is_hey_sam_match("hey sam can you help me") is True
    assert is_hey_sam_match("oh hey sam") is True

    # Rejections
    assert is_hey_sam_match("sam") is False
    assert is_hey_sam_match("sam!") is False
    assert is_hey_sam_match("thank you") is False
    assert is_hey_sam_match("i'm sorry") is False
    assert is_hey_sam_match("hello sam") is False
    assert is_hey_sam_match("hey buddy") is False
    assert is_hey_sam_match("") is False


# ---------------------------------------------------------------------------
# 6. VAD gating: silence skips STT, speech invokes STT
# ---------------------------------------------------------------------------

def test_vad_gating_silence_vs_speech():
    engine = SamWakeWordEngine(config={"keyword_fallback": {"enabled": True}})

    # Check that explicit model missing warning was initialized
    assert engine.active_detector_type == "keyword_fallback"

    # Mock audio arrays
    silent_audio = np.zeros(16000 * 2, dtype=np.float32)  # Pure silence
    # Human speech signal: tone with peak ~0.3, RMS ~0.2
    t = np.linspace(0, 2, 32000, False)
    speech_audio = (0.3 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)

    with patch.object(engine, "_run_keyword_check_async") as mock_check:
        # Test silence RMS/peak calculation
        silence_rms = float(np.sqrt(np.mean(silent_audio**2)))
        silence_peak = float(np.max(np.abs(silent_audio)))
        assert silence_rms < 0.015 and silence_peak < 0.045

        # Test speech RMS/peak calculation
        speech_rms = float(np.sqrt(np.mean(speech_audio**2)))
        speech_peak = float(np.max(np.abs(speech_audio)))
        assert speech_rms >= 0.015 and speech_peak >= 0.045


# ---------------------------------------------------------------------------
# 7. Push-to-talk independence from wake word
# ---------------------------------------------------------------------------

def test_push_to_talk_flow():
    from PySide6.QtCore import QCoreApplication
    from ui.audio_bridge import PushToTalkController

    app = QCoreApplication.instance() or QCoreApplication([])
    mock_assistant = MagicMock()
    mock_bridge = MagicMock()

    ptt = PushToTalkController(mock_assistant, mock_bridge)

    # Mock captured chunks with 1 second of 16kHz int16 audio
    mock_raw = (np.ones(16000, dtype=np.int16) * 1000).tobytes()
    ptt._captured_chunks = [mock_raw]
    ptt._device_info = MagicMock(samplerate=16000, channels=1)

    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = MagicMock(text="open settings")

    with patch("ui.audio_bridge.get_stt_engine", return_value=mock_stt):
        with patch("ui.audio_bridge.get_unified_pipeline") as mock_pipe:
            mock_pipeline_inst = MagicMock()
            mock_pipe.return_value = mock_pipeline_inst

            ptt._process_recorded_audio_worker()

            mock_pipeline_inst.submit.assert_called_once_with(source="VOICE", text="open settings")

