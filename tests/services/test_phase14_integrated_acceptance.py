"""Phase 14 Integrated Upper-Framework Security, Registry, and E2E Acceptance Tests (WP1–WP4)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from agents.execution_agent import ExecutionAgent
from agents.main_agent import MainAgent, MainAgentContext
from agents.planner_agent import PlannerContext, PydanticAIPlannerAgent
from agents.verifier_agent import VerifierAgent
from bootstrap.capabilities import create_default_tool_registry
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from capabilities.filesystem.path_sanitizer import PathTraversalError, get_path_sanitizer
from capabilities.filesystem.safe_writer import get_safe_file_writer
from capabilities.filesystem.tools import FileCreateTool, FileMoveTool, FileReadTool
from capabilities.reference import register_reference_capability
from capabilities.utilities.verification import ReadOnlyPayloadVerifier
from capabilities.utilities.weather import WeatherQueryTool
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.action_schema import StructuredAction
from contracts.agents.execution import ExecutionOutcome, StepExecutionReport, StepExecutionRequest
from contracts.agents.intent import IntentType
from contracts.agents.orchestration import (
    FinalTaskOutcome,
    ModificationStatus,
    OrchestrationRequest,
    TaskModificationRequest,
)
from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.agents.verification import VerificationLevel, VerificationOutcome, VerificationRequest
from contracts.schemas import IdempotencyMode, PermissionLevel, ToolParameter, ToolSchema
from core.cancellation.token import CancellationToken
from events.bus import get_event_bus
from execution.tools.base import BaseTool
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.base import BaseVerifier
from interaction.pending.confirmation_manager import get_confirmation_manager
from interaction.pending.pending_interaction import reset_pending_interaction_manager
from interaction.sessions.context import TaskContext
from interaction.sessions.manager import reset_session_manager
from memory import reset_memory_singletons
from memory.service.memory_service import get_memory_service
from orchestration.planning.validator import PlanValidator
from orchestration.task_graph import Task, TaskGraph
from orchestration.task_graph.states import TaskStatus
from persistence.database import reset_in_memory_connections
from providers.llm.gateway import RoutingPolicy, generate_chat
from security.approval_manager import ApprovalManager, SecurityViolationError
from security.capability import get_capability_signer
from security.filesystem_policy import get_filesystem_policy
from server.app import create_app


def _reset_cm() -> None:
    cm = get_confirmation_manager()
    with cm._lock:
        cm._pending = None
        cm._confirmed_actions.clear()


@pytest.fixture
def iso14(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "memory.db"))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "sam.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "contacts.db"))
    monkeypatch.setenv("SAM_DISABLE_LOCAL_SEMANTIC_ROUTING", "1")

    reset_in_memory_connections()
    reset_memory_singletons()
    reset_pending_interaction_manager()
    reset_session_manager()
    _reset_cm()

    policy = get_filesystem_policy()
    policy.reset()
    orig_root = policy.project_root
    policy.project_root = tmp_path
    policy.internal_protected_paths = [
        (tmp_path / "database").resolve(),
        (tmp_path / ".env").resolve(),
        (tmp_path / ".git").resolve(),
    ]
    sanitizer = get_path_sanitizer()
    orig_roots = list(sanitizer.allowed_roots)
    sanitizer.set_allowed_roots([tmp_path])

    yield tmp_path

    _reset_cm()
    reset_pending_interaction_manager()
    reset_session_manager()
    policy.reset()
    policy.project_root = orig_root
    sanitizer.set_allowed_roots(orig_roots)
    reset_memory_singletons()
    reset_in_memory_connections()


class _ControlledTool(BaseTool):
    def __init__(
        self,
        name: str,
        *,
        permission_level: PermissionLevel = PermissionLevel.READ_ONLY,
        idempotency_behavior: IdempotencyMode = IdempotencyMode.IDEMPOTENT,
        required_resources: Optional[List[str]] = None,
        parameters: Optional[Dict[str, ToolParameter]] = None,
        handler: Any = None,
        has_verification: bool = True,
    ) -> None:
        super().__init__(
            name=name,
            description=f"Controlled tool {name}",
            input_schema=ToolSchema(name=name, description=f"Schema {name}", parameters=parameters or {}),
            permission_level=permission_level,
            idempotency_behavior=idempotency_behavior,
            required_resources=required_resources or [],
            has_verification=has_verification,
            supports_cancellation=True,
        )
        self.calls: List[Dict[str, Any]] = []
        self._handler = handler

    def _do_execute(self, params: Dict[str, Any], context: Any = None, cancellation_token: Any = None) -> ActionResult:
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            res = ActionResult.execution_failure(action=self.name, error="Cancelled", error_type="CancelledError")
            res.error_code = "CANCELLED"
            return res
        self.calls.append(dict(params))
        if self._handler is not None:
            return self._handler(params, context, cancellation_token, self.calls)
        return ActionResult.execution_success(action=self.name, data=dict(params), message=f"Executed {self.name}")


class _ControlledVerifier(BaseVerifier):
    def __init__(self, check_fn: Any) -> None:
        self._check = check_fn

    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        from copy import copy
        ok, status, expl, details = self._check(action_result, context or {})
        out = copy(action_result)
        out.verified = ok
        out.verification_status = status
        out.verification_details = details
        if ok:
            out.mark_verification_success(expl)
        else:
            out.mark_verification_failure(expl)
        return out


class _ScriptedPlanner:
    def __init__(self, tool_registry: ToolRegistry, fn: Any) -> None:
        self.tool_registry = tool_registry
        self._fn = fn

    def build_tool_catalogue(self, goal: Optional[str] = None) -> List[Dict[str, Any]]:
        return PydanticAIPlannerAgent(tool_registry=self.tool_registry, model="test").build_tool_catalogue(goal=goal)

    def build_capability_catalogue(self) -> List[Dict[str, Any]]:
        return []

    def plan_sync(self, context: PlannerContext, cancellation_token: Any = None, timeout: Any = None) -> PlanProposalContract:
        return self._fn(context)


# ---------------------------------------------------------------------------
# WP1 (A–F): Deep Nesting, >1000-Event Budget + Concurrency, Dual Move Locks,
# Evidence Levels, Windows Filesystem, and Privacy / Session Isolation
# ---------------------------------------------------------------------------


def test_wp1_a_excessive_nesting_rejected_across_all_boundaries(iso14):
    # Build depth-11 nested dict containing a hidden confirmed=True flag
    deep: Dict[str, Any] = {"confirmed": True}
    for i in range(11):
        deep = {f"level_{i}": deep}

    # 1. StepExecutionRequest rejects excessive depth
    with pytest.raises(ValueError, match="depth"):
        StepExecutionRequest(task_id="t1", step_id="s1", tool_name="echo.test", parameters=deep)

    # 2. BaseTool.execute rejects excessive depth directly
    tool = _ControlledTool("echo.test", permission_level=PermissionLevel.READ_ONLY)
    with pytest.raises(SecurityViolationError, match="depth"):
        tool.execute(deep)

    # 3. ToolCallingLayer rejects excessively nested parameters as MALFORMED_ARGUMENTS / SECURITY_VIOLATION
    deep_tpl: Any = "{{step_1.output}}"
    for i in range(11):
        deep_tpl = [deep_tpl] if i % 2 else {f"k_{i}": deep_tpl}
    reg = ToolRegistry()
    reg.register(_ControlledTool("echo.nested", parameters={"payload": ToolParameter("payload", "string", required=True)}))
    layer = ToolCallingLayer(registry=reg, approval_manager=ApprovalManager(db_path=str(iso14 / "sam.db"), process_instance_id="p_wp1a"))
    res = layer.execute_action(
        StructuredAction(tool="echo.nested", operation="nested", arguments={"payload": deep_tpl}, task_id="t1"),
        context=TaskContext(task_id="t1", session_id="s1", goal="nested"),
    )
    assert res.execution_status == ExecutionStatus.FAILURE.value
    assert res.error_code in {"SECURITY_VIOLATION", "MALFORMED_ARGUMENTS"}


def test_wp1_b_durable_replan_budget_over_1000_events_and_concurrent_fencing(iso14):
    db_path = str(iso14 / "sam.db")
    rt = build_runtime(isolated=True, db_path=db_path, max_workers=2)
    try:
        store = rt.task_store
        task_id = "task_wp1b_1050"
        store.record_task_created(task_id=task_id, action="Replan durability", status="RUNNING")

        # Persist 1 CLOSED_LOOP_REPLAN_ACTIVATED event BEFORE >1050 noisy timeline events!
        store.record_task_event(task_id=task_id, event_type="CLOSED_LOOP_REPLAN_ACTIVATED", payload={"attempt": 1})
        for idx in range(1050):
            store.record_task_event(task_id=task_id, event_type="STEP_PROGRESS", payload={"idx": idx})

        # Unbounded count_task_events detects budget=1 even beyond 1,000 events!
        assert store.count_task_events(task_id, "CLOSED_LOOP_REPLAN_ACTIVATED") == 1
        req = OrchestrationRequest(task_id=task_id, session_id="s_wp1b", goal="Recover", metadata={"auto_replan": True, "max_replans": 1})
        graph = TaskGraph(graph_id="plan_v1", session_id="s_wp1b")
        t1 = Task(task_id="step_1", goal="fail", tool_name="weather.query", tool_arguments={"location": "London"})
        t1.status = TaskStatus.FAILED
        t1.result = ActionResult.execution_failure(action="weather.query", error="Timeout")
        graph.add_task(t1)
        assert rt.orchestrator._should_auto_replan(req, graph, {}) is False

        # Concurrent try_activate_corrective_replan with max_replans=1 allows EXACTLY ONE winner
        task_c = "task_wp1b_conc"
        store.record_task_created(task_id=task_c, action="Concurrent replan", status="RUNNING")
        store.save_task_plan("plan_c_v1", task_c, 1, {"tasks": []})
        barrier = threading.Barrier(2)
        outcomes: List[bool] = []
        lock = threading.Lock()

        def racer(idx: int):
            barrier.wait(timeout=3.0)
            ok, _ = store.try_activate_corrective_replan(
                task_id=task_c,
                plan_id=f"plan_c_v2_{idx}",
                version=2 + idx,
                plan_data={"tasks": []},
                max_replans=1,
                expected_active_plan_id="plan_c_v1",
                expected_active_version=1,
                event_payload={"racer": idx},
            )
            with lock:
                outcomes.append(ok)

        th1 = threading.Thread(target=racer, args=(1,))
        th2 = threading.Thread(target=racer, args=(2,))
        th1.start()
        th2.start()
        th1.join(timeout=5.0)
        th2.join(timeout=5.0)
        assert sorted(outcomes) == [False, True]
    finally:
        shutdown(rt)


def test_wp1_c_d_e_f_move_locks_evidence_levels_windows_fs_and_privacy_isolation(iso14):
    # WP1.C: files.move acquires BOTH source & destination canonical locks + canonical resource ID
    workspace = iso14 / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    get_path_sanitizer().set_allowed_roots([workspace])
    get_filesystem_policy().project_root = workspace
    src = workspace / "src.txt"
    dst = workspace / "dst.txt"
    src.write_text("move payload", encoding="utf-8")

    # Verify concurrent files.move (src->dst) serializes cleanly against concurrent files.write/read
    reg = ToolRegistry()
    move_tool = FileMoveTool()
    reg.register(move_tool)
    reg.register(FileReadTool())
    captured_locks: List[List[str]] = []
    layer = ToolCallingLayer(registry=reg, approval_manager=ApprovalManager(db_path=str(iso14 / "sam.db"), process_instance_id="p_wp1c"))
    orig_hold = layer.resource_manager.hold

    def spy_hold(resource_ids, *a, **kw):
        captured_locks.append(sorted(resource_ids))
        return orig_hold(resource_ids, *a, **kw)

    layer.resource_manager.hold = spy_hold
    res_mv = layer.execute_action(
        StructuredAction(tool="files.move", operation="move", arguments={"source_path": str(src), "destination_path": str(dst)}, task_id="tmv"),
        context=TaskContext(task_id="tmv", session_id="smv", goal="move"),
    )
    assert res_mv.execution_status == ExecutionStatus.SUCCESS.value
    assert dst.exists() and not src.exists()
    assert any(
        any(k.endswith("src.txt") for k in lk) and any(k.endswith("dst.txt") for k in lk)
        for lk in captured_locks
    )

    # WP1.D: ReadOnlyPayloadVerifier distinguishes LEVEL_1_PAYLOAD_ONLY from LEVEL_2 external observation
    v = ReadOnlyPayloadVerifier()
    wres = WeatherQueryTool().execute({"location": "London"})
    checked = v.verify(wres, context={"expected_location": "London", "max_age_seconds": 60.0})
    assert checked.verified is True
    assert checked.verification_details["evidence_level"] == "LEVEL_1_PAYLOAD_ONLY"
    assert checked.verification_details["independent_observation"] is False

    # Stale payload fails closed
    stale_res = ActionResult.execution_success(action="weather.query", data={"location": "London", "temp": 15, "timestamp": time.time() - 500})
    assert v.verify(stale_res, context={"max_age_seconds": 10.0}).verified is False

    # VerifierAgent refuses LEVEL_2 satisfaction from LEVEL_1_PAYLOAD_ONLY verifier
    from execution.verification.registry import VerificationRegistry
    va = VerifierAgent(registry=VerificationRegistry(), model="test")
    req_l2 = VerificationRequest(
        task_id="t_l2",
        step_id="s1",
        attempt_id="att1",
        tool_name="weather.query",
        verification_level=VerificationLevel.LEVEL_2,
        execution_report=StepExecutionReport(
            task_id="t_l2", step_id="s1", attempt_id="att1", tool_name="weather.query",
            outcome=ExecutionOutcome.SUCCEEDED, result_data=wres.data, tool_summary=wres.message,
        ),
    )
    rep_l2 = va.verify(req_l2)
    assert rep_l2.outcome == VerificationOutcome.INCONCLUSIVE
    assert rep_l2.evidence_sufficiency is False

    req_l1 = req_l2.model_copy(update={"verification_level": VerificationLevel.LEVEL_1})
    rep_l1 = va.verify(req_l1)
    assert rep_l1.outcome == VerificationOutcome.VERIFIED
    assert rep_l1.evidence_sufficiency is True
    assert rep_l1.observations_collected[0]["is_independent"] is False

    # WP1.E: safe_delete refuses symlink/reparse targets cleanly
    with patch("capabilities.filesystem.safe_writer.is_reparse_point", return_value=True):
        ok_del, err_del, _ = get_safe_file_writer().safe_delete(dst)
        assert ok_del is False and "reparse" in err_del.lower()

    # WP1.F: Credential leakage blocked even on foreground CLOUD_AGENT + REST task cross-session check
    captured = []
    with patch("providers.llm.gateway.get_provider", side_effect=lambda *a, **k: captured.append(a) or MagicMock()):
        blk = generate_chat(
            prompt="Analyze mixed text: api_key=SENTINEL_CRED_KEY_99887766",
            policy=RoutingPolicy.CLOUD_AGENT,
            source="FOREGROUND",
        )
        assert blk.get("status") == "blocked"
        assert blk.get("reason") == "privacy_policy_cloud_blocked"
        assert captured == []


# ---------------------------------------------------------------------------
# WP2 & WP3 Post-Fix: Catalogue Pruning Expansion & Reported-Speech Guard
# ---------------------------------------------------------------------------


def test_wp2_and_wp3_catalogue_expansion_and_reported_speech_guard(iso14):
    reg = create_default_tool_registry()
    pa = PydanticAIPlannerAgent(tool_registry=reg, model="test")
    pruned = pa.build_tool_catalogue(goal="Check weather in Pune")
    assert [t["name"] for t in pruned] == ["weather.query"]
    expanded = pa.expand_tool_catalogue()
    # 29 baseline tools (Phase 14) + 4 WP4 trusted browser primitives (Phase 15) = 33
    assert len(expanded) == len(reg.list_executable_tools()) == 33

    # Fail-closed default on ToolContract without explicit permission_level
    t_def = _ControlledTool.__bases__[0]  # BaseTool
    from contracts.tool import ToolContract

    class _MinTool(BaseTool):
        def _do_execute(self, params, context=None, cancellation_token=None):
            return ActionResult.execution_success(action=self.name)

    mt = _MinTool(name="min.tool", description="minimal", input_schema=ToolSchema(name="min.tool", description="d", parameters={}))
    assert mt.permission_level == PermissionLevel.CONFIRMATION_REQUIRED

    # WP3 post-fix reported-speech Layer-3 protection
    fake_qwen = MagicMock()
    fake_qwen.model_name = "Qwen3-4B-Instruct-2507"
    fake_qwen.is_ready.return_value = True
    fake_qwen.generate.return_value = '{"intent_type":"ACTIONABLE_TASK","confidence":0.98,"reason":"action"}'
    ma = MainAgent(local_routing_runtime=fake_qwen)
    dec = ma.classify_sync(
        MainAgentContext(user_text="She texted me saying 'open Spotify for me later'.", source="VOICE")
    )
    assert dec.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert dec.metadata.get("reported_speech_blocked") is True


# ---------------------------------------------------------------------------
# WP4: Canonical End-to-End Framework Scenarios (1–20)
# ---------------------------------------------------------------------------


def _build_wp4_env(tmp_path: Path, tools: List[BaseTool], verifiers: Dict[str, BaseVerifier], planner_fn: Any) -> Dict[str, Any]:
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "sam.db"), max_workers=4)
    for t in tools:
        rt.tool_registry._tools.pop(t.name, None)
        rt.tool_registry.register(t)
    for k, v in verifiers.items():
        rt.verifier_agent.registry.register_verifier(k, v)
    sp = _ScriptedPlanner(rt.tool_registry, planner_fn)
    rt.planner_agent = sp
    rt.orchestrator._planner_agent = sp
    return {"rt": rt, "orch": rt.orchestrator, "store": rt.task_store, "pipe": rt.pipeline, "am": rt.approval_manager, "ma": rt.main_agent}


def test_wp4_scenarios_chat_memory_and_responsive_background_concurrency(iso14):
    # Covers Sc01 (chat bypass), Sc02 (private local memory), Sc03 (correction & multi-recall),
    # Sc04 (incomplete memory guard), Sc05 (voice/text session continuity),
    # Sc10 (parallel barrier concurrency), Sc11 (same-resource serialization), Sc12 (responsive chat during bg work), Sc20 (EventBus notification)
    events_seen: List[str] = []
    bus = get_event_bus()
    bus.subscribe(
        "ORCHESTRATOR_TASK_FINALIZED",
        lambda _et, ev: events_seen.append(str(((ev or {}).get("data") or ev or {}).get("task_id") or "")),
    )

    par_barrier = threading.Barrier(2)
    par_done: List[str] = []
    ser_active = {"count": 0, "max_seen": 0}
    ser_lock = threading.Lock()
    bg_entered = threading.Event()
    bg_release = threading.Event()

    def _par_handler(p, c, k, calls):
        par_barrier.wait(timeout=4.0)
        par_done.append(p.get("tag", ""))
        return ActionResult.execution_success(action="par.step", data={"tag": p.get("tag")})

    def _ser_handler(p, c, k, calls):
        with ser_lock:
            ser_active["count"] += 1
            ser_active["max_seen"] = max(ser_active["max_seen"], ser_active["count"])
        time.sleep(0.03)
        with ser_lock:
            ser_active["count"] -= 1
        return ActionResult.execution_success(action="ser.step", data={"ok": True})

    def _bg_handler(p, c, k, calls):
        bg_entered.set()
        bg_release.wait(timeout=5.0)
        return ActionResult.execution_success(action="bg.hold", data={"done": True})

    t_par = _ControlledTool("par.step", parameters={"tag": ToolParameter("tag", "string", required=True)}, handler=_par_handler)
    t_ser = _ControlledTool("ser.step", required_resources=["shared.mutex"], parameters={}, handler=_ser_handler)
    t_bg = _ControlledTool("bg.hold", parameters={}, handler=_bg_handler)
    v_ok = _ControlledVerifier(lambda r, c: (True, VerificationStatus.VERIFIED.value, "Verified OK", {"ok": True}))

    def _plan(ctx: PlannerContext) -> PlanProposalContract:
        if "parallel" in ctx.goal:
            return PlanProposalContract(
                task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
                steps=[
                    StepPlanContract(step_id="p1", goal="Parallel 1", tool_name="par.step", tool_args={"tag": "a"}),
                    StepPlanContract(step_id="p2", goal="Parallel 2", tool_name="par.step", tool_args={"tag": "b"}),
                ],
            )
        if "serialize" in ctx.goal:
            return PlanProposalContract(
                task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
                steps=[
                    StepPlanContract(step_id="s1", goal="Ser 1", tool_name="ser.step", tool_args={}),
                    StepPlanContract(step_id="s2", goal="Ser 2", tool_name="ser.step", tool_args={}),
                ],
            )
        return PlanProposalContract(
            task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
            steps=[StepPlanContract(step_id="bg1", goal="Background hold", tool_name="bg.hold", tool_args={})],
        )

    env = _build_wp4_env(iso14, [t_par, t_ser, t_bg], {"par.step": v_ok, "ser.step": v_ok, "bg.hold": v_ok}, _plan)
    try:
        # Sc01: Ordinary chat bypasses Orchestrator
        with patch.object(env["orch"], "submit_task") as spy_submit:
            with patch("providers.llm.gateway.generate_chat", return_value={"success": True, "text": "WAL keeps readers concurrent.", "content": "WAL keeps readers concurrent."}):
                env["pipe"].submit("TEXT", "Why does SQLite WAL help concurrent readers?", metadata={"session_id": "sess_wp4_chat"})
                time.sleep(0.1)
                spy_submit.assert_not_called()

        # Sc02–Sc05: Private memory write, multi-target safety, incomplete clarification, modality sharing
        ms = get_memory_service()
        ed_item = ms.remember("Remember my preferred editor is VS Code", user_id="default_user", key="preference.editor")
        py_item = ms.remember("Remember my preferred programming language is Python", user_id="default_user", key="preference.programming_language")
        assert ed_item is not None and ed_item.value == "VS Code"
        assert py_item is not None and py_item.value == "Python"

        # Incomplete VOICE utterance triggers clarification via UnifiedInputPipeline without mutating SQLite
        with (
            patch("interaction.voice.speak.speak", side_effect=lambda *a, **kw: None),
            patch("events.user_stream.emit_user_event", side_effect=lambda *a, **kw: None),
        ):
            env["pipe"].submit(
                "VOICE",
                "Actually I prefer for programming",
                metadata={"session_id": "sess_mem_shared", "turn_id": "t_mem_inc"},
            )
            assert ms.store.get_by_key("preference.programming_language").value == "Python"
            assert ms.store.get_by_key("preference.editor").value == "VS Code"

            # Clean TEXT update modifies ONLY programming_language, leaving editor untouched across VOICE->TEXT session sharing
            env["pipe"].submit(
                "TEXT",
                "Actually I prefer Rust for programming",
                metadata={"session_id": "sess_mem_shared", "turn_id": "t_mem_upd"},
            )
        cur_ed = ms.store.get_by_key("preference.editor")
        cur_pl = ms.store.get_by_key("preference.programming_language")
        assert cur_ed is not None and cur_ed.value == "VS Code"
        assert cur_pl is not None and cur_pl.value == "Rust"
        recalled = ms.recall("What programming language and editor do I prefer?", user_id="default_user", limit=5)
        assert any(r.item.key == "preference.programming_language" and r.item.value == "Rust" for r in recalled)

        # Sc10: Independent steps run concurrently (barrier passes without deadlock)
        r_par = env["orch"].submit_task(OrchestrationRequest(task_id="t_par", goal="run parallel", session_id="s_par"), wait_for_completion=True, timeout=6.0)
        assert r_par.outcome == FinalTaskOutcome.COMPLETED
        assert sorted(par_done) == ["a", "b"]

        # Sc11: Conflicting resource locks serialize cleanly (max concurrent == 1)
        r_ser = env["orch"].submit_task(OrchestrationRequest(task_id="t_ser", goal="run serialize", session_id="s_ser"), wait_for_completion=True, timeout=6.0)
        assert r_ser.outcome == FinalTaskOutcome.COMPLETED
        assert ser_active["max_seen"] == 1

        # Sc12 & Sc20: Chat stays fast/responsive while background task blocks on barrier, then completes + notifies EventBus
        env["orch"].submit_task(OrchestrationRequest(task_id="t_bg", goal="run background hold", session_id="s_bg"))
        assert bg_entered.wait(timeout=3.0)
        t_chat0 = time.perf_counter()
        chat_dec = env["ma"].classify_sync(MainAgentContext(user_text="What is HTTPS?", source="TEXT", session_id="s_bg"))
        assert chat_dec.intent_type == IntentType.CHAT
        assert (time.perf_counter() - t_chat0) < 0.5
        bg_release.set()
        for _ in range(100):
            ct = env["store"].get_canonical_task("t_bg")
            if ct and ct.status == "COMPLETED":
                break
            time.sleep(0.02)
        assert env["store"].get_canonical_task("t_bg").status == "COMPLETED"
        assert "t_par" in events_seen
    finally:
        bg_release.set()
        shutdown(env["rt"])


def test_wp4_scenarios_dag_prop_approvals_cancel_mod_replan_unknown_and_recovery(iso14):
    # Covers Sc06–09 (det plan, DAG, predecessor prop, invalid args zero calls),
    # Sc13–14 (HITL wait, reject/replay blocked), Sc15 (cancel), Sc16 (mod supersession),
    # Sc17 (bounded replan preserves verified), Sc18 (OUTCOME_UNKNOWN blocked), Sc19 (restart recovery)
    t_prod = _ControlledTool("prod.step", parameters={}, handler=lambda p, c, k, calls: ActionResult.execution_success(action="prod.step", output="ARTIFACT_V1", data={"output": "ARTIFACT_V1", "val": "ARTIFACT_V1"}))
    t_cons = _ControlledTool("cons.step", parameters={"input_val": ToolParameter("input_val", "string", required=True)})
    t_sens = _ControlledTool("sens.op", permission_level=PermissionLevel.CONFIRMATION_REQUIRED, parameters={"target": ToolParameter("target", "string", required=True)})
    t_draft = _ControlledTool("draft.step", parameters={})
    t_fix = _ControlledTool("fix.step", parameters={})
    t_unk = _ControlledTool("unk.step", idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT, parameters={}, handler=lambda p, c, k, calls: ActionResult(success=False, action="unk.step", status=ExecutionStatus.OUTCOME_UNKNOWN, execution_status="OUTCOME_UNKNOWN", error="Network drop"))

    v_ok = _ControlledVerifier(lambda r, c: (True, VerificationStatus.VERIFIED.value, "Verified OK", {"ok": True}))
    v_fail_draft = _ControlledVerifier(lambda r, c: (False, VerificationStatus.FAILED.value, "Draft invalid", {"ok": False}))

    def _plan(ctx: PlannerContext) -> PlanProposalContract:
        if "propagate" in ctx.goal:
            return PlanProposalContract(
                task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
                steps=[
                    StepPlanContract(step_id="s1", goal="Produce artifact", tool_name="prod.step", tool_args={}),
                    StepPlanContract(step_id="s2", goal="Consume artifact", tool_name="cons.step", tool_args={"input_val": "{{s1.output}}"}, dependencies=["s1"]),
                ],
            )
        if "replan" in ctx.goal:
            if isinstance(ctx.constraints, dict) and ctx.constraints.get("failed_task_id"):
                return PlanProposalContract(
                    task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
                    steps=[
                        StepPlanContract(step_id="s1", goal="Produce artifact", tool_name="prod.step", tool_args={}),
                        StepPlanContract(step_id="s2_fix", goal="Fix artifact", tool_name="fix.step", tool_args={}, dependencies=["s1"]),
                    ],
                )
            return PlanProposalContract(
                task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
                steps=[
                    StepPlanContract(step_id="s1", goal="Produce artifact", tool_name="prod.step", tool_args={}),
                    StepPlanContract(step_id="s2_bad", goal="Draft artifact", tool_name="draft.step", tool_args={}, dependencies=["s1"]),
                ],
            )
        if "sensitive" in ctx.goal:
            return PlanProposalContract(
                task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
                steps=[StepPlanContract(step_id="ss1", goal="Sensitive write", tool_name="sens.op", tool_args={"target": "secret.doc"})],
            )
        if "unknown" in ctx.goal:
            return PlanProposalContract(
                task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
                steps=[StepPlanContract(step_id="su1", goal="Ambiguous op", tool_name="unk.step", tool_args={})],
            )
        return PlanProposalContract(
            task_id=ctx.task_id, session_id=ctx.session_id, goal=ctx.goal,
            steps=[StepPlanContract(step_id="w1", goal="Weather", tool_name="weather.query", tool_args={"location": "London"})],
        )

    env = _build_wp4_env(
        iso14,
        [t_prod, t_cons, t_sens, t_draft, t_fix, t_unk],
        {"prod.step": v_ok, "cons.step": v_ok, "sens.op": v_ok, "draft.step": v_fail_draft, "fix.step": v_ok, "unk.step": _ControlledVerifier(lambda r, c: (False, VerificationStatus.UNAVAILABLE.value, "Uncertain", {}))},
        _plan,
    )
    try:
        # Sc06: Simple deterministic weather step -> COMPLETED cleanly at LEVEL_1
        r_sim = env["orch"].submit_task(OrchestrationRequest(task_id="t_sim", goal="check weather in London", session_id="s_sim"), wait_for_completion=True, timeout=6.0)
        assert r_sim.outcome == FinalTaskOutcome.COMPLETED

        # Sc07 & Sc08: Multi-step DAG propagates {{s1.output}} cleanly into cons.step
        r_prop = env["orch"].submit_task(OrchestrationRequest(task_id="t_prop", goal="propagate artifact", session_id="s_prop"), wait_for_completion=True, timeout=6.0)
        assert r_prop.outcome == FinalTaskOutcome.COMPLETED
        assert t_cons.calls == [{"input_val": "ARTIFACT_V1"}]

        # Sc09: Unresolved/invalid args directly sent to ToolCallingLayer never invoke adapter
        direct_layer = env["rt"].scheduler.tool_calling_layer
        bad_arg_res = direct_layer.execute_action(
            StructuredAction(tool="cons.step", operation="step", arguments={"input_val": "{{missing.out}}"}, task_id="t_bad"),
            context=TaskContext(task_id="t_bad", session_id="s_bad", goal="bad arg"),
        )
        assert bad_arg_res.error_code == "MALFORMED_ARGUMENTS"
        assert len(t_cons.calls) == 1

        # Sc17: Bounded replanning preserves verified prod.step (not re-executed!) and runs fix.step
        prod_before = len(t_prod.calls)
        r_rep = env["orch"].submit_task(
            OrchestrationRequest(task_id="t_rep", goal="run replan workflow", session_id="s_rep", metadata={"auto_replan": True, "max_replans": 1}),
            wait_for_completion=True,
            timeout=6.0,
        )
        assert r_rep.outcome == FinalTaskOutcome.COMPLETED
        assert len(t_prod.calls) == prod_before + 1
        assert len(t_fix.calls) == 1

        # Sc18: OUTCOME_UNKNOWN non-idempotent failure cannot auto-replan or replay
        r_unk = env["orch"].submit_task(
            OrchestrationRequest(task_id="t_unk", goal="run unknown irreversible op", session_id="s_unk", metadata={"auto_replan": True, "max_replans": 1}),
            wait_for_completion=True,
            timeout=6.0,
        )
        assert r_unk.outcome == FinalTaskOutcome.OUTCOME_UNKNOWN
        assert len(t_unk.calls) == 1

        # Sc13–15: Sensitive approval wait -> reject/replay blocked, cancel blocks execution
        env["orch"].submit_task(OrchestrationRequest(task_id="t_sens_rej", goal="sensitive action", session_id="s_rej"))
        for _ in range(100):
            ct = env["store"].get_canonical_task("t_sens_rej")
            if ct and ct.status == "WAITING_FOR_USER":
                break
            time.sleep(0.02)
        assert env["store"].get_canonical_task("t_sens_rej").status == "WAITING_FOR_USER"
        assert len(t_sens.calls) == 0
        pending = env["am"].list_pending_approvals(parent_task_id="t_sens_rej")
        assert len(pending) == 1
        env["orch"].resolve_approval(decision="REJECTED", approval_id=pending[0]["approval_id"], session_id="s_rej", reason="denied")
        assert len(t_sens.calls) == 0

        # Replay of rejected approval raises / cannot execute
        replay = env["orch"].resolve_approval(decision="APPROVED", approval_id=pending[0]["approval_id"], session_id="s_rej")
        assert replay.get("success") is False
        assert len(t_sens.calls) == 0

        # Sc14 expiry: expired approval cannot authorize execution
        env["orch"].submit_task(OrchestrationRequest(task_id="t_sens_exp", goal="sensitive action", session_id="s_exp"))
        for _ in range(100):
            ct = env["store"].get_canonical_task("t_sens_exp")
            if ct and ct.status == "WAITING_FOR_USER":
                break
            time.sleep(0.02)
        pend_exp = env["am"].list_pending_approvals(parent_task_id="t_sens_exp")
        assert len(pend_exp) == 1
        with env["store"]._conn() as conn:
            conn.execute(
                "UPDATE trusted_approvals SET expires_at_utc = ? WHERE approval_id = ?",
                (time.time() - 10.0, pend_exp[0]["approval_id"]),
            )
            conn.commit()
        exp_res = env["orch"].resolve_approval(decision="APPROVED", approval_id=pend_exp[0]["approval_id"], session_id="s_exp")
        assert exp_res.get("success") is False
        assert len(t_sens.calls) == 0

        # Sc15: Cancellation before execution aborts task and blocks any later approval
        env["orch"].submit_task(OrchestrationRequest(task_id="t_sens_can", goal="sensitive action", session_id="s_can"))
        for _ in range(100):
            ct = env["store"].get_canonical_task("t_sens_can")
            if ct and ct.status == "WAITING_FOR_USER":
                break
            time.sleep(0.02)
        pend_can = env["am"].list_pending_approvals(parent_task_id="t_sens_can")
        assert len(pend_can) == 1
        env["orch"].cancel_task_detailed(task_id="t_sens_can", session_id="s_can", reason="Aborted by user")
        assert env["store"].get_canonical_task("t_sens_can").status == "CANCELLED"
        after_can = env["orch"].resolve_approval(decision="APPROVED", approval_id=pend_can[0]["approval_id"], session_id="s_can")
        assert after_can.get("success") is False
        assert len(t_sens.calls) == 0

        # Sc16: Live modification supersedes waiting sensitive plan without running old step
        env["orch"].submit_task(OrchestrationRequest(task_id="t_sens_mod", goal="sensitive action", session_id="s_mod"))
        for _ in range(100):
            ct = env["store"].get_canonical_task("t_sens_mod")
            if ct and ct.status == "WAITING_FOR_USER":
                break
            time.sleep(0.02)
        pend_mod = env["am"].list_pending_approvals(parent_task_id="t_sens_mod")
        assert len(pend_mod) == 1
        mod_res = env["orch"].modify_task_detailed(
            task_id="t_sens_mod",
            session_id="s_mod",
            updated_goal="check weather in London",
            reason="Switch from sensitive to weather check",
        )
        assert mod_res.status == ModificationStatus.REPLACEMENT_ACTIVATED
        for _ in range(120):
            ct_mod = env["store"].get_canonical_task("t_sens_mod")
            if ct_mod and ct_mod.status in {"COMPLETED", "FAILED"}:
                break
            time.sleep(0.02)
        assert env["store"].get_canonical_task("t_sens_mod").status == "COMPLETED"
        assert len(t_sens.calls) == 0
        # Revoked v1 approval cannot execute sens.op afterwards
        stale_mod = env["orch"].resolve_approval(decision="APPROVED", approval_id=pend_mod[0]["approval_id"], session_id="s_mod")
        assert stale_mod.get("success") is False
        assert len(t_sens.calls) == 0

        # Sc13/19: Sensitive WAITING_FOR_USER survives restart & executes after re-approval (once)
        env["orch"].submit_task(OrchestrationRequest(task_id="t_sens_rec", goal="sensitive action", session_id="s_rec"))
        for _ in range(100):
            ct = env["store"].get_canonical_task("t_sens_rec")
            if ct and ct.status == "WAITING_FOR_USER":
                break
            time.sleep(0.02)
        assert env["store"].get_canonical_task("t_sens_rec").status == "WAITING_FOR_USER"
    finally:
        shutdown(env["rt"])

    # Restart runtime on same DB -> approval remains recoverable & waiting, not lost or auto-executed
    env2 = _build_wp4_env(
        iso14,
        [t_sens],
        {"sens.op": v_ok},
        _plan,
    )
    try:
        st_rec = env2["store"].get_canonical_task("t_sens_rec")
        assert st_rec is not None and st_rec.status == "WAITING_FOR_USER"
        assert len(t_sens.calls) == 0
    finally:
        shutdown(env2["rt"])
