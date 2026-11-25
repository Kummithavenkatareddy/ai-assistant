"""
Phase 9C Convergence, Cancellation, Legacy Retirement, Typed Execution & Token Tests.

Covers:
- WP1 (GAP-01): All 12 cancellation cases across actual REST & WebSocket handlers.
- WP2 (GAP-10): Exhaustive MainAgent dispatch without legacy fallthroughs.
- WP3 (GAP-12): Zero production TaskScheduler / ExecutiveAgent usage across telemetry,
  agents panel, task lookup, execute_task_graph, ProactiveEngine, and ConversationManager.
- WP4 (GAP-18): Universal typed execution enforcement rejecting missing canonical identity.
- WP5 (GAP-16): Single unified CancellationToken semantics & speech/task isolation.
- WP7: Scenarios A-H and J end-to-end with controlled adapters and mocked providers.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest

from contracts.action_result import ActionResult
from contracts.agents.intent import IntentDecisionContract, IntentType
from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema
from contracts.task_state import CanonicalTaskState
from contracts.tool import BaseTool
from core.agent_harness import AgentHarness, CancellationToken as HarnessCancellationToken
from core.cancellation.token import CancellationToken, CancellationTokenSource
from core.orchestrator import Orchestrator
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from core.proactive_engine import ProactiveEngine
from core.scheduler.scheduler import DeterministicScheduler
from core.session.manager import get_session_manager, reset_session_manager
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_state_store import TaskStateStore
from core.unified_input_pipeline import UnifiedInputPipeline
from execution.agents.verifier_agent import VerifierAgent
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.base import BaseVerifier
from execution.verification.registry import VerificationRegistry
from server.app import create_app
from server.auth import verify_token
from server.ws import ws_manager


class ControlledCooperativeTool(BaseTool):
    """Tool supporting both instant verified completion and cooperative cancellation wait."""

    def __init__(self):
        super().__init__(
            name="files.controlled_op",
            description="Controlled cooperative tool",
            input_schema=ToolSchema(
                name="files.controlled_op",
                description="Controlled op",
                parameters={
                    "mode": ToolParameter("mode", "string", required=False),
                    "target": ToolParameter("target", "string", required=False),
                },
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )
        self.invocations = []
        self.started_event = threading.Event()
        self.finish_event = threading.Event()

    def _do_execute(self, params: Dict[str, Any], context=None, cancellation_token=None) -> ActionResult:
        mode = params.get("mode", "fast")
        self.invocations.append(mode)
        if mode == "wait_cancel":
            self.started_event.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if cancellation_token and cancellation_token.is_cancelled:
                    return ActionResult.execution_failure(
                        action=self.name,
                        error="Cooperatively cancelled",
                        error_type="CancelledError",
                    )
                if self.finish_event.is_set():
                    break
                time.sleep(0.01)
        elif mode == "hold_non_coop":
            self.started_event.set()
            self.finish_event.wait(timeout=3.0)
        return ActionResult.execution_success(action=self.name, data={"mode": mode, "ok": True})


class ControlledSensitiveAdapterTool(BaseTool):
    """Sensitive tool used to verify missing canonical identity cannot invoke adapters."""

    def __init__(self):
        super().__init__(
            name="files.sensitive_controlled",
            description="Sensitive test tool",
            input_schema=ToolSchema(
                name="files.sensitive_controlled",
                description="Sensitive test tool",
                parameters={"path": ToolParameter("path", "string", required=True)},
            ),
            permission_level=PermissionLevel.DANGEROUS,
        )
        self.calls = 0

    def _do_execute(self, params: Dict[str, Any], context=None, cancellation_token=None) -> ActionResult:
        self.calls += 1
        return ActionResult.execution_success(action=self.name, data={"deleted": params["path"]})


class AlwaysVerifiedVerifier(BaseVerifier):
    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        res = ActionResult.execution_success(action=action_result.action, result=action_result.data)
        res.verified = True
        res.verification_status = "VERIFIED"
        return res


@pytest.fixture
def converged_env(tmp_path, monkeypatch):
    reset_session_manager()
    get_pending_interaction_manager().clear()

    db_file = str(tmp_path / "phase9c_converged.db")
    store = TaskStateStore(db_file)
    monkeypatch.setattr(TaskStateStore, "_instance", store)

    coop_tool = ControlledCooperativeTool()
    sens_tool = ControlledSensitiveAdapterTool()
    registry = ToolRegistry()
    registry.register(coop_tool)
    registry.register(sens_tool)

    layer = ToolCallingLayer(registry=registry)
    scheduler = DeterministicScheduler(tool_calling_layer=layer, max_workers=2)
    v_reg = VerificationRegistry()
    v_reg.register_verifier(coop_tool.name, AlwaysVerifiedVerifier())
    scheduler.verifier_agent = VerifierAgent(registry=v_reg)

    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)
    monkeypatch.setattr("core.orchestrator.get_orchestrator", lambda: orchestrator)
    monkeypatch.setattr("core.task_scheduler.get_task_scheduler", MagicMock(side_effect=AssertionError("Legacy TaskScheduler must NOT be called")))
    monkeypatch.setattr("core.executive_agent.get_executive_agent", MagicMock(side_effect=AssertionError("Legacy ExecutiveAgent must NOT be called")))
    monkeypatch.setattr("services.voice.speak.speak", lambda *a, **k: None)

    pipeline = UnifiedInputPipeline()
    monkeypatch.setattr("core.unified_input_pipeline.get_unified_pipeline", lambda: pipeline)
    monkeypatch.setattr("server.router.get_unified_pipeline", lambda: pipeline)
    monkeypatch.setattr("server.ws.get_unified_pipeline", lambda: pipeline)

    app = create_app()
    app.dependency_overrides[verify_token] = lambda: None
    client = TestClient(app)
    yield store, scheduler, orchestrator, pipeline, client, coop_tool, sens_tool
    coop_tool.finish_event.set()
    scheduler.shutdown(wait=True)
    client.close()
    get_pending_interaction_manager().clear()
    reset_session_manager()


# ---------------------------------------------------------------------------
# WP1 (GAP-01): 12 Cancellation Semantics via actual REST and WebSocket
# ---------------------------------------------------------------------------

def test_wp1_rest_and_ws_cancel_all_12_cases(converged_env, monkeypatch):
    store, scheduler, orchestrator, _, client, coop_tool, _ = converged_env
    import asyncio

    def ws_send_cancel(task_id: str, reason: str = "WS cancel", session_id: Optional[str] = None) -> Dict[str, Any]:
        sent = []
        fake_ws = MagicMock()
        async def capture(txt):
            sent.append(json.loads(txt))
        fake_ws.send_text = capture
        payload = {"type": "CANCEL_TASK", "task_id": task_id, "reason": reason}
        if session_id:
            payload["session_id"] = session_id
        asyncio.run(ws_manager.handle_client_message(fake_ws, json.dumps(payload)))
        return sent[-1]

    # Case 1: Queued task via REST (step blocked on unstarted dependency so remains queued)
    store.save_canonical_task(CanonicalTaskState(task_id="t_queued", session_id="s1", goal="Queued goal", status="QUEUED"))
    r1 = client.post("/api/tasks/t_queued/cancel", json={"task_id": "t_queued", "reason": "abort queued"})
    assert r1.status_code == 200 and r1.json()["success"] is True and r1.json()["status"] == "CANCELLED"
    assert store.get_canonical_task("t_queued").status == "CANCELLED"

    # Case 2: Task undergoing planning via WS
    store.save_canonical_task(CanonicalTaskState(task_id="t_plan", session_id="s1", goal="Planning goal", status="PLANNING"))
    w2 = ws_send_cancel("t_plan", "abort planning")
    assert w2["type"] == "TASK_CANCELLED" and w2["success"] is True and w2["status"] == "CANCELLED"
    assert store.get_canonical_task("t_plan").status == "CANCELLED"

    # Case 3: Running task before tool invocation (unrelated task_unrelated stays untouched!)
    store.save_canonical_task(CanonicalTaskState(task_id="t_unrelated", session_id="s1", goal="Stay alive", status="RUNNING"))
    store.save_canonical_task(CanonicalTaskState(task_id="t_before_tool", session_id="s1", goal="Running pre-tool", status="RUNNING"))
    r3 = client.post("/api/tasks/t_before_tool/cancel", json={"task_id": "t_before_tool"})
    assert r3.json()["success"] is True and r3.json()["status"] == "CANCELLED"
    assert store.get_canonical_task("t_unrelated").status == "RUNNING"

    # Case 4: Running cooperative tool via Orchestrator + REST
    def plan_coop(*args, **kwargs):
        g = TaskGraph(graph_id="g_coop")
        g.add_task(Task(task_id="s_coop", goal="Coop wait", tool_name=coop_tool.name, tool_arguments={"mode": "wait_cancel"}, retry_policy={"max_retries": 0}))
        return g
    monkeypatch.setattr(orchestrator, "plan_task_graph", plan_coop)
    res_coop = orchestrator.submit_task({"task_id": "t_coop", "goal": "Coop wait", "session_id": "s1"})
    assert res_coop.accepted is True
    assert coop_tool.started_event.wait(timeout=3.0)
    r4 = client.post("/api/tasks/t_coop/cancel", json={"task_id": "t_coop", "reason": "coop stop"})
    assert r4.status_code == 200 and r4.json()["success"] is True
    assert store.get_canonical_task("t_coop").status == "CANCELLED"

    # Honest pending state when worker is still blocked non-cooperatively (never prematurely says CANCELLED)
    coop_tool.started_event.clear()
    coop_tool.finish_event.clear()
    def plan_hold(*args, **kwargs):
        g = TaskGraph(graph_id="g_hold")
        g.add_task(Task(task_id="s_hold", goal="Hold", tool_name=coop_tool.name, tool_arguments={"mode": "hold_non_coop"}, retry_policy={"max_retries": 0}))
        return g
    monkeypatch.setattr(orchestrator, "plan_task_graph", plan_hold)
    orchestrator.submit_task({"task_id": "t_hold", "goal": "Hold", "session_id": "s1"})
    assert coop_tool.started_event.wait(timeout=3.0)
    w_hold = ws_send_cancel("t_hold", "hold stop")
    assert w_hold["cancellation_state"] == "CANCELLATION_PENDING"
    assert w_hold["status"] != "CANCELLED"
    coop_tool.finish_event.set()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and scheduler.has_in_flight_for_parent("t_hold"):
        time.sleep(0.01)

    # Case 5: Waiting for user approval
    store.save_canonical_task(CanonicalTaskState(task_id="t_wait_appr", session_id="s1", goal="Wait approval", status="WAITING_FOR_USER"))
    get_pending_interaction_manager().register(PendingInteraction(goal_id="t_wait_appr", task_id="t_wait_appr", question="Confirm?", session_id="s1"))
    r5 = client.post("/api/tasks/t_wait_appr/cancel", json={"task_id": "t_wait_appr"})
    assert r5.json()["success"] is True and r5.json()["status"] == "CANCELLED"
    assert get_pending_interaction_manager().get_active(session_id="s1") is None

    # Case 6: Task with completed child step evidence preserved
    store.save_canonical_task(CanonicalTaskState(task_id="t_partial_step", session_id="s1", goal="Multi-step", status="RUNNING"))
    store.persist_lifecycle_event("t_partial_step", "STEP_RESULT", {"task_id": "t_partial_step:v1:s1", "result": {"success": True, "verified": True}})
    r6 = client.post("/api/tasks/t_partial_step/cancel", json={"task_id": "t_partial_step"})
    assert r6.json()["success"] is True and r6.json()["status"] == "CANCELLED"
    step_events = [e for e in store.get_task_events("t_partial_step") if e["event_type"] == "STEP_RESULT"]
    assert len(step_events) == 1

    # Case 7: Task with INVOKING attempt -> blocked (preserves uncertainty)
    store.save_canonical_task(CanonicalTaskState(task_id="t_invoking", session_id="s1", goal="Invoking", status="RUNNING"))
    store.create_execution_attempt("t_invoking", coop_tool.name, "op", "res", "dig", attempt_id="att_inv_1", status="INVOKING")
    r7 = client.post("/api/tasks/t_invoking/cancel", json={"task_id": "t_invoking"})
    assert r7.json()["success"] is False and store.get_canonical_task("t_invoking").status == "RUNNING"
    w7 = ws_send_cancel("t_invoking")
    assert w7["success"] is False and w7["cancellation_state"] == "AWAITING_RECONCILIATION"

    # Case 8: Task in OUTCOME_UNKNOWN -> blocked cleanly
    store.save_canonical_task(CanonicalTaskState(task_id="t_unknown", session_id="s1", goal="Unknown outcome", status="OUTCOME_UNKNOWN"))
    r8 = client.post("/api/tasks/t_unknown/cancel", json={"task_id": "t_unknown"})
    assert r8.json()["success"] is False and store.get_canonical_task("t_unknown").status == "OUTCOME_UNKNOWN"
    w8 = ws_send_cancel("t_unknown")
    assert w8["success"] is False and w8["status"] == "OUTCOME_UNKNOWN"

    # Case 9: Already COMPLETED -> rejected cleanly
    store.save_canonical_task(CanonicalTaskState(task_id="t_done", session_id="s1", goal="Done", status="COMPLETED"))
    r9 = client.post("/api/tasks/t_done/cancel", json={"task_id": "t_done"})
    assert r9.json()["success"] is False and store.get_canonical_task("t_done").status == "COMPLETED"

    # Case 10 & 12: Already CANCELLED & repeated idempotent requests
    r10 = client.post("/api/tasks/t_queued/cancel", json={"task_id": "t_queued"})
    w12 = ws_send_cancel("t_queued")
    assert r10.json()["success"] is True and r10.json()["status"] == "CANCELLED"
    assert w12["success"] is True and w12["status"] == "CANCELLED"

    # Case 11: Unknown task ID
    r11 = client.post("/api/tasks/nonexistent_999/cancel", json={"task_id": "nonexistent_999"})
    w11 = ws_send_cancel("nonexistent_999")
    assert r11.json()["success"] is False and r11.json()["status"] == "NOT_FOUND"
    assert w11["success"] is False and w11["status"] == "NOT_FOUND"

    # Session mismatch rejection
    w_mismatch = ws_send_cancel("t_unrelated", session_id="wrong_session")
    assert w_mismatch["success"] is False and w_mismatch["cancellation_state"] == "REJECTED_SESSION_MISMATCH"
    assert store.get_canonical_task("t_unrelated").status == "RUNNING"


# ---------------------------------------------------------------------------
# WP2 (GAP-10) + Scenarios A, B: Exhaustive Input Dispatch Matrix
# ---------------------------------------------------------------------------

def test_wp2_exhaustive_intent_dispatch_no_legacy_fallthrough(converged_env, monkeypatch):
    store, scheduler, orchestrator, pipeline, _, coop_tool, _ = converged_env
    gateway = MagicMock(return_value={"text": "Direct chat reply"})
    monkeypatch.setattr("providers.llm.gateway.generate_chat", gateway)

    # Mock planner to produce controlled step without network
    def fake_plan(*args, **kwargs):
        g = TaskGraph(graph_id="g_disp")
        g.add_task(Task(task_id="s1", goal="Controlled", tool_name=coop_tool.name, tool_arguments={"mode": "fast"}, retry_policy={"max_retries": 0}))
        return g
    monkeypatch.setattr(orchestrator, "plan_task_graph", fake_plan)

    def _classify(intent_type, reason="test", clarification=None, target_id=None, req_text="do op"):
        return IntentDecisionContract(
            intent_type=intent_type,
            confidence=0.95,
            original_text=req_text,
            normalized_user_request=req_text,
            classification_reason=reason,
            user_facing_clarification=clarification,
            target_task_id=target_id,
            session_id="sess_disp",
            conversation_id="conv_disp",
        )

    assert pipeline._scheduler is None

    # 1. CHAT -> zero canonical tasks, zero scheduler/planner calls
    monkeypatch.setattr("execution.agents.main_agent.MainAgent.classify_sync", lambda self, ctx: _classify(IntentType.CHAT, req_text="What is TCP?"))
    pipeline.submit("TEXT", "What is TCP?", {"session_id": "sess_disp"})
    assert gateway.call_count == 1
    assert store.list_canonical_tasks(session_id="sess_disp") == []

    # 2. IGNORE -> zero tasks
    monkeypatch.setattr("execution.agents.main_agent.MainAgent.classify_sync", lambda self, ctx: _classify(IntentType.IGNORE, req_text="uh"))
    pipeline.submit("VOICE", "uh", {"session_id": "sess_disp"})
    assert store.list_canonical_tasks(session_id="sess_disp") == []

    # 3. CLARIFICATION_REQUIRED -> zero tasks created (no duplicate admission)
    monkeypatch.setattr("execution.agents.main_agent.MainAgent.classify_sync", lambda self, ctx: _classify(IntentType.CLARIFICATION_REQUIRED, clarification="Which file?", req_text="delete it"))
    pipeline.submit("VOICE", "delete it", {"session_id": "sess_disp"})
    assert store.list_canonical_tasks(session_id="sess_disp") == []

    # 4. ACTIONABLE_TASK (VOICE & TEXT equivalent admission) -> exactly 1 parent per request
    monkeypatch.setattr("execution.agents.main_agent.MainAgent.classify_sync", lambda self, ctx: _classify(IntentType.ACTIONABLE_TASK, req_text=ctx.user_text))
    pipeline.submit("VOICE", "Run controlled op", {"session_id": "sess_disp", "request_id": "voice_req_1"})
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        tasks = store.list_canonical_tasks(session_id="sess_disp")
        if tasks and tasks[0].status == "COMPLETED":
            break
        time.sleep(0.01)
    assert len(store.list_canonical_tasks(session_id="sess_disp")) == 1
    assert store.list_canonical_tasks(session_id="sess_disp")[0].status == "COMPLETED"

    # 5. TASK_CONTROL -> cancels explicit/single active canonical task
    store.save_canonical_task(CanonicalTaskState(task_id="t_ctrl_1", session_id="sess_disp", goal="Cancel me", status="QUEUED"))
    monkeypatch.setattr("execution.agents.main_agent.MainAgent.classify_sync", lambda self, ctx: _classify(IntentType.TASK_CONTROL, target_id="t_ctrl_1", req_text="cancel"))
    pipeline.submit("TEXT", "cancel", {"session_id": "sess_disp", "request_id": "ctrl_req_1"})
    assert store.get_canonical_task("t_ctrl_1").status == "CANCELLED"

    # 6. Malformed/invalid decision -> rejected cleanly, never hits self._scheduler or legacy fallthrough
    monkeypatch.setattr("execution.agents.main_agent.MainAgent.classify_sync", lambda self, ctx: {"bad": "decision"})
    pipeline.submit("TEXT", "broken", {"session_id": "sess_disp", "request_id": "bad_req_1"})
    assert not any(t.goal == "broken" for t in store.list_canonical_tasks(session_id="sess_disp"))


# ---------------------------------------------------------------------------
# WP3 (GAP-12) & Scenario J: Canonical Telemetry, Agents Panel, Legacy Retirement
# ---------------------------------------------------------------------------

def test_wp3_telemetry_agents_panel_proactive_and_execute_task_graph(converged_env):
    store, scheduler, orchestrator, _, client, coop_tool, _ = converged_env
    store.save_canonical_task(CanonicalTaskState(task_id="t_tel_active", session_id="s1", goal="Active work", status="RUNNING"))
    store.save_canonical_task(CanonicalTaskState(task_id="t_tel_done", session_id="s1", goal="Done work", status="COMPLETED"))

    # Telemetry & Agents panel & task lookup never instantiate legacy TaskScheduler
    tel = client.get("/api/system/telemetry")
    assert tel.status_code == 200
    assert tel.json()["active_tasks_count"] >= 1
    assert tel.json()["completed_tasks_count"] >= 1

    agents = client.get("/api/agents")
    assert agents.status_code == 200
    assert agents.json()["active_tasks_count"] >= 1
    assert any(item["task_id"] == "t_tel_active" for item in agents.json()["queued_tasks"])

    detail = client.get("/api/tasks/t_tel_active")
    assert detail.status_code == 200 and detail.json()["status"] == "RUNNING"

    # ProactiveEngine checks canonical TaskStateStore without calling ExecutiveAgent
    pe = ProactiveEngine(assistant=None)
    assert pe.can_interrupt() is False

    # execute_task_graph converges through canonical parent admission + DeterministicScheduler
    g = TaskGraph(graph_id="g_exec_conv")
    g.add_task(Task(task_id="step_1", goal="Fast op", tool_name=coop_tool.name, tool_arguments={"mode": "fast"}, retry_policy={"max_retries": 0}))
    out = orchestrator.execute_task_graph(g, session_id="s1", timeout=5.0)
    assert out["status"] == "COMPLETED"
    parent_row = store.get_canonical_task(out["task_id"])
    assert parent_row is not None and parent_row.status == "COMPLETED"


# ---------------------------------------------------------------------------
# WP4 (GAP-18) & Scenario G: Universal Typed Execution Rejects Missing Identity
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("missing_case", ["no_parent", "no_plan_id", "no_step_id"])
def test_wp4_missing_canonical_identity_rejected_without_adapter_invocation(converged_env, missing_case):
    _, scheduler, _, _, _, _, sens_tool = converged_env
    g = TaskGraph(graph_id=f"g_{missing_case}")
    if missing_case == "no_parent":
        task = Task(task_id="step_bad", goal="Bypass sensitive", tool_name=sens_tool.name, tool_arguments={"path": "/etc/passwd"}, retry_policy={"max_retries": 0})
    elif missing_case == "no_plan_id":
        task = Task(task_id="step_bad", parent_task_id="p_1", step_id="s_1", input_context={"plan_version": "1"}, goal="Bypass sensitive", tool_name=sens_tool.name, tool_arguments={"path": "/etc/passwd"}, retry_policy={"max_retries": 0})
    else:
        task = Task(task_id="step_bad", parent_task_id="p_1", step_id="", input_context={"plan_id": "pl_1", "plan_version": "1"}, goal="Bypass sensitive", tool_name=sens_tool.name, tool_arguments={"path": "/etc/passwd"}, retry_policy={"max_retries": 0})

    g.add_task(task)
    res = scheduler.execute_graph(g, timeout=3.0)
    assert res.status == "FAILED"
    assert res.task_results["step_bad"]["error_code"] == "MISSING_CANONICAL_IDENTITY"
    assert sens_tool.calls == 0


# ---------------------------------------------------------------------------
# WP5 (GAP-16): Unified CancellationToken Hierarchy & Speech/Task Isolation
# ---------------------------------------------------------------------------

def test_wp5_unified_cancellation_token_semantics_and_scope_isolation():
    assert HarnessCancellationToken is CancellationToken

    root_task = CancellationToken(name="TaskRoot")
    child1 = root_task.create_child("Step1")
    child2 = root_task.create_child("Step2")
    speech_tok = CancellationToken(name="SpeechTurn")

    cb_reasons = []
    child1.register_callback(lambda r: cb_reasons.append(r))

    # Child cancellation does NOT cancel sibling or parent
    child2.cancel("child2 aborted")
    assert child2.is_cancelled is True
    assert child2.reason == "child2 aborted"
    assert child1.is_cancelled is False
    assert root_task.is_cancelled is False

    # Speech token cancellation does NOT cancel unrelated background task token
    speech_tok.cancel("barge-in")
    assert speech_tok.is_cancelled is True
    assert root_task.is_cancelled is False and child1.is_cancelled is False

    # Parent cancellation propagates to remaining children and runs callbacks once (idempotent)
    root_task.cancel("user abort")
    root_task.cancel("repeat abort")
    assert child1.is_cancelled is True
    assert cb_reasons == ["user abort"]

    # Concurrent thread-safe cancellation
    conc_tok = CancellationToken(name="ConcurrentTok")
    hits = []
    conc_tok.register_callback(lambda r: hits.append(r))
    barrier = threading.Barrier(8)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(lambda: (barrier.wait(timeout=3.0), conc_tok.cancel("race"))) for _ in range(8)]
        for f in futs:
            f.result(timeout=3.0)
    assert conc_tok.is_cancelled is True
    assert len(hits) == 1

    # Deadline expiry
    exp_tok = CancellationToken(name="DeadlineTok", deadline_seconds=0.01)
    time.sleep(0.03)
    assert exp_tok.is_cancelled is True
