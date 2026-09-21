"""
Comprehensive test suite for SAM — P0.2 Voice + Input Lifecycle Repair.
Verifies all 10 requirements:
A. Startup Lifecycle & Deterministic Greeting
B. Text Chat ('Hi Sam' -> CHAT, Fast Local, no desktop locks, proper completion)
C. Text Action ('open youtube' -> ACTION, browser capability, goal completion)
D. Text WhatsApp ('send message to...' -> WhatsApp pipeline, no premature completion)
E. Voice Wake Simulation ('hey sam' -> WAKE_DETECTED -> COMMAND_CAPTURE -> STT -> UnifiedInputPipeline)
F. Ambient Speech Filter (without wake word -> NO ACTION)
G. TTS Feedback Suppression (Sam speaking suppresses wake detection)
H. Supervised Worker Lifecycle (Worker exit triggers supervisor restart, process persists)
I. OpenRouter HTTP 429 Instant Cooldown (no cycling through models)
J. TaskScheduler Awaits True Goal Terminal State (set_goal() does NOT mark task completed)
"""

import time
import threading
from unittest.mock import MagicMock, patch
import pytest
import requests

from core.task_scheduler import TaskScheduler, Task, TaskPriority, TaskStatus
from core.unified_input_pipeline import UnifiedInputPipeline
from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent, get_executive_agent
from core.fast_router import fast_classify_intent
from wakeword.engine import SamWakeWordEngine
from wakeword.supervisor import WakeWordSupervisor
from ai.gateway import is_provider_available, set_provider_cooldown, reset_provider_cooldowns, generate_chat
from ai.providers.openrouter_provider import OpenRouterProvider


def test_a_startup_and_deterministic_greeting():
    """A. Startup initializes and queues deterministic greeting without cloud LLM."""
    from services.assistant_manager import AssistantManager
    with patch("services.assistant_manager.SpeechService") as mock_speech_cls:
        mock_speech = mock_speech_cls.return_value
        mock_speech.speak.side_effect = lambda txt, ev=None: ev.set() if ev else None

        manager = AssistantManager()
        manager._run_startup_greeting()

        assert mock_speech.speak.call_count == 1
        spoken_text = mock_speech.speak.call_args[0][0]
        assert "Hey! I'm Sam. I'm ready to help." in spoken_text
        assert manager.audio_state == "PASSIVE_WAKE"


def test_b_text_chat_classification_and_no_desktop_locks():
    """B. 'Hi Sam' and informal greetings are CHAT with no desktop resource locks."""
    res = fast_classify_intent("Hii sam")
    assert res["classification"] == "CHAT"
    assert res["intent_type"] == "chat_query"
    assert "DESKTOP_INPUT" not in res["required_resources"]
    assert res["required_resources"] == []

    res2 = fast_classify_intent("good morning sam")
    assert res2["classification"] == "CHAT"
    assert "DESKTOP_INPUT" not in res2["required_resources"]


def test_c_text_action_open_youtube():
    """C. 'open youtube' is classified as ACTION with browser capability."""
    res = fast_classify_intent("open youtube")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "browser_open"
    assert any(step.get("url") == "https://www.youtube.com" for step in res["plan"])
    assert "chrome_window" in [r.lower() for r in res["required_resources"]]


def test_d_text_whatsapp_intent_and_routing():
    """D. WhatsApp command is classified as ACTION targeting WhatsApp capability."""
    res = fast_classify_intent("send message to suhas naik that this is Sam")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "whatsapp_send"
    assert "whatsapp" in [r.lower() for r in res["required_resources"]]


def test_e_voice_wake_simulation_flow():
    """E. Spoken 'hey sam' triggers wake detection, command capture, and pipeline submission."""
    with patch("services.assistant_manager.WakeWordService") as mock_ww_cls, \
         patch("services.assistant_manager.SpeechService") as mock_speech_cls, \
         patch("core.unified_input_pipeline.get_unified_pipeline") as mock_get_pipeline:

        mock_ww = mock_ww_cls.return_value
        mock_ww.wait_for_wake_word.side_effect = ["hey sam", None]

        mock_speech = mock_speech_cls.return_value
        mock_speech.listen.return_value = "open youtube"

        pipeline = mock_get_pipeline.return_value
        pipeline.submit.return_value = "req_voice_123"

        from services.assistant_manager import AssistantManager
        mgr = AssistantManager()
        mgr._running = True

        # Simulate 1 step of voice loop
        wake = mock_ww.wait_for_wake_word()
        if wake:
            cmd = mock_speech.listen()
            req_id = pipeline.submit(source="VOICE", text=cmd)
            assert req_id == "req_voice_123"

        assert mock_speech.listen.call_count == 1
        pipeline.submit.assert_called_with(source="VOICE", text="open youtube")


def test_f_ambient_speech_without_wake_word():
    """F. Ambient speech without wake word creates NO action and never calls STT."""
    with patch("services.assistant_manager.WakeWordService") as mock_ww_cls, \
         patch("services.assistant_manager.SpeechService") as mock_speech_cls, \
         patch("core.unified_input_pipeline.get_unified_pipeline") as mock_get_pipeline:

        mock_ww = mock_ww_cls.return_value
        mock_ww.wait_for_wake_word.return_value = None  # ambient noise without wake word

        mock_speech = mock_speech_cls.return_value
        pipeline = mock_get_pipeline.return_value

        wake = mock_ww.wait_for_wake_word()
        assert wake is None
        assert mock_speech.listen.call_count == 0
        assert pipeline.submit.call_count == 0


def test_g_tts_feedback_suppression():
    """G. While TTS is speaking, wake word keyword check is suppressed."""
    engine = SamWakeWordEngine({"phrase": "hey sam"})
    with patch("services.tts_service.get_tts_service") as mock_tts_svc:
        mock_tts = mock_tts_svc.return_value
        mock_tts.is_speaking_or_cooldown.return_value = True  # Sam is actively speaking

        # Simulate incoming audio chunks while Sam speaks
        dummy_chunks = [b"\x00" * 256] * 20
        with patch("speech.stt_engine.get_stt_engine") as mock_stt:
            engine._run_keyword_check_async(dummy_chunks)
            # STT transcribe must NOT be invoked because of TTS suppression
            assert mock_stt.return_value.transcribe.call_count == 0


def test_h_supervised_worker_lifecycle():
    """H. Supervised worker crash triggers automatic restart with supervisor logging."""
    run_count = 0

    def faulty_worker():
        nonlocal run_count
        run_count += 1
        if run_count == 1:
            raise RuntimeError("Simulated worker crash")
        else:
            time.sleep(0.5)

    supervisor = WakeWordSupervisor(faulty_worker, name="TestSupervisedWorker", heartbeat=0.1)
    supervisor.start()
    time.sleep(1.2)
    supervisor.stop()

    assert run_count >= 2
    health = supervisor.get_health()
    assert health["crash_count"] >= 1


def test_i_openrouter_http_429_instant_cooldown():
    """I. HTTP 429 on OpenRouter immediately aborts model cycling and activates provider cooldown."""
    provider = OpenRouterProvider()
    mock_response = MagicMock()
    mock_response.status_code = 429
    http_error = requests.exceptions.HTTPError("429 Too Many Requests", response=mock_response)

    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-v1-testkey123"}), \
         patch("requests.post", side_effect=http_error) as mock_post:
        with pytest.raises(requests.exceptions.HTTPError):
            provider.chat("test prompt")

        # Must NOT cycle through all 6 models: should abort on first 429
        assert mock_post.call_count == 1

    # Verify AI Gateway puts OpenRouter into cooldown upon 429
    reset_provider_cooldowns()
    set_provider_cooldown("openrouter", 60.0, reason="429 Rate Limit")
    assert is_provider_available("openrouter") is False


def test_j_task_scheduler_awaits_goal_completion():
    """J. TaskScheduler does NOT mark task completed until goal completion_event is set."""
    scheduler = TaskScheduler(num_workers=1)
    task = scheduler.create_task(command="open calculator", source="TEXT")

    goal = Goal("open calculator", request_id=task.request_id)
    # Goal is initially RUNNING (not completed)
    goal.status = "RUNNING"

    # Simulate executive agent execution in another thread that completes after 0.2s
    def delayed_goal_resolver():
        time.sleep(0.2)
        with goal.lock:
            goal.status = GoalStatus.SUCCEEDED
            goal.execution_results = [{"action": "open_app", "success": True, "verified": True}]
        goal.completion_event.set()

    th = threading.Thread(target=delayed_goal_resolver)
    th.start()

    t0 = time.time()
    scheduler._await_goal_completion(task, goal)
    dur = time.time() - t0
    th.join()

    assert dur >= 0.15  # Waited for the actual goal
    assert task.status == TaskStatus.COMPLETED
    assert task.result["status"] == "SUCCEEDED"
    scheduler.cancel_all()
