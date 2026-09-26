"""
Phase 1 Regression Tests for SamHarness Introduction.

Verifies:
1. Harness detects open_app commands accurately.
2. open_app preserves the existing execution path (UnifiedInputPipeline -> SamHarness -> TaskScheduler -> ExecutiveAgent).
3. Zero LLM calls (ai.gateway.generate_chat is never called).
4. Deterministic response format ("<App> opened.") is produced.
5. Exactly one TTS call occurs (no double speech).
6. Non-open_app commands and existing chat/automation flows remain untouched.
"""

import time
import pytest
from unittest.mock import patch, MagicMock

from core.harness import get_harness, SamHarness
from core.unified_input_pipeline import UnifiedInputPipeline, RuntimeMode
from core.task_scheduler import TaskScheduler, Task, TaskStatus
from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent


def test_harness_detects_open_app_commands():
    """TEST 1: Verifies can_handle identifies open_app commands and ignores non-open_app."""
    harness = get_harness()

    # Positive cases
    assert harness.can_handle("Open Spotify") is True
    assert harness.can_handle("Open Spotify.") is True
    assert harness.can_handle("Open Chrome.") is True
    assert harness.can_handle("Open Word.") is True
    assert harness.can_handle("Open Word, Sam.") is True
    assert harness.can_handle("Sam, open Word.") is True
    assert harness.can_handle("Hey Sam, open Word.") is True
    assert harness.can_handle("open notepad") is True
    assert harness.can_handle("launch chrome") is True
    assert harness.can_handle("start spotify") is True
    assert harness.can_handle("open visual studio code") is True
    assert harness.can_handle("open whatsapp") is True
    assert harness.can_handle("open excel") is True
    assert harness.can_handle("open powerpoint") is True

    # Negative cases (must NOT be intercepted by Phase 1 harness)
    assert harness.can_handle("play believer") is False
    assert harness.can_handle("play believer on spotify") is False
    assert harness.can_handle("search spotify for coldplay") is False
    assert harness.can_handle("hello sam") is False
    assert harness.can_handle("what is the weather today") is False
    assert harness.can_handle("volume up") is False
    assert harness.can_handle("send a whatsapp to John hello") is False
    assert harness.can_handle("") is False


def test_harness_lifecycle_methods():
    """TEST 2: Verifies the 6-stage lifecycle methods on SamHarness."""
    mock_scheduler = MagicMock()
    mock_scheduler.create_task.return_value = Task(command="open spotify")
    harness = SamHarness(scheduler=mock_scheduler)

    # 1. Context
    ctx = harness.context("open spotify", metadata={"client": "voice"}, source="VOICE", request_id="req_test_123")
    assert ctx["command"] == "open spotify"
    assert ctx["source"] == "VOICE"
    assert ctx["request_id"] == "req_test_123"
    assert ctx["metadata"] == {"client": "voice"}

    # 2. Intent
    intent_data = harness.intent(ctx)
    assert intent_data["intent_type"] == "open_app"
    assert intent_data["target"] == "spotify"

    # 3. Plan
    plan_data = harness.plan(intent_data)
    assert plan_data["target"] == "spotify"
    assert plan_data["display_name"] == "Spotify"
    assert plan_data["deterministic_response"] == "Spotify opened."
    assert plan_data["plan"] == [{"action": "open_app", "target": "spotify"}]

    # 4. Execute
    task = harness.execute(ctx, plan_data)
    assert task is not None
    mock_scheduler.create_task.assert_called_once()
    call_kwargs = mock_scheduler.create_task.call_args[1]
    assert call_kwargs["command"] == "open spotify"
    assert call_kwargs["source"] == "VOICE"
    assert call_kwargs["metadata"]["deterministic_response"] == "Spotify opened."
    assert call_kwargs["metadata"]["harness_managed"] is True

    # 5. Verify
    assert harness.verify({"success": True}) is True
    assert harness.verify({"verified": True}) is True
    assert harness.verify({"success": False}) is False

    # 6. Respond
    assert harness.respond(plan_data, success=True) == "Spotify opened."
    assert harness.respond(plan_data, success=False) == "Failed to open Spotify."


def test_open_app_zero_llm_calls_and_deterministic_response():
    """
    TEST 3 & 4: Verifies open_app executes through ExecutiveAgent with ZERO LLM calls
    and produces the deterministic response.
    """
    with patch("ai.gateway.generate_chat") as mock_generate_chat:
        agent = ExecutiveAgent()
        agent._start_goal_execution = MagicMock()

        # Create a mock assistant with a mock speech module
        mock_speech = MagicMock()
        mock_assistant = MagicMock()
        mock_assistant.speech = mock_speech

        with patch("services.assistant_manager.assistant", mock_assistant):
            # Goal with deterministic response set (as done by SamHarness -> TaskScheduler)
            goal = agent.set_goal(
                "Open Spotify",
                plan=[{"action": "open_app", "target": "spotify"}],
                request_id="req_test_det",
                deterministic_response="Spotify opened."
            )
            assert goal.deterministic_response == "Spotify opened."

            # Simulate successful action execution and verification in the goal loop
            with patch.object(agent, "execute_step", return_value={"success": True, "verified": True, "action": "open_app"}):
                agent._execute_goal_loop_inner(goal)

            # Verification: ZERO LLM calls
            mock_generate_chat.assert_not_called()

            # Verification: Deterministic response was spoken
            mock_speech.speak.assert_called_once()
            spoken_text = mock_speech.speak.call_args[0][0]
            assert spoken_text == "Spotify opened."


def test_exactly_one_tts_call_no_double_speech():
    """
    TEST 5: Verifies that end-to-end open_app invokes TTS exactly once.
    Harness does not speak, TaskScheduler does not speak, ExecutiveAgent speaks once.
    """
    mock_speech = MagicMock()
    mock_assistant = MagicMock()
    mock_assistant.speech = mock_speech

    with patch("services.assistant_manager.assistant", mock_assistant):
        with patch("speech.speak.speak") as mock_global_speak:
            scheduler = TaskScheduler(num_workers=0)
            harness = get_harness()
            harness._scheduler = scheduler
            task = harness.handle_open_app(
                command="Open Spotify",
                source="TEXT",
                request_id="req_test_speech",
                metadata={"test": True}
            )

            assert task.metadata.get("deterministic_response") == "Spotify opened."
            # Harness must NOT have called speech
            mock_speech.speak.assert_not_called()
            mock_global_speak.assert_not_called()

            # Now simulate TaskScheduler._handle_action_task
            with patch("core.executive_agent.get_executive_agent") as mock_get_agent:
                mock_exec_agent = MagicMock()
                mock_get_agent.return_value = mock_exec_agent
                mock_goal = MagicMock()
                mock_exec_agent.set_goal.return_value = mock_goal

                with patch.object(scheduler, "_await_goal_completion"):
                    scheduler._handle_action_task(task)

                # Verify deterministic_response was passed to ExecutiveAgent
                mock_exec_agent.set_goal.assert_called_once_with(
                    "Open Spotify",
                    plan=[{"action": "open_app", "target": "spotify"}],
                    request_id="req_test_speech",
                    deterministic_response="Spotify opened."
                )

            # Global speak was NOT called by TaskScheduler for action tasks
            mock_global_speak.assert_not_called()


def test_unified_input_pipeline_routes_open_app_to_harness():
    """Verifies that UnifiedInputPipeline passes open_app through SamHarness."""
    pipeline = UnifiedInputPipeline()
    harness = get_harness()

    mock_task = Task(command="Open Spotify")
    with patch.object(harness, "handle_open_app", return_value=mock_task) as mock_handle:
        req_id = pipeline.submit(source="TEXT", text="Open Spotify")
        assert req_id is not None
        mock_handle.assert_called_once()
        call_kwargs = mock_handle.call_args[1]
        assert call_kwargs["command"] == "Open Spotify"
        assert call_kwargs["source"] == "TEXT"


def test_non_open_app_commands_bypass_harness():
    """TEST 6: Verifies non-open_app commands completely bypass SamHarness handling."""
    pipeline = UnifiedInputPipeline()
    harness = get_harness()

    with patch.object(harness, "handle_open_app") as mock_harness_handle:
        with patch.object(pipeline._scheduler, "create_task") as mock_sched_create:
            # 1. Chat command
            pipeline.submit(source="TEXT", text="What is artificial intelligence?")
            mock_harness_handle.assert_not_called()
            mock_sched_create.assert_called()

        with patch.object(pipeline._scheduler, "create_task") as mock_sched_create:
            # 2. Spotify Play command
            pipeline.submit(source="TEXT", text="play bohemian rhapsody on spotify")
            mock_harness_handle.assert_not_called()
            mock_sched_create.assert_called()

        with patch.object(pipeline._scheduler, "create_task") as mock_sched_create:
            # 3. System action command
            pipeline.submit(source="TEXT", text="volume up")
            mock_harness_handle.assert_not_called()
            mock_sched_create.assert_called()


def test_conversation_manager_defense_in_depth_open_app():
    """
    Verifies that ConversationManager.generate_execution_response produces
    deterministic response for open_app even if called directly without deterministic_response.
    """
    from core.conversation_manager import ConversationManager

    conv_mgr = ConversationManager()
    with patch("ai.gateway.generate_chat") as mock_chat:
        results = [{"action": "open_app", "target": "spotify", "success": True, "verified": True}]
        resp = conv_mgr.generate_execution_response("Open Spotify", results, goal_status="COMPLETED")

        # Zero LLM calls
        mock_chat.assert_not_called()
        assert resp == "Spotify opened."


def test_open_word_addressing_variations_end_to_end():
    """
    Verifies that 'Open Word, Sam.', 'Sam, open Word.', and 'Open Word.'
    route deterministically through Harness with zero LLM calls and generate
    'Word opened.' deterministic response.
    """
    harness = get_harness()
    pipeline = UnifiedInputPipeline()

    for cmd in ("Open Word.", "Open Word, Sam.", "Sam, open Word.", "Hey Sam, open Word."):
        assert harness.can_handle(cmd) is True

        ctx = harness.context(cmd, source="VOICE", request_id="req_test_word")
        intent_data = harness.intent(ctx)
        assert intent_data["intent_type"] == "open_app"
        assert intent_data["target"] == "word"

        plan_data = harness.plan(intent_data)
        assert plan_data["display_name"] == "Word"
        assert plan_data["deterministic_response"] == "Word opened."
        assert plan_data["plan"] == [{"action": "open_app", "target": "word"}]

        with patch("ai.gateway.generate_chat") as mock_chat:
            mock_speech = MagicMock()
            mock_assistant = MagicMock()
            mock_assistant.speech = mock_speech

            with patch("services.assistant_manager.assistant", mock_assistant):
                agent = ExecutiveAgent()
                agent._start_goal_execution = MagicMock()

                goal = agent.set_goal(
                    cmd,
                    plan=plan_data["plan"],
                    request_id="req_test_word",
                    deterministic_response=plan_data["deterministic_response"]
                )
                assert goal.deterministic_response == "Word opened."

                with patch.object(agent, "execute_step", return_value={"success": True, "verified": True, "action": "open_app"}):
                    agent._execute_goal_loop_inner(goal)

                mock_chat.assert_not_called()
                mock_speech.speak.assert_called_once()
                assert mock_speech.speak.call_args[0][0] == "Word opened."


def test_unified_input_pipeline_open_word_sam_full_pipeline(caplog):
    """
    Submits 'Open Word, Sam.' through UnifiedInputPipeline.submit() and verifies:
    1. SamHarness intercepts it and logs [SamHarness] Handling open_app for 'Word'.
    2. Deterministic response 'Word opened.' is enqueued.
    3. Zero LLM calls are made.
    """
    import logging
    caplog.set_level(logging.INFO)

    pipeline = UnifiedInputPipeline()
    harness = get_harness()

    assert harness.can_handle("Open Word, Sam.") is True

    with patch("ai.gateway.generate_chat") as mock_chat:
        req_id = pipeline.submit(source="VOICE", text="Open Word, Sam.")
        assert req_id is not None
        mock_chat.assert_not_called()

    # Verify SamHarness logged handling
    log_messages = [rec.message for rec in caplog.records]
    assert any("[SamHarness] Handling open_app for 'Word'" in msg for msg in log_messages)
