"""Phase 11C Adaptive Model Routing, Local Semantic Classification & Streaming Telemetry Tests."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agents._concurrency import AgentCapacityExceededError, BoundedAgentCallRunner
from agents.main_agent import MainAgent, MainAgentContext
from contracts.agents.intent import IntentType
from contracts.decision_routing import InteractionType
from core.latency_instrumentation import clear_metrics, get_stage_summary
from interaction.context.manager import ContextManager
from interaction.sessions.context import SessionContext
from providers.llm.factory import close_provider_sessions, get_provider
from providers.llm.gateway import RoutingPolicy, RoutingRole, generate_chat, resolve_policy_for_role
from providers.llm.local_conversation_provider import LocalConversationProvider
from persistence.task_state_store import TaskStateStore


def test_11c_conditional_hierarchy_local_semantic_and_cloud_escalation(tmp_path):
    """MainAgent tries L1 deterministic -> L2_LOCAL_SEMANTIC Qwen3-4B -> Cloud escalation on low confidence."""
    fake_qwen = MagicMock()
    fake_qwen.model_name = "Qwen3-4B-Instruct-2507"
    fake_qwen.is_ready.return_value = True
    fake_qwen.generate.return_value = '{"intent_type":"CHAT","confidence":0.91,"reason":"conceptual question"}'

    ma = MainAgent(
        task_store=TaskStateStore(db_path=str(tmp_path / "11c_route.db")),
        local_routing_runtime=fake_qwen,
        local_routing_confidence=0.75,
    )

    # 1. Layer 1 hits deterministically without invoking Qwen3-4B
    dec_l1 = ma.classify_sync(MainAgentContext(user_text="Open Spotify", turn_id="t_l1", source="VOICE"))
    assert dec_l1.intent_type == IntentType.ACTIONABLE_TASK
    assert dec_l1.metadata.get("layer") == "L1_DETERMINISTIC"
    assert dec_l1.metadata.get("turn_id") == "t_l1"
    fake_qwen.generate.assert_not_called()

    # 2. Ambiguous lexical-trap phrasing falls through L1 -> hits L2_LOCAL_SEMANTIC Qwen3-4B
    dec_local = ma.classify_sync(
        MainAgentContext(
            user_text="Do you think opening forty browser tabs slows down my laptop?",
            turn_id="t_l2_local",
            source="VOICE",
        )
    )
    assert dec_local.intent_type == IntentType.CHAT
    assert dec_local.metadata.get("layer") == "L2_LOCAL_SEMANTIC"
    assert dec_local.metadata.get("routing_model") == "Qwen3-4B-Instruct-2507"
    assert dec_local.metadata.get("turn_id") == "t_l2_local"
    assert fake_qwen.generate.call_count == 1

    # 3. Low confidence on local semantic routing escalates cleanly to Tier 2 Cloud SamGatewayModel
    fake_qwen.generate.return_value = '{"intent_type":"CHAT","confidence":0.42,"reason":"unsure"}'
    cloud_called = []

    async def fake_cloud(ctx, cancel_tok=None, timeout=None):
        cloud_called.append(ctx.turn_id)
        from contracts.agents.intent import IntentDecisionContract
        return IntentDecisionContract(
            intent_type=IntentType.ACTIONABLE_TASK,
            confidence=0.92,
            normalized_user_request=ctx.user_text,
            original_text=ctx.user_text,
            session_id=ctx.session_id,
            conversation_id=ctx.conversation_id,
            classification_reason="Cloud escalated",
            metadata={"layer": "L2_MODEL"},
        )

    ma._classify_with_model = fake_cloud
    dec_cloud = ma.classify_sync(
        MainAgentContext(user_text="Maybe set things up for the afternoon", turn_id="t_cloud", source="VOICE")
    )
    assert cloud_called == ["t_cloud"]
    assert dec_cloud.intent_type == IntentType.ACTIONABLE_TASK
    assert dec_cloud.metadata.get("layer") == "L2_MODEL"
    assert dec_cloud.metadata.get("turn_id") == "t_cloud"


def test_11c_streaming_instrumentation_fix_no_false_non_streaming():
    """Streaming chunks from LocalConversationProvider mark MODEL_FIRST_TOKEN and streamed=True cleanly."""
    class _FakeRuntime:
        model_name = "Qwen3-4B-Instruct-2507"
        active_device = "GPU"

        def is_ready(self):
            return True

        def generate(self, prompt, system_instruction=None, max_new_tokens=512, temperature=0.3, cancellation_token=None, streamer_callback=None):
            if callable(streamer_callback):
                streamer_callback("Hello ")
                streamer_callback("world.")
            return "Hello world."

    prov = LocalConversationProvider(runtime=_FakeRuntime())
    req_id = "req_11c_stream_1"
    clear_metrics()
    try:
        with patch("providers.llm.gateway.get_provider", return_value=prov):
            segments = []
            res = generate_chat(
                prompt="Say hi",
                policy=RoutingPolicy.CONVERSATIONAL,
                request_id=req_id,
                on_segment=segments.append,
            )
            assert res["success"] is True
            assert res["streamed"] is True
            report = get_stage_summary(req_id)
            assert "MODEL_FIRST_TOKEN" in report["stages"]
            assert "MODEL_COMPLETE" in report["stages"]
    finally:
        clear_metrics()


def test_11c_role_routing_privacy_fallback_and_http_session_lifecycle():
    """Role routing honors privacy_sensitive guard and pooled OpenRouter session closes cleanly."""
    assert resolve_policy_for_role(RoutingRole.CONVERSATIONAL_CHAT) == RoutingPolicy.CONVERSATIONAL
    assert resolve_policy_for_role(RoutingRole.TASK_PLANNING, privacy_sensitive=True) == RoutingPolicy.CONVERSATIONAL
    assert resolve_policy_for_role(RoutingRole.TASK_PLANNING, privacy_sensitive=False) == RoutingPolicy.CLOUD_AGENT

    fake_local = MagicMock()
    fake_local.chat.side_effect = RuntimeError("local down")
    with patch("providers.llm.gateway.get_provider", return_value=fake_local):
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test-fake"}):
            with pytest.raises(RuntimeError, match="local down"):
                generate_chat(
                    prompt="Private note",
                    policy=RoutingPolicy.CONVERSATIONAL,
                    privacy_sensitive=True,
                )

    p = get_provider("openrouter")
    assert hasattr(p, "close")
    closed = close_provider_sessions()
    assert closed >= 1


def test_11c_interactive_availability_under_saturated_background_load():
    """Interactive MainAgent turns still succeed when background worker slots are saturated."""
    runner = BoundedAgentCallRunner(max_workers=4, max_in_flight=8, interactive_reserved_slots=2)
    entered = threading.Event()
    release = threading.Event()
    bg_threads = []
    try:
        for _ in range(6):
            t = threading.Thread(
                target=lambda: runner.run_sync(
                    lambda: (entered.set(), release.wait(timeout=2.0))[1],
                    timeout_s=2.5,
                    operation_name="PlannerAgent.plan",
                    priority="background",
                ),
                daemon=True,
            )
            t.start()
            bg_threads.append(t)

        deadline = time.time() + 2.0
        while runner._background_semaphore._value > 0 and time.time() < deadline:
            time.sleep(0.01)

        with pytest.raises(AgentCapacityExceededError):
            runner.run_sync(lambda: "rejected_bg", timeout_s=0.1, operation_name="PlannerAgent.plan")

        release.set()
        for t in bg_threads:
            t.join(timeout=2.0)

        res = runner.run_sync(lambda: "interactive_fast", timeout_s=1.0, operation_name="MainAgent.classify_sync")
        assert res == "interactive_fast"
    finally:
        release.set()
        runner.shutdown(wait=False, cancel_futures=True)


def test_11c_voice_concise_policy_and_turn_id_propagation(tmp_path):
    """Voice CHAT gets concise spoken style unless depth explicitly requested; ContextPackage carries real turn_id."""
    agent = MainAgent(task_store=TaskStateStore(db_path=str(tmp_path / "11c_style.db")))
    dec = agent.classify_sync(MainAgentContext(user_text="What is virtual memory?", turn_id="turn_real_7", source="VOICE"))
    inter_dec = dec.to_interaction_decision()
    assert inter_dec.turn_id == "turn_real_7"

    cm = ContextManager()
    sess = SessionContext(session_id="sess_11c_style")
    turn = sess.create_turn(user_input="What is virtual memory?", turn_id="turn_real_7", source="VOICE")

    pkg_concise = cm.build(
        session_context=sess,
        turn_context=turn,
        interaction_decision=inter_dec,
        memory_provider=None,
        metadata={"source": "VOICE"},
    )
    assert pkg_concise.turn_id == "turn_real_7"
    assert pkg_concise.metadata.get("response_style") == "voice_concise"
    assert "1 to 3 natural spoken sentences" in (pkg_concise.instructions or "")

    turn_deep = sess.create_turn(user_input="Explain virtual memory in detail", turn_id="turn_real_8", source="VOICE")
    pkg_deep = cm.build(
        session_context=sess,
        turn_context=turn_deep,
        memory_provider=None,
        metadata={"source": "VOICE", "turn_id": "turn_real_8"},
    )
    assert pkg_deep.turn_id == "turn_real_8"
    assert pkg_deep.metadata.get("response_style") == "voice_detailed"
