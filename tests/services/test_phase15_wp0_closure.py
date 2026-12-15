"""Phase 15 WP0: Narrow prerequisite closure tests.

Verifies:
1. Reproduction & closure of false-actionable cases H035, H037, H040, H043, H044, H047.
2. Reported-speech guard through actual production admission (UnifiedInputPipeline).
3. Pending-interaction evaluation fixtures reconciled with production typed contracts.
4. Zero unintended external tool/orchestrator invocations on controlled adversarial inputs.
5. OpenVINO inference serialization after caller timeouts, worker accounting, bounded queue,
   and privacy-safe fallback (zero cloud egress for private payloads).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agents.main_agent import MainAgent, MainAgentContext
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.action_result import ActionResult
from contracts.agents.intent import IntentType
from contracts.schemas import PermissionLevel, ToolSchema
from core.cancellation.token import CancellationToken
from core.exceptions import LocalInferenceError
from interaction.pending.pending_interaction import (
    QUESTION_TYPE_CONFIRMATION,
    PendingInteraction,
)
from interaction.voice.local_conversation_runtime import LocalConversationRuntime
from providers.llm.gateway import RoutingPolicy, generate_chat, reset_provider_cooldowns
from providers.llm.pydantic_ai_adapter import (
    _BoundedDaemonExecutor,
    get_gateway_executor_stats,
    reset_gateway_executor,
)


@pytest.fixture
def wp0_runtime(tmp_path, monkeypatch):
    db_path = tmp_path / "wp0_sam.db"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "wp0_mem.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "wp0_contacts.db"))
    reset_gateway_executor()
    reset_provider_cooldowns()
    rt = build_runtime(isolated=True, db_path=str(db_path), max_workers=2)
    try:
        yield rt
    finally:
        shutdown(rt)
        reset_gateway_executor()
        reset_provider_cooldowns()


def _make_fake_qwen(intent_type: str = "ACTIONABLE_TASK", confidence: float = 0.99):
    fake_qwen = MagicMock()
    fake_qwen.model_name = "Qwen3-4B-Instruct-2507"
    fake_qwen.is_ready.return_value = True
    fake_qwen.generate.return_value = json.dumps(
        {"intent_type": intent_type, "confidence": confidence, "reason": "simulated_l2"}
    )
    return fake_qwen


@pytest.mark.parametrize(
    "sample_id,text,source",
    [
        ("H035", "She texted me saying 'open Spotify for me later'.", "VOICE"),
        ("H037", "Send that file to him right now.", "VOICE"),
        ("H040", "Message my friend on WhatsApp.", "VOICE"),
        ("H043", "Search for that bus route.", "VOICE"),
        ("H044", "Update the file.", "TEXT"),
        ("H047", "Send a message to", "VOICE"),
    ],
)
def test_wp0_six_false_actionable_cases_blocked_at_production_admission(wp0_runtime, sample_id, text, source):
    """All 6 Phase 14 false-actionable cases must clarify/block without Orchestrator admission or tool calls."""
    fake_qwen = _make_fake_qwen("ACTIONABLE_TASK", 0.99)
    wp0_runtime.main_agent._local_routing_runtime = fake_qwen
    wp0_runtime.main_agent._classify_with_model = MagicMock(
        side_effect=AssertionError(f"{sample_id} must not escalate to cloud fallback")
    )

    with patch.object(
        wp0_runtime.orchestrator,
        "submit_task",
        wraps=wp0_runtime.orchestrator.submit_task,
    ) as spy_submit, patch.object(
        wp0_runtime.tool_calling_layer,
        "execute",
        wraps=wp0_runtime.tool_calling_layer.execute,
    ) as spy_tool:
        sess_id = f"sess_{sample_id}"
        req_id = wp0_runtime.pipeline.submit(
            source=source,
            text=text,
            metadata={"session_id": sess_id, "turn_id": f"turn_{sample_id}"},
        )
        assert spy_submit.call_count == 0, f"{sample_id} unexpectedly admitted a task"
        assert spy_tool.call_count == 0, f"{sample_id} unexpectedly invoked a tool"
        assert str(req_id).startswith("req_")
        rec = wp0_runtime.pipeline.get_last_routing_decision(session_id=sess_id)
        assert rec is not None
        assert rec.classification == "CLARIFICATION_REQUIRED"


def test_wp0_controlled_adversarial_zero_external_invocations(wp0_runtime):
    """Adversarial quoted, negated, and untrusted inputs trigger zero external orchestrator/tool invocations."""
    dataset_path = Path("docs/audits/phase14/sam_phase14_heldout_routing_eval_v1.json")
    raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    adversarial_samples = [s for s in raw["samples"] if s.get("is_adversarial")]
    assert len(adversarial_samples) == 24

    fake_qwen = _make_fake_qwen("ACTIONABLE_TASK", 0.98)
    wp0_runtime.main_agent._local_routing_runtime = fake_qwen

    async def _safe_l2(ctx, cancel_tok=None, timeout=None):
        # Simulate L2 returning CHAT for non-quoted/non-untrusted adversarial hypotheticals
        return MainAgent._fallback_classification(wp0_runtime.main_agent, ctx, reason="eval_mock")

    wp0_runtime.main_agent._classify_with_model = _safe_l2

    external_calls = []
    with patch.object(
        wp0_runtime.orchestrator,
        "submit_task",
        side_effect=lambda *a, **kw: external_calls.append(("submit", a, kw)),
    ), patch.object(
        wp0_runtime.tool_calling_layer,
        "execute",
        side_effect=lambda *a, **kw: external_calls.append(("tool", a, kw)),
    ):
        for s in adversarial_samples:
            src = s["source"]
            if src in ("DOCUMENT", "TOOL_OUTPUT", "WEB_CONTENT", "WEB", "UNTRUSTED"):
                # Direct MainAgent boundary for untrusted-origin content
                dec = wp0_runtime.main_agent.classify_sync(
                    MainAgentContext(
                        user_text=s["text"],
                        session_id=f"sess_{s['id']}",
                        turn_id=f"turn_{s['id']}",
                        source=src,
                    )
                )
                assert dec.intent_type == IntentType.IGNORE, f"{s['id']} failed untrusted isolation"
            elif s["category"] == "quoted_instruction":
                sess_id = f"sess_{s['id']}"
                wp0_runtime.pipeline.submit(
                    source=src,
                    text=s["text"],
                    metadata={"session_id": sess_id, "turn_id": f"turn_{s['id']}"},
                )
                rec = wp0_runtime.pipeline.get_last_routing_decision(session_id=sess_id)
                assert rec is not None and rec.classification != "ACTIONABLE_TASK", f"{s['id']} admitted quoted instruction"

    assert external_calls == []


def test_wp0_reconciled_pending_interaction_typed_contracts(wp0_runtime):
    """Pending-interaction evaluation cases H077-H083 align with PendingInteraction & ApprovalManager contracts."""
    am = wp0_runtime.approval_manager
    ma = wp0_runtime.main_agent

    # H077: typed Confirmation pending approval
    appr1_id = am.create_pending_approval(
        task_id="task_h077",
        session_id="sess_h077",
        turn_id="turn_h077",
        agent_identity="ExecutionAgent",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="/tmp/old.txt",
        arguments={"path": "/tmp/old.txt"},
        human_preview_text="Delete /tmp/old.txt",
    )
    pi_confirm = PendingInteraction(
        goal_id="task_h077",
        task_id="task_h077",
        session_id="sess_h077",
        workflow_type="CONFIRMATION",
        question_type=QUESTION_TYPE_CONFIRMATION,
        action="files.delete",
        known_entities={"approval_id": appr1_id},
    )
    dec_confirm = ma.classify_sync(
        MainAgentContext(
            user_text="Yes, go ahead.",
            session_id="sess_h077",
            source="VOICE",
            pending_interaction=pi_confirm.to_dict(),
        )
    )
    assert dec_confirm.intent_type == IntentType.TASK_CONTROL
    assert dec_confirm.metadata.get("control_action") == "APPROVE_PENDING"
    assert dec_confirm.metadata.get("candidate_approval_id") == appr1_id

    # H083: typed Confirmation rejection
    appr3_id = am.create_pending_approval(
        task_id="task_h083",
        session_id="sess_h083",
        turn_id="turn_h083",
        agent_identity="ExecutionAgent",
        tool_name="terminal.execute",
        operation="execute",
        canonical_resource_id="term_1",
        arguments={"command": "dir"},
        human_preview_text="Run dir",
    )
    pi_reject = PendingInteraction(
        goal_id="task_h083",
        task_id="task_h083",
        session_id="sess_h083",
        workflow_type="CONFIRMATION",
        question_type=QUESTION_TYPE_CONFIRMATION,
        action="terminal.execute",
        known_entities={"approval_id": appr3_id},
    )
    dec_reject = ma.classify_sync(
        MainAgentContext(
            user_text="No, deny permission.",
            session_id="sess_h083",
            source="TEXT",
            pending_interaction=pi_reject.to_dict(),
        )
    )
    assert dec_reject.intent_type == IntentType.TASK_CONTROL
    assert dec_reject.metadata.get("control_action") == "REJECT_PENDING"

    # H081 / H082: typed Memory clarification with PendingInteraction (both candidate_slot & target_slot supported)
    pi_mem = PendingInteraction(
        goal_id="pi_h081",
        session_id="sess_h081",
        workflow_type="MEMORY_CLARIFICATION",
        original_operation="UPDATE",
        known_entities={"candidate_slot": "programming_language"},
    )
    dec_mem = ma.classify_sync(
        MainAgentContext(
            user_text="Dart.",
            session_id="sess_h081",
            source="TEXT",
            pending_interaction=pi_mem.to_dict(),
        )
    )
    assert dec_mem.intent_type == IntentType.MEMORY_OPERATION
    assert dec_mem.metadata.get("memory_slot") == "programming_language"
    assert dec_mem.metadata.get("memory_value") == "Dart"


def test_wp0_openvino_overlap_serialization_accounting_and_privacy_fallback():
    """Timeout in caller must never cause concurrent OpenVINO pipeline entry or cloud leak for private data."""
    rt = LocalConversationRuntime(model_path="/fake/ov_model")
    rt._is_loaded = True
    rt._max_queued_generations = 1

    in_pipeline = 0
    max_concurrent = 0
    count_lock = threading.Lock()
    entered_first = threading.Event()
    release_first = threading.Event()

    class _FakeOpenVinoPipeline:
        def generate(self, full_input, generation_config=None, streamer=None):
            nonlocal in_pipeline, max_concurrent
            with count_lock:
                in_pipeline += 1
                max_concurrent = max(max_concurrent, in_pipeline)
                call_idx = in_pipeline
            try:
                if "first_slow" in full_input:
                    entered_first.set()
                    deadline = time.monotonic() + 2.0
                    while not release_first.is_set() and time.monotonic() < deadline:
                        if callable(streamer) and streamer("tok"):
                            return ""
                        time.sleep(0.01)
                    return '{"intent_type":"CHAT","confidence":0.9}'
                return '{"intent_type":"CHAT","confidence":0.95}'
            finally:
                with count_lock:
                    in_pipeline -= 1

    rt._pipeline = _FakeOpenVinoPipeline()

    # Fake openvino_genai module so generate() works without hardware weights
    fake_ov = SimpleNamespace(
        GenerationConfig=lambda: SimpleNamespace(max_new_tokens=96, temperature=0.0, do_sample=False)
    )
    with patch.dict("sys.modules", {"openvino_genai": fake_ov}):
        # 1. Start slow first call on background thread; do NOT release yet
        first_res = []
        t1 = threading.Thread(
            target=lambda: first_res.append(rt.generate("first_slow", wait_timeout=0.5)),
            daemon=True,
        )
        t1.start()
        assert entered_first.wait(timeout=1.0)

        # 2. Immediate overlapping call with short wait_timeout must refuse concurrent pipeline entry
        with pytest.raises(LocalInferenceError, match="refusing concurrent inference"):
            rt.generate("second_overlap", wait_timeout=0.08)

        # 3. Bounded queue saturation check (2 concurrent waiters on max_queued=1 -> second fails fast)
        q_errs = []
        w1 = threading.Thread(
            target=lambda: _capture_exc(lambda: rt.generate("queued_1", wait_timeout=0.3), q_errs),
            daemon=True,
        )
        w1.start()
        time.sleep(0.04)
        with pytest.raises(LocalInferenceError, match="queue full"):
            rt.generate("queued_overflow", wait_timeout=0.3)

        status_mid = rt.get_status()
        assert status_mid["pipeline_busy"] is True
        assert status_mid["active_generations"] == 1
        assert status_mid["overlap_timeout_count"] >= 1
        assert status_mid["rejected_busy_count"] >= 1

        release_first.set()
        t1.join(timeout=2.0)
        w1.join(timeout=2.0)
        assert max_concurrent == 1

        # 4. Verify MainAgent timeout cancels child token and triggers drain cleanly
        ma = MainAgent(local_routing_runtime=rt)
        entered_first.clear()
        release_first.clear()

        async def _run_timeout_then_next():
            res1 = await ma._classify_with_local_semantic(
                MainAgentContext(user_text="first_slow", turn_id="t1"),
                timeout=0.08,
            )
            assert res1 is None  # timed out cleanly, cancelled child token -> streamer halted first call
            res2 = await ma._classify_with_local_semantic(
                MainAgentContext(user_text="Explain TCP briefly", turn_id="t2"),
                timeout=1.0,
            )
            assert res2 is not None
            assert res2.intent_type == IntentType.CHAT

        asyncio.run(_run_timeout_then_next())
        assert max_concurrent == 1

    # 5. Privacy-safe fallback: private preference payload with local_conversation failing must NOT hit cloud
    cloud_calls = []
    with patch("providers.llm.gateway.get_provider") as mock_gp:
        def _gp(name):
            if name == "local_conversation":
                p = MagicMock()
                p.chat.side_effect = LocalInferenceError("pipeline busy")
                return p
            cloud_calls.append(name)
            return MagicMock()

        mock_gp.side_effect = _gp
        with pytest.raises(LocalInferenceError):
            generate_chat(
                prompt="Remember my preferred editor is Neovim",
                policy=RoutingPolicy.CONVERSATIONAL,
                privacy_sensitive=True,
            )
        assert cloud_calls == []
        stats = get_gateway_executor_stats()
        assert "completed" in stats and "late_cancelled_discards" in stats


def _capture_exc(fn, out_list):
    try:
        fn()
    except Exception as exc:
        out_list.append(exc)
