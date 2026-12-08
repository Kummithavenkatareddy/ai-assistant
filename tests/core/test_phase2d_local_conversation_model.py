"""
Unit & Integration Tests for Phase 2D: Local Conversational Model Runtime + Provider Adapter.
tests/core/test_phase2d_local_conversation_model.py

Validates:
1. Model Lifecycle & Singleton: loads once, stays resident, no per-turn reloading.
2. CHAT Integration: UnifiedInputPipeline routes CHAT to LocalConversationRuntime / Qwen3.
3. Task Isolation: CHAT strictly bypasses TaskScheduler, AgentHarness, and automation tools.
4. Session Continuity: Canonical session_id / conversation_id preserved.
5. Context Engineering: ContextPackage is built without tools, maintaining short-term context.
6. Cooperative Cancellation: CancellationToken stops generation mid-stream.
7. Cloud Fallback: Local failure cascades gracefully to Gemini -> OpenRouter without session corruption.
8. Speech Optimization: <think> tags, markdown tables, and syntax markers are cleaned.
9. Observability: Telemetry and state events are emitted.
"""

import sys
import unittest
from unittest.mock import MagicMock, patch, PropertyMock

from contracts.decision_routing import InteractionType, InteractionDecision
from core.cancellation.token import CancellationToken
from interaction.sessions.manager import get_session_manager, reset_session_manager
from interaction.sessions.context import SessionContext
from interaction.context import get_context_manager, reset_context_manager
from interaction.context.types import ContextPackage
from interaction.input_pipeline import UnifiedInputPipeline
from providers.llm.gateway import RoutingPolicy, generate_chat, reset_provider_cooldowns
from providers.llm.local_conversation_provider import LocalConversationProvider
from interaction.voice.local_conversation_runtime import (
    LocalConversationRuntime,
    get_local_conversation_runtime,
    clean_thinking_tags,
    clean_speech_output,
)


class TestPhase2DLocalConversationModel(unittest.TestCase):
    """Phase 2D Local Conversational Model Test Suite."""

    def setUp(self):
        reset_session_manager()
        reset_context_manager()
        reset_provider_cooldowns()
        LocalConversationRuntime.reset_instance()

    def tearDown(self):
        reset_session_manager()
        reset_context_manager()
        reset_provider_cooldowns()
        LocalConversationRuntime.reset_instance()

    # -----------------------------------------------------------------------
    # 1. Model Lifecycle & Singleton
    # -----------------------------------------------------------------------

    def test_01_singleton_accessor(self):
        """1. get_local_conversation_runtime returns a stable singleton."""
        r1 = get_local_conversation_runtime()
        r2 = get_local_conversation_runtime()
        self.assertIs(r1, r2)
        self.assertEqual(r1.model_name, "Qwen3-4B-Instruct-2507")

    def test_02_initialize_loads_once(self):
        """2. Calling initialize() multiple times compiles/loads model only once."""
        runtime = LocalConversationRuntime(model_path="/fake/models/qwen3")
        with patch.object(runtime, "has_model_artifacts", return_value=True):
            with patch("openvino_genai.LLMPipeline") as mock_pipeline_cls:
                mock_pipeline_inst = MagicMock()
                mock_pipeline_cls.return_value = mock_pipeline_inst

                ok1 = runtime.initialize()
                self.assertTrue(ok1)
                self.assertTrue(runtime.is_ready())
                self.assertEqual(mock_pipeline_cls.call_count, 1)

                # Second call must be a no-op
                ok2 = runtime.initialize()
                self.assertTrue(ok2)
                self.assertEqual(mock_pipeline_cls.call_count, 1)

    def test_03_is_ready_status(self):
        """3. is_ready reflects initialization status accurately."""
        runtime = LocalConversationRuntime(model_path="/fake/path")
        self.assertFalse(runtime.is_ready())
        self.assertFalse(runtime.is_loaded)

    def test_04_device_fallback_on_gpu_failure(self):
        """4. GPU failure falls back automatically to CPU device."""
        runtime = LocalConversationRuntime(
            model_path="/fake/path",
            device="GPU",
            fallback_devices=["CPU"],
        )
        with patch.object(runtime, "has_model_artifacts", return_value=True):
            with patch("openvino_genai.LLMPipeline") as mock_pipe:
                # GPU attempt raises exception, CPU attempt succeeds
                mock_pipe.side_effect = [RuntimeError("GPU device unavailable"), MagicMock()]
                ok = runtime.initialize()
                self.assertTrue(ok)
                self.assertEqual(runtime.active_device, "CPU")
                self.assertEqual(mock_pipe.call_count, 2)

    # -----------------------------------------------------------------------
    # 2. CHAT Integration & Pipeline Routing
    # -----------------------------------------------------------------------

    def test_05_chat_interaction_uses_conversational_policy(self):
        """5. UnifiedInputPipeline CHAT branch routes using RoutingPolicy.CONVERSATIONAL."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_chat_policy")
        turn = sess.create_turn("What is an event loop?")

        with patch("providers.llm.gateway.generate_chat") as mock_gen_chat:
            mock_gen_chat.return_value = {"text": "An event loop manages asynchronous tasks."}
            with patch("interaction.voice.speak.speak"):
                pipeline.submit(
                    source="VOICE",
                    text="What is an event loop?",
                    metadata={"session_id": sess.session_id, "turn_id": turn.turn_id},
                )
                mock_gen_chat.assert_called_once()
                call_kwargs = mock_gen_chat.call_args[1]
                self.assertEqual(call_kwargs.get("policy"), RoutingPolicy.CONVERSATIONAL)

    def test_06_chat_isolation_deterministic_scheduler_not_called(self):
        """6. CHAT fast-path strictly bypasses DeterministicScheduler."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_chat_sched_iso")
        turn = sess.create_turn("Why is Redis fast?")

        with patch("orchestration.scheduling.scheduler.DeterministicScheduler.submit_graph") as mock_sched:
            with patch("providers.llm.gateway.generate_chat", return_value={"text": "Redis is fast because it runs in memory."}):
                with patch("interaction.voice.speak.speak"):
                    pipeline.submit(
                        source="VOICE",
                        text="Why is Redis fast?",
                        metadata={"session_id": sess.session_id, "turn_id": turn.turn_id},
                    )
                    mock_sched.assert_not_called()

    def test_07_chat_isolation_agent_harness_not_called(self):
        """7. CHAT fast-path strictly bypasses AgentHarness."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_chat_harness_iso")
        turn = sess.create_turn("Explain recursion.")

        with patch("execution.harness.AgentHarness") as mock_harness:
            with patch("providers.llm.gateway.generate_chat", return_value={"text": "Recursion is when a function calls itself."}):
                with patch("interaction.voice.speak.speak"):
                    pipeline.submit(
                        source="VOICE",
                        text="Explain recursion.",
                        metadata={"session_id": sess.session_id, "turn_id": turn.turn_id},
                    )
                    mock_harness.assert_not_called()

    def test_08_chat_isolation_no_browser_or_whatsapp(self):
        """8. CHAT never calls external automation tools."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_chat_tools_iso")
        turn = sess.create_turn("Tell me a fun fact.")

        with patch("execution.tools.calling_layer.ToolCallingLayer") as mock_tool:
            with patch("providers.llm.gateway.generate_chat", return_value={"text": "Honey never spoils."}):
                with patch("interaction.voice.speak.speak"):
                    pipeline.submit(
                        source="VOICE",
                        text="Tell me a fun fact.",
                        metadata={"session_id": sess.session_id, "turn_id": turn.turn_id},
                    )
                    mock_tool.assert_not_called()

    # -----------------------------------------------------------------------
    # 3. Session & Turn Continuity
    # -----------------------------------------------------------------------

    def test_09_session_identity_preserved(self):
        """9. Multi-turn conversation preserves the same session_id and conversation_id."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_continuity_p2d")

        t1 = sess.create_turn("What is Python?")
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "Python is a language."}):
            with patch("interaction.voice.speak.speak"):
                pipeline.submit(
                    source="VOICE",
                    text="What is Python?",
                    metadata={"session_id": sess.session_id, "turn_id": t1.turn_id},
                )

        t2 = sess.create_turn("Is it interpreted?")
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "Yes, primarily byte-compiled and interpreted."}):
            with patch("interaction.voice.speak.speak"):
                pipeline.submit(
                    source="VOICE",
                    text="Is it interpreted?",
                    metadata={"session_id": sess.session_id, "turn_id": t2.turn_id},
                )

        self.assertEqual(t1.session_id, sess.session_id)
        self.assertEqual(t2.session_id, sess.session_id)
        self.assertEqual(sess.conversation_id, f"conv_{sess.session_id}")
        self.assertEqual(len(sess.turns), 2)

    def test_10_turn_context_and_indices_increment(self):
        """10. Consecutive turns increment turn indices cleanly."""
        sm = get_session_manager()
        sess = sm.create_session("sess_indices_p2d")
        t1 = sess.create_turn("Question 1")
        t2 = sess.create_turn("Question 2")
        self.assertEqual(t1.turn_index, 1)
        self.assertEqual(t2.turn_index, 2)

    # -----------------------------------------------------------------------
    # 4. Context Engineering
    # -----------------------------------------------------------------------

    def test_11_context_package_supplied_to_chat(self):
        """11. ContextPackage carries short-term context for conversational follow-ups."""
        cm = get_context_manager()
        sm = get_session_manager()
        sess = sm.create_session("sess_ctx_chat")
        t1 = sess.create_turn("What is Docker?")
        sess.complete_turn(t1.turn_id, response_text="Docker is a containerization platform.")

        t2 = sess.create_turn("How does it work?")
        decision = InteractionDecision(
            session_id=sess.session_id,
            turn_id=t2.turn_id,
            interaction_type=InteractionType.CHAT,
            confidence=0.95,
            original_text="How does it work?",
            normalized_text="How does it work?",
            reason="conversational_follow_up",
        )
        pkg = cm.build(session_context=sess, turn_context=t2, interaction_decision=decision)

        self.assertEqual(pkg.interaction_type, InteractionType.CHAT)
        self.assertIsNotNone(pkg.short_term_context)
        self.assertGreater(len(pkg.short_term_context.recent_turns), 0)

    def test_12_tools_excluded_from_chat(self):
        """12. ContextPolicy strictly excludes tool definitions from CHAT context."""
        cm = get_context_manager()
        sm = get_session_manager()
        sess = sm.create_session("sess_ctx_no_tools")
        turn = sess.create_turn("Hello Buddy")
        decision = InteractionDecision(
            session_id=sess.session_id,
            turn_id=turn.turn_id,
            interaction_type=InteractionType.CHAT,
            confidence=0.98,
            original_text="Hello Buddy",
            normalized_text="Hello Buddy",
            reason="greeting",
        )
        pkg = cm.build(session_context=sess, turn_context=turn, interaction_decision=decision)
        self.assertEqual(len(pkg.tools), 0)

    # -----------------------------------------------------------------------
    # 5. Cooperative Cancellation
    # -----------------------------------------------------------------------

    def test_13_cancellation_token_stops_streaming(self):
        """13. CancellationToken cancellation mid-stream stops generation cleanly."""
        runtime = LocalConversationRuntime(model_path="/fake/path")
        token = CancellationToken(name="test_cancel")

        mock_pipe = MagicMock()
        def fake_generate(inputs, generation_config=None, streamer=None):
            # Simulate streamer emitting token, then token cancellation
            if streamer:
                streamer("Hello ")
                token.cancel("User barge-in")
                halt = streamer("world")
                if halt:
                    return "Hello "
            return "Hello world"

        mock_pipe.generate.side_effect = fake_generate
        runtime._pipeline = mock_pipe
        runtime._is_loaded = True

        out = runtime.generate(
            prompt="Hello",
            cancellation_token=token,
        )
        # Cancelled generation produces empty string
        self.assertEqual(out, "")
        self.assertTrue(token.is_cancelled)

    def test_14_prior_cancellation_skips_inference(self):
        """14. A pre-cancelled token immediately skips inference without invoking pipeline."""
        runtime = LocalConversationRuntime(model_path="/fake/path")
        mock_pipe = MagicMock()
        runtime._pipeline = mock_pipe
        runtime._is_loaded = True

        token = CancellationToken(name="pre_cancelled")
        token.cancel("Pre-empted")

        out = runtime.generate(prompt="Hello", cancellation_token=token)
        self.assertEqual(out, "")
        mock_pipe.generate.assert_not_called()

    # -----------------------------------------------------------------------
    # 6. Fallback Behavior
    # -----------------------------------------------------------------------

    def test_15_local_failure_falls_back_to_gemini(self):
        """15. Local provider failure cascades automatically to Gemini."""
        mock_local = MagicMock(spec=LocalConversationProvider)
        mock_local.chat.side_effect = RuntimeError("Local runtime failure")

        mock_gemini = MagicMock()
        mock_gemini.chat.return_value = {
            "text": "Fallback response from Gemini",
            "model": "gemini-2.5-flash",
            "usage": {},
        }

        with patch("providers.llm.gateway.get_provider") as mock_gp:
            def provider_selector(name):
                if name == "local_conversation":
                    return mock_local
                elif name == "gemini":
                    return mock_gemini
                return MagicMock()

            mock_gp.side_effect = provider_selector
            with patch.dict("os.environ", {"GEMINI_API_KEY": "fake_gemini_key"}):
                res = generate_chat(
                    prompt="What is TCP?",
                    policy=RoutingPolicy.CONVERSATIONAL,
                )
                self.assertEqual(res.get("text"), "Fallback response from Gemini")
                self.assertEqual(res.get("provider"), "gemini")

    def test_16_fallback_observability_event_emitted(self):
        """16. LOCAL_CONVERSATION_FALLBACK event is emitted on failover."""
        mock_local = MagicMock(spec=LocalConversationProvider)
        mock_local.chat.side_effect = RuntimeError("GPU out of memory")

        mock_gemini = MagicMock()
        mock_gemini.chat.return_value = {"text": "Gemini response", "model": "gemini", "usage": {}}

        with patch("providers.llm.gateway.get_provider") as mock_gp:
            mock_gp.side_effect = lambda n: mock_local if n == "local_conversation" else mock_gemini
            with patch.dict("os.environ", {"GEMINI_API_KEY": "fake_key"}):
                with patch("events.state.emit_event") as mock_emit:
                    generate_chat("Hello", policy=RoutingPolicy.CONVERSATIONAL)
                    fallback_events = [c for c in mock_emit.call_args_list if c[0][0] == "LOCAL_CONVERSATION_FALLBACK"]
                    self.assertEqual(len(fallback_events), 1)
                    self.assertEqual(fallback_events[0][0][1]["from_provider"], "local_conversation")

    def test_17_local_failure_falls_back_to_openrouter(self):
        """17. When local and Gemini are unavailable, falls back to OpenRouter."""
        mock_local = MagicMock()
        mock_local.chat.side_effect = RuntimeError("Local unavailable")
        mock_openrouter = MagicMock()
        mock_openrouter.chat.return_value = {"text": "OpenRouter response", "model": "free", "usage": {}}

        with patch("providers.llm.gateway.get_provider") as mock_gp:
            mock_gp.side_effect = lambda n: mock_local if n == "local_conversation" else mock_openrouter
            with patch.dict("os.environ", {"OPENROUTER_API_KEY": "fake_or_key"}):
                # No Gemini key set
                with patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
                    res = generate_chat("Hello", policy=RoutingPolicy.CONVERSATIONAL)
                    self.assertEqual(res.get("text"), "OpenRouter response")
                    self.assertEqual(res.get("provider"), "openrouter")

    # -----------------------------------------------------------------------
    # 7. Output Formatting & Normalization
    # -----------------------------------------------------------------------

    def test_18_think_tags_stripped(self):
        """18. Internal <think> reasoning tags are stripped completely."""
        raw = "<think>\nStep 1: Check facts.\nStep 2: Formulate answer.\n</think>\nAn event loop processes events."
        clean = clean_thinking_tags(raw)
        self.assertEqual(clean, "An event loop processes events.")

    def test_19_markdown_tables_cleaned(self):
        """19. Markdown tables are stripped from output for speech synthesis."""
        raw = "Here is a comparison:\n| Protocol | Speed |\n| UDP | Fast |\nUDP is lightweight."
        clean = clean_speech_output(raw)
        self.assertNotIn("|", clean)
        self.assertIn("UDP is lightweight.", clean)

    def test_20_code_blocks_cleaned(self):
        """20. Code fence markers (```) are cleaned for speech readability."""
        raw = "Here is the code:\n```python\nprint('hello')\n```\nIt prints hello."
        clean = clean_speech_output(raw)
        self.assertNotIn("```", clean)
        self.assertIn("print('hello')", clean)

    def test_21_empty_output_handled_gracefully(self):
        """21. Empty or whitespace-only response handled safely."""
        self.assertEqual(clean_speech_output(""), "")
        self.assertEqual(clean_speech_output("   \n\t  "), "")

    # -----------------------------------------------------------------------
    # 8. Observability
    # -----------------------------------------------------------------------

    def test_22_model_ready_and_generation_events(self):
        """22. Telemetry events emitted on model readiness and generation."""
        runtime = LocalConversationRuntime(model_path="/fake/path")
        with patch.object(runtime, "has_model_artifacts", return_value=True):
            with patch("openvino_genai.LLMPipeline") as mock_pipe_cls:
                mock_pipe = MagicMock()
                mock_pipe.generate.return_value = "Hello! How can I help?"
                mock_pipe_cls.return_value = mock_pipe

                with patch("interaction.voice.local_conversation_runtime.emit_event") as mock_emit:
                    runtime.initialize()
                    runtime.generate("Hello")

                    event_names = [c[0][0] for c in mock_emit.call_args_list]
                    self.assertIn("LOCAL_CONVERSATION_MODEL_INITIALIZING", event_names)
                    self.assertIn("LOCAL_CONVERSATION_MODEL_READY", event_names)
                    self.assertIn("LOCAL_CONVERSATION_GENERATION_STARTED", event_names)
                    self.assertIn("LOCAL_CONVERSATION_GENERATION_COMPLETED", event_names)

    # -----------------------------------------------------------------------
    # 9. CLI Setup & Smoke Test
    # -----------------------------------------------------------------------

    def test_23_cli_setup_flag_invokes_setup(self):
        """23. setup_model handles network and file verification cleanly."""
        runtime = LocalConversationRuntime(model_path="/fake/path")
        with patch.object(runtime, "has_model_artifacts", return_value=True):
            ok = runtime.setup_model()
            self.assertTrue(ok)

    def test_24_smoke_test_method_executable(self):
        """24. smoke_test executes generation and returns output."""
        runtime = LocalConversationRuntime(model_path="/fake/path")
        with patch.object(runtime, "initialize", return_value=True):
            with patch.object(runtime, "generate", return_value="An event loop is a queue runner."):
                out = runtime.smoke_test("What is an event loop?")
                self.assertIn("event loop", out)


if __name__ == "__main__":
    unittest.main()
