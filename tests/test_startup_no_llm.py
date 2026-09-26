"""
Regression tests verifying zero LLM inference on startup,
enforcement of safety boundaries during conversation restoration,
and proper routing of genuine user-initiated commands.
"""

import time
import pytest
from unittest.mock import patch, MagicMock

from core.request_context import task_scope, get_request_metadata
from core.proactive_engine import ProactiveEngine
from core.conversation_manager import ConversationManager, get_conversation_manager
from core.unified_input_pipeline import UnifiedInputPipeline, get_unified_pipeline
from core.task_scheduler import get_task_scheduler
import ai.gateway


def test_proactive_engine_startup_causes_no_llm_calls():
    """
    Verifies that ProactiveEngine does not initiate any LLM inference requests
    during startup or initial observation evaluation cycles.
    """
    with patch("ai.gateway.generate_chat") as mock_generate_chat:
        engine = ProactiveEngine()
        
        # Verify initial cooldown and grace period states
        assert engine.startup_grace_period >= 120.0
        assert engine.has_user_interacted is False
        
        # Simulate observation evaluations occurring right after boot
        context = {
            "foreground_app": "Code.exe",
            "window_title": "Visual Studio Code",
            "cpu": 15.0,
            "ram": 45.0,
            "battery": "100%",
            "network": "online"
        }
        
        # Run evaluation multiple times simulating startup loop ticks
        for _ in range(5):
            engine._evaluate_observations()
            
        mock_generate_chat.assert_not_called()


def test_conversation_restoration_does_not_call_llm():
    """
    Verifies that loading conversation state from database during startup
    does NOT trigger any LLM calls.
    """
    with patch("ai.gateway.generate_chat") as mock_generate_chat:
        conv_mgr = ConversationManager()
        conv_mgr.load_state()
        
        mock_generate_chat.assert_not_called()


def test_startup_restore_safety_boundary_blocks_unintended_inference():
    """
    Verifies that the hard safety boundary in AI Gateway strictly blocks
    any inference requested with trigger='STARTUP_RESTORE'.
    """
    with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat") as mock_provider_chat:
        with task_scope(
            is_foreground=False,
            source="SYSTEM",
            trigger="STARTUP_RESTORE",
            user_initiated=False,
            reason="testing_safety_boundary"
        ):
            res = ai.gateway.generate_chat(prompt="Hello during restore?")
            
            assert res.get("status") == "blocked"
            assert res.get("reason") == "blocked_during_startup_restore"
            mock_provider_chat.assert_not_called()


def test_genuine_user_command_reaches_gateway():
    """
    Verifies that genuine user commands submitted via UnifiedInputPipeline
    properly reach the LLM gateway with user_initiated=True and trigger='USER_COMMAND'.
    """
    call_log = []

    def mock_chat_impl(*args, **kwargs):
        meta = get_request_metadata()
        call_log.append({
            "kwargs": kwargs,
            "meta": meta,
        })
        return {
            "text": "Hello! How can I help you?",
            "model": "test-model",
            "streamed": False,
            "usage": {}
        }

    with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=mock_chat_impl), \
         patch("ai.gateway.generate_embeddings", return_value={"embedding": [0.1]*1536}), \
         patch.dict("os.environ", {"OPENROUTER_API_KEY": "dummy_key", "AI_PROVIDER": "openrouter"}):

        pipeline = get_unified_pipeline()
        req_id = pipeline.submit(source="TEXT", text="What is the weather today?")
        
        # Wait for scheduler worker to complete processing
        t0 = time.time()
        while time.time() - t0 < 5.0 and len(call_log) == 0:
            time.sleep(0.05)
        
        assert len(call_log) >= 1
        first_call = call_log[0]
        meta = first_call["meta"]
        assert meta.get("user_initiated") is True
        assert meta.get("trigger") == "USER_COMMAND"
        assert meta.get("source") == "TEXT"


def test_assistant_manager_startup_zero_llm_calls():
    """
    Verifies that starting AssistantManager and its proactive engine thread
    does NOT trigger any LLM calls on startup.
    """
    with patch("ai.gateway.generate_chat") as mock_generate_chat:
        from services.assistant_manager import AssistantManager
        with patch.object(AssistantManager, "trigger_startup_greeting"):
            mgr = AssistantManager()
            mgr.proactive_engine.start()
            
            # Let it run past the initial 2.0s loop delay
            time.sleep(2.5)
            
            mgr.proactive_engine.stop()
            mock_generate_chat.assert_not_called()

