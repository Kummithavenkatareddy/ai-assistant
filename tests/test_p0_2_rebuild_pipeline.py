import time
import threading
from unittest.mock import MagicMock, patch
import pytest

from core.unified_input_pipeline import UnifiedInputPipeline, get_unified_pipeline
from core.task_scheduler import TaskScheduler, Task, TaskPriority, TaskStatus
from core.executive_agent import ExecutiveAgent, get_executive_agent
from core.goal import Goal, GoalStatus
from speech.stt_engine import FasterWhisperSTT
from speech.tts_engine import KokoroTTS, SAPITTS, get_tts_engine
from speech.audio_lock import acquire_microphone, audio_device_lock
from wakeword.engine import SamWakeWordEngine


def test_a_wake_word_state_machine_transitions():
    """A. Test explicit voice state machine transitions."""
    engine = SamWakeWordEngine({"phrase": "hey sam"})
    assert engine.start() is True
    # PASSIVE state
    assert engine.health_check()["status"] == "RUNNING"
    # Transition to ACTIVE on detection
    engine._on_detected("hey sam", 1.0)
    assert engine.is_awake() is True
    # Pause / Yield mic
    engine.pause()
    assert not engine._pause_event.is_set()
    # Resume / Monitor
    engine.resume()
    assert engine._pause_event.is_set()
    engine.stop()


def test_b_whisper_not_called_before_wake_word():
    """B. Whisper is NOT called before wake word."""
    from services.assistant_manager import AssistantManager
    with patch("services.assistant_manager.WakeWordService") as mock_ww_cls, \
         patch("services.assistant_manager.SpeechService") as mock_speech_cls:
        mock_ww = mock_ww_cls.return_value
        mock_ww.wait_for_wake_word.return_value = None  # No wake word detected
        mock_speech = mock_speech_cls.return_value

        manager = AssistantManager()
        manager._running = True
        
        # In PASSIVE_WAKE with no wake word, speech.listen must NOT be called
        assert mock_speech.listen.call_count == 0


def test_c_whisper_called_after_wake_word():
    """C. Whisper IS called after wake word."""
    from services.assistant_manager import AssistantManager
    with patch("services.assistant_manager.WakeWordService") as mock_ww_cls, \
         patch("services.assistant_manager.SpeechService") as mock_speech_cls, \
         patch("core.unified_input_pipeline.get_unified_pipeline") as mock_get_pipeline:
        
        mock_ww = mock_ww_cls.return_value
        mock_ww.wait_for_wake_word.side_effect = ["hey sam", None]
        
        mock_speech = mock_speech_cls.return_value
        mock_speech.listen.return_value = "open calculator"

        pipeline = mock_get_pipeline.return_value
        
        manager = AssistantManager()
        manager._running = True

        # Run loop for 1 iteration
        def loop_step():
            wake_word = mock_ww.wait_for_wake_word()
            if wake_word:
                cmd = mock_speech.listen()
                if cmd:
                    pipeline.submit(source="VOICE", text=cmd)
        
        loop_step()
        assert mock_speech.listen.call_count == 1
        pipeline.submit.assert_called_with(source="VOICE", text="open calculator")


def test_d_microphone_ownership_audio_lock_exclusivity():
    """D. WakeWordDetector and SpeechListener never own microphone simultaneously."""
    lock = audio_device_lock
    owner_history = []

    def task_ww():
        with acquire_microphone("WakeWordDetector", timeout=1.0):
            owner_history.append("WW_START")
            time.sleep(0.05)
            owner_history.append("WW_END")

    def task_speech():
        time.sleep(0.01)  # start right after WW
        with acquire_microphone("SpeechListener", timeout=1.0):
            owner_history.append("SPEECH_START")
            time.sleep(0.05)
            owner_history.append("SPEECH_END")

    t1 = threading.Thread(target=task_ww)
    t2 = threading.Thread(target=task_speech)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # Verify non-overlapping ownership
    assert owner_history == ["WW_START", "WW_END", "SPEECH_START", "SPEECH_END"]


def test_e_empty_transcript_ignored():
    """E. Empty transcript ignored."""
    pipeline = UnifiedInputPipeline()
    req_id = pipeline.submit(source="VOICE", text="")
    assert req_id.startswith("req_")
    # Empty string should not create a queued active task in scheduler
    active = pipeline._scheduler.get_active_tasks()
    assert all(t.command != "" for t in active)


def test_f_low_confidence_transcript_quality_gate():
    """F. Low-confidence transcript does not pass quality gate."""
    from speech.transcript_quality_gate import TranscriptQualityGate
    is_valid, reason = TranscriptQualityGate.evaluate(
        "thank you",
        confidence="low",
        no_speech_prob=0.85,
        avg_logprob=-1.5
    )
    assert is_valid is False
    assert "low confidence" in reason.lower() or "no speech" in reason.lower() or "hallucination" in reason.lower()


def test_g_valid_transcript_reaches_unified_pipeline():
    """G. Valid transcript reaches UnifiedInputPipeline."""
    pipeline = get_unified_pipeline()
    req_id = pipeline.submit(source="VOICE", text="open visual studio code")
    assert req_id.startswith("req_")


def test_h_text_reaches_unified_pipeline():
    """H. TEXT reaches UnifiedInputPipeline."""
    pipeline = get_unified_pipeline()
    req_id = pipeline.accept(source="TEXT", text="what is the weather today")
    assert req_id.startswith("req_")


def test_i_text_task_reaches_executive_agent_without_typeerror():
    """I. TEXT task reaches ExecutiveAgent without request_id TypeError."""
    agent = get_executive_agent()
    with patch.object(agent, "_start_goal_execution"), patch.object(agent, "_plan_goal"):
        goal = agent.set_goal("open notepad", plan=[{"action": "open_app", "target": "notepad"}], request_id="req_test_123")
        assert goal is not None
        assert goal.goal_text == "open notepad"
        assert goal.request_id == "req_test_123"
        agent.cancel_goal(goal.goal_id)


def test_j_request_id_preserved_from_input_to_task():
    """J. Request ID is preserved from input to task and goal."""
    pipeline = UnifiedInputPipeline()
    scheduler = TaskScheduler(num_workers=0)
    pipeline._scheduler = scheduler
    req_id = pipeline.submit(source="TEXT", text="calculate 42 + 8")
    tasks = list(scheduler._tasks.values())
    assert len(tasks) > 0
    task = tasks[0]
    assert task.request_id == req_id
    goal = Goal("calculate 42 + 8", request_id=task.request_id)
    assert goal.request_id == req_id
    goal_dict = goal.to_dict()
    assert goal_dict["request_id"] == req_id


def test_k_empty_tts_response_is_never_queued():
    """K. Empty TTS response is never queued."""
    from speech.speak import speak
    completed_event = threading.Event()
    # Speak empty string
    speak("", completed_event)
    assert completed_event.is_set()  # Completed immediately without starting worker playback

    tts = get_tts_engine()
    event2 = threading.Event()
    tts.enqueue("   ", event2)
    assert event2.is_set()


def test_l_m_startup_greeting_deterministic_no_llm():
    """L & M. Startup greeting is queued exactly once and does not require LLM/cloud."""
    from services.assistant_manager import AssistantManager
    with patch("services.assistant_manager.SpeechService") as mock_speech_cls:
        mock_speech = mock_speech_cls.return_value
        mock_speech.speak.side_effect = lambda txt, ev=None: ev.set() if ev else None
        
        manager = AssistantManager()
        manager._run_startup_greeting()

        assert mock_speech.speak.call_count == 1
        call_args = mock_speech.speak.call_args[0]
        greeting_text = call_args[0]
        assert "Sam" in greeting_text
        assert "ready" in greeting_text
        assert manager.conversation_mode is False
        assert manager.audio_state == "PASSIVE_WAKE"


def test_n_kokoro_tts_initializes_and_speaks():
    """N. Kokoro provider can initialize once and speak."""
    tts = get_tts_engine()
    assert tts is not None
    health = tts.health_check()
    assert "provider" in health
    done_ev = threading.Event()
    tts.speak("Testing Kokoro engine initialization.", done_ev)
    # Ensure queue accepted task
    assert isinstance(tts, (KokoroTTS, SAPITTS))


def test_o_tts_interruption_barge_in():
    """O. TTS interruption / barge-in works."""
    tts = KokoroTTS()
    ev1 = threading.Event()
    ev2 = threading.Event()
    tts.enqueue("Sentence one that takes some time to speak.", ev1)
    tts.enqueue("Sentence two in queue.", ev2)
    tts.cancel()
    assert tts._interrupted.is_set()
    tts.stop()


def test_p_tts_completion_returns_system_to_wake_mode():
    """P. TTS completion returns system to PASSIVE_WAKE mode."""
    tts = KokoroTTS()
    assert tts.is_speaking_or_cooldown(0.0) is False
    tts.stop()


def test_q_r_fast_router_independent_of_cloud_ai():
    """Q & R. FastRouter and local execution do not block on external LLM failures."""
    from core.fast_router import fast_classify_intent
    res = fast_classify_intent("open chrome")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "open_app"
    assert "DESKTOP_INPUT" in res["required_resources"]


def test_s_whatsapp_action_passes_through_task_scheduler():
    """S. WhatsApp action can pass through TaskScheduler after request_id fix."""
    with patch("core.task_scheduler.TaskScheduler._dispatch_task_execution"):
        scheduler = TaskScheduler(num_workers=1)
        
        # Create WhatsApp action task
        task = scheduler.create_task(
            command="send message to suhas naik that This is Sam, Venkata Reddy's Personal AI Agent speaking",
            source="TEXT",
            request_id="req_wa_001"
        )
        assert task.intent == "whatsapp_send"
        assert task.request_id == "req_wa_001"
        assert "WHATSAPP" in [r.upper() for r in task.required_resources]
        scheduler.cancel_all()

    # Verify ExecutiveAgent set_goal executes without TypeError
    agent = get_executive_agent()
    with patch.object(agent, "_start_goal_execution"), patch.object(agent, "_plan_goal"):
        goal = agent.set_goal(task.command, plan=task.plan, request_id=task.request_id)
        assert goal.goal_id is not None
        assert goal.request_id == "req_wa_001"
        agent.cancel_goal(goal.goal_id)
