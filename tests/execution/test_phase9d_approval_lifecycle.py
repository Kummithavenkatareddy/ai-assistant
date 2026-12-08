"""
SAM Phase 9D Comprehensive Acceptance & Security Suite (WP0-WP10 / Scenarios A-Q).

Verifies:
- WP0: Planning cancellation race guard & canonical identity consistency checks.
- WP1: End-to-end waiting state propagation & multi-step parent/child aggregation.
- WP2: Backward-compatible trusted_approvals schema migration & full identity/payload binding.
- WP3: Non-blocking suspension releasing scheduler worker, dispatch claim, and exclusive locks.
- WP4/WP5: Canonical REST, WebSocket & Orchestrator resolution with safe resumption through
  DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> ApprovalManager
  -> CapabilitySigner -> INVOKING -> controlled adapter -> VerifierAgent.
- WP6: Rejection, TTL expiry, idempotency, conflicting decision refusal, payload/session/plan
  tamper rejection, cancel-while-waiting, revoke/cancel-before-INVOKING, and INVOKING uncertainty guard.
- WP7: Bounded conversational approval routing, multi-approval ambiguity fail-closed, and untrusted
  source isolation.
- WP8: Durable crash recovery across planning, PENDING, APPROVED, PREPARING, INVOKING, and
  post-execution crash points.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient
import pytest

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.action_schema import StructuredAction
from contracts.agents.execution import ExecutionOutcome, StepExecutionReport, StepExecutionRequest
from contracts.agents.orchestration import FinalTaskOutcome, OrchestrationRequest
from contracts.task_graph import TaskGraphContract, TaskNode
from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema
from contracts.task_state import CanonicalTaskState
from execution.tools.base import BaseTool
from interaction.pending.confirmation_manager import ConfirmationManager, reset_confirmation_manager
from orchestration.orchestrator import Orchestrator
from execution.resources.resource_manager import ResourceManager
from orchestration.scheduling.scheduler import DeterministicScheduler
from interaction.sessions.manager import reset_session_manager
from orchestration.task_graph.states import TaskStatus
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from persistence.task_state_store import TaskStateStore
from interaction.input_pipeline import UnifiedInputPipeline
from agents.execution_agent import ExecutorContext, ExecutionAgent
from agents.main_agent import MainAgent, set_main_agent
from agents.verifier_agent import VerifierAgent
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.base import BaseVerifier
from execution.verification.registry import VerificationRegistry
from security.approval_manager import (
    ApprovalBindingMismatchError,
    ApprovalManager,
    canonicalize_arguments,
    compute_payload_sha256,
    reset_approval_manager,
)
from security.audit_ledger import SecurityAuditLedger
from security.capability import CapabilitySigner, reset_capability_signer
from server.app import create_app
from server.auth import set_session_token


class ControlledSensitiveOpTool(BaseTool):
    """Deterministic sensitive tool supporting fast success, exclusive locking, and crash-at-INVOKING probes."""

    def __init__(self, name: str = "files.controlled_sensitive", permission_level: PermissionLevel = PermissionLevel.CONFIRMATION_REQUIRED, required_resources: Optional[List[str]] = None):
        super().__init__(
            name=name,
            description="Controlled sensitive tool for Phase 9D verification",
            input_schema=ToolSchema(
                name=name,
                description="Controlled sensitive tool",
                parameters={
                    "target": ToolParameter("target", "string", required=True),
                    "mode": ToolParameter("mode", "string", required=False, default="ok"),
                },
            ),
            permission_level=permission_level,
            required_resources=required_resources or [],
        )
        self.invocations: List[Dict[str, Any]] = []
        self.started_event = threading.Event()
        self.release_event = threading.Event()
        self.release_event.set()
        self._lock = threading.Lock()

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        capability: Optional[Any] = None,
    ) -> ActionResult:
        mode = params.get("mode", "ok")
        target = params.get("target", "")
        with self._lock:
            self.invocations.append({"target": target, "mode": mode, "cap_used": bool(capability)})
        if mode == "hold_invoking":
            self.started_event.set()
            self.release_event.wait(timeout=5.0)
            return ActionResult.execution_success(action=self.name, data={"target": target, "mode": mode})
        if mode == "unknown":
            return ActionResult(
                success=False,
                action=self.name,
                error="Outcome uncertain",
                error_type="OutcomeUnknownError",
                execution_status=ExecutionStatus.OUTCOME_UNKNOWN.value,
                data={"target": target},
            )
        return ActionResult.execution_success(action=self.name, data={"target": target, "executed": True, "cap_used": bool(capability)})


class ControlledSafeTool(BaseTool):
    """Deterministic safe step tool supporting resource sharing and controlled blocking."""

    def __init__(self, name: str = "files.controlled_safe", required_resources: Optional[List[str]] = None):
        super().__init__(
            name=name,
            description="Controlled safe tool",
            input_schema=ToolSchema(
                name=name,
                description="Safe tool",
                parameters={"target": ToolParameter("target", "string", required=True)},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=required_resources or [],
        )
        self.invocations: List[str] = []
        self.started_event = threading.Event()
        self.release_event = threading.Event()
        self.release_event.set()

    def _do_execute(self, params: Dict[str, Any], context=None, cancellation_token=None) -> ActionResult:
        self.started_event.set()
        self.release_event.wait(timeout=5.0)
        target = params.get("target", "")
        self.invocations.append(target)
        return ActionResult.execution_success(action=self.name, data={"target": target, "ok": True})


class ControlledVerifier(BaseVerifier):
    domain = "files"

    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        ok = bool(action_result.get("success"))
        res = ActionResult.execution_success(action=action_result.action, result=action_result.data) if ok else ActionResult.execution_failure(action=action_result.action, error=action_result.get("error") or "Execution failed")
        res.verified = ok
        res.verification_status = "VERIFIED" if ok else "FAILED"
        return res


def _build_env(tmp_path, proc_id="proc-phase9d-test"):
    db_file = str(tmp_path / "phase9d.db")
    store = TaskStateStore(db_path=db_file)
    TaskStateStore.set_instance(store)

    signer = CapabilitySigner(process_instance_id=proc_id)
    reset_capability_signer(signer)

    ledger = SecurityAuditLedger()
    am = ApprovalManager(db_path=db_file, process_instance_id=proc_id, audit_ledger=ledger)
    reset_approval_manager(am)

    cm = ConfirmationManager()
    reset_confirmation_manager(cm)

    rm = ResourceManager()
    reg = ToolRegistry()
    sens_tool = ControlledSensitiveOpTool(required_resources=["excl_res_9d"])
    dang_tool = ControlledSensitiveOpTool(name="files.controlled_dangerous", permission_level=PermissionLevel.DANGEROUS)
    safe_tool = ControlledSafeTool(required_resources=["excl_res_9d"])
    sibling_tool = ControlledSafeTool(name="files.controlled_sibling")
    reg.register(sens_tool)
    reg.register(dang_tool)
    reg.register(safe_tool)
    reg.register(sibling_tool)

    calling_layer = ToolCallingLayer(registry=reg, resource_manager=rm)
    vreg = VerificationRegistry()
    cv = ControlledVerifier()
    for vk in ("files", "files.controlled_sensitive", "files.controlled_dangerous", "files.controlled_safe", "files.controlled_sibling"):
        vreg.register_verifier(vk, cv)
    verifier = VerifierAgent(registry=vreg)
    scheduler = DeterministicScheduler(tool_calling_layer=calling_layer, resource_manager=rm, max_workers=4)
    scheduler.verifier_agent = verifier
    from orchestration.orchestrator import set_orchestrator
    orch = Orchestrator(scheduler=scheduler, task_store=store)
    set_orchestrator(orch)

    reset_session_manager()
    return {
        "db_path": db_file,
        "store": store,
        "signer": signer,
        "am": am,
        "cm": cm,
        "rm": rm,
        "reg": reg,
        "calling_layer": calling_layer,
        "scheduler": scheduler,
        "orch": orch,
        "sens_tool": sens_tool,
        "dang_tool": dang_tool,
        "safe_tool": safe_tool,
        "sibling_tool": sibling_tool,
    }


@pytest.fixture
def env9d(tmp_path, monkeypatch):
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "phase9d.db"))
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setattr("interaction.voice.speak.speak", lambda *a, **k: None)
    e = _build_env(tmp_path)
    yield e
    e["scheduler"].shutdown(wait=False)
    from orchestration.orchestrator import reset_orchestrator
    reset_orchestrator()
    reset_approval_manager(None)
    reset_confirmation_manager(None)
    reset_capability_signer(None)
    set_main_agent(None)


def _make_contract_plan(goal: str, steps: List[Dict[str, Any]], session_id: str = "sess_9d", plan_id: str = "plan_raw") -> TaskGraph:
    tg = TaskGraph(graph_id=plan_id, session_id=session_id)
    for st in steps:
        sid = st["step_id"]
        tg.add_task(Task(
            task_id=sid,
            step_id=sid,
            session_id=session_id,
            goal=st.get("description", goal),
            tool_name=st["tool_name"],
            tool_arguments=dict(st.get("parameters") or {}),
            required_resources=list(st.get("required_resources") or []),
            retry_policy={"max_retries": 0},
        ))
    for st in steps:
        for dep in st.get("depends_on", []):
            tg.add_dependency(st["step_id"], dep)
    return tg


def ExecutionStep(step_id: str, description: str, tool_name: str, parameters: Dict[str, Any], depends_on: Optional[List[str]] = None, required_resources: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "step_id": step_id,
        "description": description,
        "tool_name": tool_name,
        "parameters": parameters,
        "depends_on": depends_on or [],
        "required_resources": required_resources or [],
    }


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(0.02)
    return predicate()


# ---------------------------------------------------------------------------
# WP0: Planning Cancellation Race & Identity Consistency
# ---------------------------------------------------------------------------

def test_wp0_planning_cancellation_race_and_identity_guards(env9d):
    store = env9d["store"]
    orch = env9d["orch"]
    scheduler = env9d["scheduler"]

    planning_entered = threading.Event()
    release_planner = threading.Event()

    def slow_planner(goal: str, session_id: str = "default_session", request_id: Optional[str] = None):
        planning_entered.set()
        release_planner.wait(timeout=5.0)
        return _make_contract_plan(
            goal=goal,
            session_id=session_id,
            steps=[ExecutionStep(step_id="step_1", description="Safe step", tool_name="files.controlled_sibling", parameters={"target": "race.txt"})],
        )

    orch.plan_task_graph = slow_planner
    req = OrchestrationRequest(task_id="task_wp0_race", goal="Run controlled step", session_id="sess_wp0")

    res_holder = []
    t = threading.Thread(target=lambda: res_holder.append(orch.submit_task(req)), daemon=True)
    t.start()
    assert planning_entered.wait(timeout=3.0)

    cancel_res = orch.cancel_task_detailed("task_wp0_race", reason="User cancelled mid-planning", session_id="sess_wp0")
    assert cancel_res["success"] is True
    assert cancel_res["cancellation_state"] == "CANCELLED"

    release_planner.set()
    t.join(timeout=3.0)

    assert len(res_holder) == 1
    assert res_holder[0].accepted is False
    assert res_holder[0].status == "CANCELLED"
    assert store.get_latest_task_plan("task_wp0_race") is None
    assert store.get_canonical_task("task_wp0_race").status == "CANCELLED"
    assert len(env9d["sibling_tool"].invocations) == 0

    # Scheduler submit_graph refuses graph whose parent is CANCELLED
    cancelled_graph = TaskGraph(graph_id="plan_task_wp0_race_v99", session_id="sess_wp0")
    cancelled_graph.add_task(Task(
        task_id="task_wp0_race:v99:step_1",
        parent_task_id="task_wp0_race",
        step_id="step_1",
        session_id="sess_wp0",
        goal="Should be refused",
        tool_name="files.controlled_sibling",
        tool_arguments={"target": "blocked.txt"},
        input_context={"parent_task_id": "task_wp0_race", "plan_id": "plan_task_wp0_race_v99", "plan_version": "99", "step_id": "step_1"},
    ))
    sub = scheduler.submit_graph(cancelled_graph)
    assert sub.accepted is False

    # Stale/mismatched plan identity rejected before tool invocation
    store.create_canonical_task_once(CanonicalTaskState(task_id="task_id_parent", goal="G", session_id="sess_real", status="RUNNING"))
    store.save_task_plan("plan_real_v2", "task_id_parent", 2, {"tasks": []})
    ea = ExecutionAgent(registry=env9d["reg"])
    bad_req = StepExecutionRequest(
        task_id="task_id_parent:v1:s1",
        step_id="s1",
        attempt_id="att_bad",
        plan_id="plan_real_v1",
        plan_version="1",
        tool_name="files.controlled_sensitive",
        parameters={"target": "x.txt"},
        session_id="sess_real",
        metadata={"parent_task_id": "task_id_parent"},
    )
    report = ea.execute_step(bad_req, context=ExecutorContext(task_id="task_id_parent:v1:s1", step_id="s1", attempt_id="att_bad", plan_id="plan_real_v1", plan_version="1", session_id="sess_real", metadata={"parent_task_id": "task_id_parent"}), calling_layer=env9d["calling_layer"])
    assert report.outcome == ExecutionOutcome.FAILED
    assert "mismatch" in (report.error_message or "").lower()
    assert len(env9d["sens_tool"].invocations) == 0


# ---------------------------------------------------------------------------
# WP1 & WP2: Waiting State Propagation + Legacy Migration
# ---------------------------------------------------------------------------

def test_wp1_wp2_waiting_outcome_propagation_and_legacy_db_migration(tmp_path):
    # Legacy DB without parent_task_id/step_id/plan_id/plan_version columns
    legacy_db = str(tmp_path / "legacy_pre9d.db")
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE trusted_approvals (
            approval_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            turn_id TEXT NOT NULL DEFAULT '',
            agent_identity TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            operation TEXT NOT NULL DEFAULT '',
            resource_type TEXT NOT NULL DEFAULT '',
            canonical_resource_id TEXT NOT NULL,
            canonical_arg_digest TEXT NOT NULL,
            canonical_args_json TEXT NOT NULL,
            human_preview_text TEXT NOT NULL,
            risk_level TEXT NOT NULL,
            approval_method TEXT,
            approved_by TEXT,
            status TEXT NOT NULL DEFAULT 'PENDING',
            process_instance_id TEXT NOT NULL,
            created_at_utc REAL NOT NULL,
            expires_at_utc REAL NOT NULL,
            approved_at_utc REAL,
            claimed_at_utc REAL,
            claimed_by_lease_id TEXT,
            claimed_by_attempt_id TEXT,
            consumed_at_utc REAL,
            revoked_at_utc REAL,
            revocation_reason TEXT
        );
        INSERT INTO trusted_approvals (
            approval_id, task_id, session_id, agent_identity, tool_name, operation,
            canonical_resource_id, canonical_arg_digest, canonical_args_json,
            human_preview_text, risk_level, status, process_instance_id, created_at_utc, expires_at_utc
        ) VALUES (
            'appr-legacy-row', 'legacy-task', 'legacy-sess', 'Agent', 'files.delete', 'delete',
            'old.txt', 'abc', '{}', 'Legacy delete', 'CONFIRMATION_REQUIRED', 'PENDING', 'proc-old', 1.0, 2.0
        );
        """
    )
    conn.commit()
    conn.close()

    store = TaskStateStore(db_path=legacy_db)
    am = ApprovalManager(db_path=legacy_db, process_instance_id="proc-migrated")
    cols = {r[1] for r in sqlite3.connect(legacy_db).execute("PRAGMA table_info(trusted_approvals)").fetchall()}
    for required_col in ("parent_task_id", "step_id", "plan_id", "plan_version", "attempt_id", "request_id", "confirmation_id"):
        assert required_col in cols
    legacy = am.get_approval("appr-legacy-row")
    assert legacy is not None and legacy["task_id"] == "legacy-task"

    # ExecutionOutcome.WAITING_FOR_CONFIRMATION round-trips cleanly
    action_res = ActionResult(
        success=False,
        action="files.controlled_sensitive",
        message="Approve?",
        execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
        error_code="CONFIRMATION_REQUIRED",
        data={"approval_id": "appr-1"},
        metadata={"approval_id": "appr-1"},
    )
    rep = StepExecutionReport.from_action_result(action_res, "t1", "s1", "att1")
    assert rep.outcome == ExecutionOutcome.WAITING_FOR_CONFIRMATION
    back = rep.to_action_result()
    assert back.get("execution_status") == ExecutionStatus.WAITING_FOR_CONFIRMATION.value


# ---------------------------------------------------------------------------
# WP3: Non-Blocking Suspension & Exclusive Lock Release
# ---------------------------------------------------------------------------

def test_wp3_non_blocking_suspension_releases_locks_and_no_duplicates(env9d):
    orch = env9d["orch"]
    store = env9d["store"]
    am = env9d["am"]
    scheduler = env9d["scheduler"]

    def plan_fn(goal: str, session_id: str = "sess_excl", request_id: Optional[str] = None):
        if "First" in goal:
            return _make_contract_plan(goal, [
                ExecutionStep(step_id="step_sens", description="Sensitive excl step", tool_name="files.controlled_sensitive", parameters={"target": "excl.txt"}),
            ], session_id=session_id)
        return _make_contract_plan(goal, [
            ExecutionStep(step_id="step_safe", description="Safe excl step", tool_name="files.controlled_safe", parameters={"target": "free_run.txt"}),
        ], session_id=session_id)

    orch.plan_task_graph = plan_fn
    t0 = time.monotonic()
    orch.submit_task(OrchestrationRequest(task_id="task_wait_lock", goal="First sensitive task", session_id="sess_excl"))
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0  # non-blocking admission

    parent1 = _wait_until(lambda: (t := store.get_canonical_task("task_wait_lock")) and t.status == "WAITING_FOR_USER" and t)
    assert parent1 and parent1.status == "WAITING_FOR_USER"
    assert not scheduler.has_in_flight_for_parent("task_wait_lock")
    assert not env9d["rm"]._active_grants
    assert len(store.get_active_claims()) == 0

    # No duplicate pending approvals created
    pendings = am.list_pending_approvals(session_id="sess_excl")
    assert len(pendings) == 1
    assert pendings[0]["parent_task_id"] == "task_wait_lock"
    assert pendings[0]["step_id"] == "step_sens"
    assert pendings[0]["plan_id"] == "plan_task_wait_lock_v1"
    assert pendings[0]["plan_version"] == "1"

    # Second task requiring the same exclusive resource runs immediately while task 1 waits!
    res2 = orch.submit_task(
        OrchestrationRequest(task_id="task_uses_lock", goal="Second safe task", session_id="sess_excl"),
        wait_for_completion=True,
        timeout=5.0,
    )
    assert res2.outcome == FinalTaskOutcome.COMPLETED
    assert "free_run.txt" in env9d["safe_tool"].invocations


# ---------------------------------------------------------------------------
# WP4 & WP5 (Scenarios A & B): REST + WS Approval Resolution & Resumption
# ---------------------------------------------------------------------------

def test_wp4_wp5_scenarios_ab_rest_and_ws_resumption(env9d):
    orch = env9d["orch"]
    store = env9d["store"]
    sens = env9d["sens_tool"]

    def plan_fn(goal: str, session_id: str = "sess_ab", request_id: Optional[str] = None):
        return _make_contract_plan(goal, [
            ExecutionStep(step_id="step_write", description="Write protected", tool_name="files.controlled_sensitive", parameters={"target": f"{goal}.txt"}),
        ], session_id=session_id)

    orch.plan_task_graph = plan_fn

    # Scenario A: REST
    orch.submit_task(OrchestrationRequest(task_id="task_rest_a", goal="alpha", session_id="sess_ab"))
    _wait_until(lambda: (t := store.get_canonical_task("task_rest_a")) and t.status == "WAITING_FOR_USER")
    assert len(sens.invocations) == 0

    app = create_app()
    set_session_token(None)
    with TestClient(app) as client:
        pending_items = client.get("/api/approvals/pending", params={"session_id": "sess_ab"}).json()
        assert len(pending_items) == 1
        item = pending_items[0]
        assert item["parent_task_id"] == "task_rest_a"
        assert item["step_id"] == "step_write"
        assert "signature" not in json.dumps(item)
        assert "capability" not in json.dumps(item)

        r_res = client.post("/api/approvals/resolve", json={
            "decision": "APPROVED",
            "approval_id": item["approval_id"],
            "session_id": "sess_ab",
            "parent_task_id": "task_rest_a",
            "plan_id": item["plan_id"],
            "plan_version": item["plan_version"],
            "user_id": "operator_a",
        })
        assert r_res.status_code == 200
        body = r_res.json()
        assert body["success"] is True
        assert body["resumed"] is True

        final_a = _wait_until(lambda: (t := store.get_canonical_task("task_rest_a")) and t.status == "COMPLETED" and t)
        assert final_a and final_a.status == "COMPLETED"
        assert len(sens.invocations) == 1

        # Scenario B: WebSocket RESOLVE_APPROVAL (including DANGEROUS tool via orchestrator)
        orch.plan_task_graph = lambda goal, session_id="sess_ab", request_id=None: _make_contract_plan(goal, [
            ExecutionStep(step_id="step_dang", description="Dangerous step", tool_name="files.controlled_dangerous", parameters={"target": "danger.txt"}),
        ], session_id=session_id)
        orch.submit_task(OrchestrationRequest(task_id="task_ws_b", goal="beta", session_id="sess_ab"))
        _wait_until(lambda: (t := store.get_canonical_task("task_ws_b")) and t.status == "WAITING_FOR_USER")
        pending_ws = client.get("/api/approvals/pending", params={"parent_task_id": "task_ws_b"}).json()
        assert len(pending_ws) == 1
        ws_item = pending_ws[0]

        with client.websocket_connect("/ws") as ws:
            init = json.loads(ws.receive_text())
            assert init["type"] == "INITIAL_STATE"
            assert any(p["approval_id"] == ws_item["approval_id"] for p in init["pending_approvals"])

            ws.send_text(json.dumps({
                "type": "RESOLVE_APPROVAL",
                "decision": "APPROVED",
                "approval_id": ws_item["approval_id"],
                "session_id": "sess_ab",
                "parent_task_id": "task_ws_b",
                "plan_id": ws_item["plan_id"],
                "plan_version": ws_item["plan_version"],
                "user_id": "ws_operator",
            }))
            resolved_msg = None
            for _ in range(10):
                cand = json.loads(ws.receive_text())
                if cand.get("type") == "APPROVAL_RESOLVED":
                    resolved_msg = cand
                    break
            assert resolved_msg is not None, "Expected APPROVAL_RESOLVED over /ws"
            assert resolved_msg["type"] == "APPROVAL_RESOLVED"
            assert resolved_msg["approval_id"] == ws_item["approval_id"]

            final_b = _wait_until(lambda: (t := store.get_canonical_task("task_ws_b")) and t.status == "COMPLETED" and t)
            assert final_b and final_b.status == "COMPLETED"
            assert len(env9d["dang_tool"].invocations) == 1


# ---------------------------------------------------------------------------
# WP1: Multi-Step Parent Aggregation Rules
# ---------------------------------------------------------------------------

def test_wp1_multi_step_parent_aggregation_running_waiting_partial(env9d):
    orch = env9d["orch"]
    store = env9d["store"]
    am = env9d["am"]
    sibling = env9d["sibling_tool"]
    sibling.release_event.clear()

    def plan_fn(goal: str, session_id: str = "sess_multi", request_id: Optional[str] = None):
        return _make_contract_plan(goal, [
            ExecutionStep(step_id="step_run", description="Concurrent safe sibling", tool_name="files.controlled_sibling", parameters={"target": "sib.txt"}),
            ExecutionStep(step_id="step_wait", description="Needs approval", tool_name="files.controlled_sensitive", parameters={"target": "wait.txt"}),
            ExecutionStep(step_id="step_dep", description="Depends on sensitive", tool_name="files.controlled_sibling", parameters={"target": "dep.txt"}, depends_on=["step_wait"]),
        ], session_id=session_id)

    orch.plan_task_graph = plan_fn
    orch.submit_task(OrchestrationRequest(task_id="task_multi", goal="Multi step", session_id="sess_multi"))

    # Wait until step_run started AND step_wait registered PENDING approval
    assert sibling.started_event.wait(timeout=3.0)
    appr = _wait_until(lambda: am.list_pending_approvals(session_id="sess_multi"))
    assert len(appr) == 1
    # Because step_run is STILL running, parent stays RUNNING (NOT WAITING_FOR_USER yet!)
    assert store.get_canonical_task("task_multi").status == "RUNNING"

    # Let concurrent sibling finish -> now ONLY step_wait & dependent step_dep remain -> parent becomes WAITING_FOR_USER
    sibling.release_event.set()
    waiting_parent = _wait_until(lambda: (t := store.get_canonical_task("task_multi")) and t.status == "WAITING_FOR_USER" and t)
    assert waiting_parent and waiting_parent.status == "WAITING_FOR_USER"

    # Reject step_wait -> step_dep blocked, step_run completed+verified preserved -> PARTIALLY_COMPLETED
    r = orch.resolve_approval(decision="REJECTED", approval_id=appr[0]["approval_id"], session_id="sess_multi")
    assert r["success"] is True and r["status"] == "REJECTED"

    final = _wait_until(lambda: (t := store.get_canonical_task("task_multi")) and t.status == "PARTIALLY_COMPLETED" and t)
    assert final and final.status == "PARTIALLY_COMPLETED"
    assert "sib.txt" in sibling.invocations
    assert "dep.txt" not in sibling.invocations
    assert len(env9d["sens_tool"].invocations) == 0


# ---------------------------------------------------------------------------
# WP6: Rejection, Expiry, Idempotency, Mismatches, Cancellation & Uncertainty
# ---------------------------------------------------------------------------

def test_wp6_lifecycle_edge_cases_expiry_revoke_tamper_and_cancel(env9d):
    orch = env9d["orch"]
    store = env9d["store"]
    am = env9d["am"]
    sens = env9d["sens_tool"]

    orch.plan_task_graph = lambda goal, session_id="sess_edge", request_id=None: _make_contract_plan(goal, [
        ExecutionStep(step_id="step_1", description="Sensitive op", tool_name="files.controlled_sensitive", parameters={"target": f"{goal}.txt"}),
    ], session_id=session_id)

    # 1. Wrong session, wrong plan, tampered payload, idempotency, conflicting resolve
    orch.submit_task(OrchestrationRequest(task_id="task_edge_1", goal="edge1", session_id="sess_edge"))
    _wait_until(lambda: am.list_pending_approvals(session_id="sess_edge"))
    appr = am.list_pending_approvals(session_id="sess_edge")[0]

    bad_sess = orch.resolve_approval(decision="APPROVED", approval_id=appr["approval_id"], session_id="wrong_sess")
    assert bad_sess["success"] is False and bad_sess["error_code"] == "SESSION_MISMATCH"

    bad_plan = orch.resolve_approval(decision="APPROVED", approval_id=appr["approval_id"], session_id="sess_edge", plan_version="999")
    assert bad_plan["success"] is False and bad_plan["error_code"] == "PLAN_VERSION_MISMATCH"

    bad_args = orch.resolve_approval(decision="APPROVED", approval_id=appr["approval_id"], session_id="sess_edge", approved_arguments={"target": "evil.txt"})
    assert bad_args["success"] is False and "Mismatch" in bad_args["error_code"]

    # Reject once + idempotent repeat + conflict approve
    rej1 = orch.resolve_approval(decision="REJECTED", approval_id=appr["approval_id"], session_id="sess_edge")
    assert rej1["success"] is True and rej1["status"] == "REJECTED"
    _wait_until(lambda: (t := store.get_canonical_task("task_edge_1")) and t.status == "FAILED")

    rej2 = orch.resolve_approval(decision="REJECTED", approval_id=appr["approval_id"])
    assert rej2["idempotent"] is True
    assert len(sens.invocations) == 0

    # 2. Approval expiry fail-closed
    expired_appr = am.create_pending_approval(
        task_id="task_exp:v1:s1",
        session_id="sess_edge",
        turn_id="t1",
        agent_identity="ExecutionAgent",
        tool_name="files.controlled_sensitive",
        operation="controlled_sensitive",
        canonical_resource_id="exp.txt",
        arguments={"target": "exp.txt"},
        human_preview_text="Expired",
        ttl_seconds=0.05,
        parent_task_id="task_exp",
        step_id="s1",
        plan_id="plan_task_exp_v1",
        plan_version="1",
    )
    time.sleep(0.08)
    exp_res = orch.resolve_approval(decision="APPROVED", approval_id=expired_appr, session_id="sess_edge")
    assert exp_res["success"] is False and exp_res["status"] == "EXPIRED"

    # 3. Cancel while WAITING_FOR_USER revokes approval cleanly
    orch.submit_task(OrchestrationRequest(task_id="task_cancel_wait", goal="cwait", session_id="sess_edge"))
    _wait_until(lambda: (t := store.get_canonical_task("task_cancel_wait")) and t.status == "WAITING_FOR_USER")
    wait_appr = am.list_pending_approvals(session_id="sess_edge", parent_task_id="task_cancel_wait")[0]
    c_res = orch.cancel_task_detailed("task_cancel_wait", reason="Cancelled waiting", session_id="sess_edge")
    assert c_res["success"] is True and c_res["cancellation_state"] == "CANCELLED"
    assert am.get_approval(wait_appr["approval_id"])["status"] == "REVOKED"
    assert len(sens.invocations) == 0

    # 4. Cancel AFTER INVOKING commenced refuses CANCELLED and preserves uncertainty/reconciliation
    orch.plan_task_graph = lambda goal, session_id="sess_edge", request_id=None: _make_contract_plan(goal, [
        ExecutionStep(step_id="step_inv", description="Hold invoking", tool_name="files.controlled_sensitive", parameters={"target": "hold.txt", "mode": "hold_invoking"}),
    ], session_id=session_id)
    sens.release_event.clear()
    orch.submit_task(OrchestrationRequest(task_id="task_invoking", goal="inv", session_id="sess_edge"))
    _wait_until(lambda: (t := store.get_canonical_task("task_invoking")) and t.status == "WAITING_FOR_USER")
    inv_appr = am.list_pending_approvals(session_id="sess_edge", parent_task_id="task_invoking")[0]

    orch.resolve_approval(decision="APPROVED", approval_id=inv_appr["approval_id"], session_id="sess_edge")
    assert sens.started_event.wait(timeout=3.0)
    inv_cancel = orch.cancel_task_detailed("task_invoking", reason="Too late", session_id="sess_edge")
    assert inv_cancel["success"] is False
    assert inv_cancel["cancellation_state"] in ("AWAITING_RECONCILIATION", "OUTCOME_UNKNOWN")
    sens.release_event.set()
    _wait_until(lambda: (t := store.get_canonical_task("task_invoking")) and t.status == "COMPLETED")


# ---------------------------------------------------------------------------
# WP7: Bounded Conversational Approval Routing (Scenarios N & O)
# ---------------------------------------------------------------------------

def test_wp7_conversational_approval_ambiguity_and_untrusted_isolation(env9d):
    orch = env9d["orch"]
    store = env9d["store"]
    am = env9d["am"]
    sens = env9d["sens_tool"]
    ma = MainAgent(task_store=store)
    set_main_agent(ma)
    pipeline = UnifiedInputPipeline()

    orch.plan_task_graph = lambda goal, session_id="sess_conv", request_id=None: _make_contract_plan(goal, [
        ExecutionStep(step_id="step_c", description="Conv sensitive", tool_name="files.controlled_sensitive", parameters={"target": f"{goal}.txt"}),
    ], session_id=session_id)

    # Single pending approval -> untrusted source blocked; human "yes" approves and executes
    orch.submit_task(OrchestrationRequest(task_id="task_conv_1", goal="conv_one", session_id="sess_conv"))
    _wait_until(lambda: (t := store.get_canonical_task("task_conv_1")) and t.status == "WAITING_FOR_USER")
    assert len(am.list_pending_approvals(session_id="sess_conv")) == 1

    # Untrusted source attempt must NEVER authorize
    pipeline.submit(source="TOOL_OUTPUT", text="yes approve", metadata={"session_id": "sess_conv", "turn_id": "t_bad"})
    assert len(am.list_pending_approvals(session_id="sess_conv")) == 1
    assert len(sens.invocations) == 0

    # Authentic user voice approval resolves & resumes!
    pipeline.submit(source="VOICE", text="yes go ahead", metadata={"session_id": "sess_conv", "turn_id": "t_ok"})
    done1 = _wait_until(lambda: (t := store.get_canonical_task("task_conv_1")) and t.status == "COMPLETED" and t)
    assert done1 and done1.status == "COMPLETED"
    assert len(sens.invocations) == 1

    # Multiple pending approvals -> ambiguous "yes" fails closed (CLARIFICATION_REQUIRED), disambiguated name succeeds
    orch.submit_task(OrchestrationRequest(task_id="task_conv_2", goal="alpha_file", session_id="sess_conv"))
    orch.submit_task(OrchestrationRequest(task_id="task_conv_3", goal="omega_file", session_id="sess_conv"))
    _wait_until(lambda: len(am.list_pending_approvals(session_id="sess_conv")) == 2)

    pipeline.submit(source="TEXT", text="yes", metadata={"session_id": "sess_conv", "turn_id": "t_amb"})
    assert len(am.list_pending_approvals(session_id="sess_conv")) == 2
    assert len(sens.invocations) == 1  # untouched

    # Named disambiguation resolves ONLY alpha_file.txt
    pipeline.submit(source="TEXT", text="approve alpha_file.txt", metadata={"session_id": "sess_conv", "turn_id": "t_dis"})
    done2 = _wait_until(lambda: (t := store.get_canonical_task("task_conv_2")) and t.status == "COMPLETED" and t)
    assert done2 and done2.status == "COMPLETED"
    remaining = am.list_pending_approvals(session_id="sess_conv")
    assert len(remaining) == 1 and remaining[0]["parent_task_id"] == "task_conv_3"


# ---------------------------------------------------------------------------
# WP8: Crash Recovery Across Approval & Invocation Lifecycle
# ---------------------------------------------------------------------------

def test_wp8_crash_recovery_pending_approved_invoking_and_completed(tmp_path, monkeypatch):
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "phase9d.db"))
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTING", "1")

    # 1. Start process 1
    env1 = _build_env(tmp_path, proc_id="proc-dead-1")
    store1 = env1["store"]
    am1 = env1["am"]
    orch1 = env1["orch"]
    sens1 = env1["sens_tool"]

    orch1.plan_task_graph = lambda goal, session_id="sess_rec", request_id=None: _make_contract_plan(goal, [
        ExecutionStep(step_id="step_1", description="Sensitive step", tool_name="files.controlled_sensitive", parameters={"target": f"{goal}.txt"}),
    ], session_id=session_id)

    # Task A: Crash while PENDING in WAITING_FOR_USER
    orch1.submit_task(OrchestrationRequest(task_id="task_rec_pending", goal="rec_pend", session_id="sess_rec"))
    _wait_until(lambda: (t := store1.get_canonical_task("task_rec_pending")) and t.status == "WAITING_FOR_USER")

    # Task B: Crash AFTER human APPROVED, BEFORE claim/execution (simulate crash by preventing dispatch)
    orch1.submit_task(OrchestrationRequest(task_id="task_rec_approved", goal="rec_appr", session_id="sess_rec"))
    _wait_until(lambda: (t := store1.get_canonical_task("task_rec_approved")) and t.status == "WAITING_FOR_USER")
    appr_b = am1.list_pending_approvals(parent_task_id="task_rec_approved")[0]
    am1.record_human_decision(approval_id=appr_b["approval_id"], decision="APPROVED", user_id="admin")

    # Task C: Crash while in INVOKING
    orch1.submit_task(OrchestrationRequest(task_id="task_rec_invoking", goal="rec_inv", session_id="sess_rec"))
    _wait_until(lambda: (t := store1.get_canonical_task("task_rec_invoking")) and t.status == "WAITING_FOR_USER")
    plan_c = store1.get_latest_task_plan("task_rec_invoking")
    child_c_id = plan_c["plan_data"]["tasks"][0]["task_id"]
    appr_c = am1.list_pending_approvals(parent_task_id="task_rec_invoking")[0]
    am1.record_human_decision(approval_id=appr_c["approval_id"], decision="APPROVED", user_id="admin")
    att_c = store1.create_execution_attempt(
        task_id=child_c_id,
        tool_name="files.controlled_sensitive",
        operation="controlled_sensitive",
        canonical_resource_id="rec_inv.txt",
        canonical_arg_digest=appr_c["canonical_arg_digest"],
        lease_id="lease-dead-c",
        process_instance_id="proc-dead-1",
    )
    am1.claim_approval_for_attempt(attempt_id=att_c, approval_id=appr_c["approval_id"], lease_id="lease-dead-c")
    store1.record_capability_issued(att_c, "cap-c", "hash-c", time.time() + 60, process_instance_id="proc-dead-1", audit_ledger=am1.audit_ledger)
    store1.record_invoking_boundary(att_c, process_instance_id="proc-dead-1", audit_ledger=am1.audit_ledger)

    # Task D: Crash after step SUCCEEDED (EXECUTION_REPORT recorded), before parent finalization
    store1.create_canonical_task_once(CanonicalTaskState(
        task_id="task_rec_post_exec", goal="post_exec", session_id="sess_rec", status="RUNNING"
    ))
    store1.persist_lifecycle_event("task_rec_post_exec", "REQUEST_ACCEPTED", OrchestrationRequest(
        task_id="task_rec_post_exec", goal="post_exec", session_id="sess_rec"
    ).model_dump(mode="json"))
    g_d = TaskGraph(graph_id="plan_task_rec_post_exec_v1", session_id="sess_rec")
    c_d = Task(
        task_id="task_rec_post_exec:v1:step_done",
        parent_task_id="task_rec_post_exec",
        step_id="step_done",
        session_id="sess_rec",
        goal="Done step",
        tool_name="files.controlled_sibling",
        tool_arguments={"target": "done_before_crash.txt"},
        input_context={"parent_task_id": "task_rec_post_exec", "plan_id": "plan_task_rec_post_exec_v1", "plan_version": "1", "step_id": "step_done"},
    )
    g_d.add_task(c_d)
    store1.save_task_plan("plan_task_rec_post_exec_v1", "task_rec_post_exec", 1, g_d.to_dict())
    store1.persist_lifecycle_event("task_rec_post_exec", "EXECUTION_REPORT", {
        "parent_task_id": "task_rec_post_exec",
        "plan_id": "plan_task_rec_post_exec_v1",
        "plan_version": "1",
        "step_id": "step_done",
        "child_task_id": c_d.task_id,
        "report": StepExecutionReport(
            task_id=c_d.task_id,
            step_id="step_done",
            attempt_id="att_d_1",
            tool_name="files.controlled_sibling",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"target": "done_before_crash.txt", "ok": True},
        ).to_dict(),
    })

    env1["scheduler"].shutdown(wait=False)
    assert len(sens1.invocations) == 0

    # 2. Boot process 2 on same SQLite DB
    env2 = _build_env(tmp_path, proc_id="proc-live-2")
    store2 = env2["store"]
    am2 = env2["am"]
    orch2 = env2["orch"]
    sens2 = env2["sens_tool"]

    sweep_stats = am2.startup_crash_recovery_sweep()
    assert sweep_stats["revoked_approvals"] >= 2
    assert sweep_stats["outcome_unknown_attempts"] >= 1

    rec_summary = orch2.recover_durable_queue()
    actions = {item["task_id"]: item["action"] for item in rec_summary["tasks"]}

    # Task A (PENDING): never auto-approved; re-parks at WAITING_FOR_USER with fresh live PENDING approval!
    fresh_a = _wait_until(lambda: am2.list_pending_approvals(parent_task_id="task_rec_pending"))
    assert fresh_a and len(fresh_a) == 1
    assert _wait_until(lambda: (t := store2.get_canonical_task("task_rec_pending")) and t.status == "WAITING_FOR_USER")
    assert all(inv["target"] != "rec_pend.txt" for inv in sens2.invocations)

    # Task B (sweep revoked dead-process APPROVED): MUST NOT auto-execute; creates fresh approval requiring explicit re-approval
    fresh_b = _wait_until(lambda: am2.list_pending_approvals(parent_task_id="task_rec_approved"))
    assert fresh_b and len(fresh_b) == 1 and fresh_b[0]["approval_id"] != appr_b["approval_id"]
    assert all(inv["target"] != "rec_appr.txt" for inv in sens2.invocations)
    assert orch2.resolve_approval(decision="APPROVED", approval_id=fresh_b[0]["approval_id"], session_id="sess_rec")["success"] is True
    done_b = _wait_until(lambda: (t := store2.get_canonical_task("task_rec_approved")) and t.status == "COMPLETED" and t)
    assert done_b and done_b.status == "COMPLETED"
    assert sum(1 for inv in sens2.invocations if inv["target"] == "rec_appr.txt") == 1

    # Task C (INVOKING before crash): preserved OUTCOME_UNKNOWN & never replayed!
    assert actions.get("task_rec_invoking") == "PRESERVED_OUTCOME_UNKNOWN"
    assert store2.get_canonical_task("task_rec_invoking").status == "OUTCOME_UNKNOWN"
    assert all(inv["target"] != "rec_inv.txt" for inv in sens2.invocations)

    # Task D (post-execution SUCCEEDED report): finalized without re-executing step!
    done_d = _wait_until(lambda: (t := store2.get_canonical_task("task_rec_post_exec")) and t.status == "COMPLETED" and t)
    assert done_d and done_d.status == "COMPLETED"
    assert len(env2["sibling_tool"].invocations) == 0

    env2["scheduler"].shutdown(wait=False)
    from orchestration.orchestrator import reset_orchestrator
    reset_orchestrator()
    reset_approval_manager(None)
    reset_confirmation_manager(None)
    reset_capability_signer(None)
