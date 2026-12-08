"""
Phase 9E Concurrency, Supersession & Live Plan Modification Scenarios (S01..S30).
Deterministically exercises atomic fencing, compare-and-set versioning,
in-flight settlement, obsolete approval invalidation, completed-effect
preservation, Reference Bengaluru->Hyderabad->Chennai workflow, and SQLite
partial-index invariants under real multi-threaded contention.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

import pytest
from pydantic_ai.models.test import TestModel

from agents.planner_agent import PydanticAIPlannerAgent
from agents.verifier_agent import VerifierAgent
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.action_result import ActionResult
from contracts.agents.orchestration import (
    ModificationStatus,
    TaskModificationRequest,
)
from contracts.agents.orchestration import OrchestrationRequest
from contracts.schemas import IdempotencyMode, PermissionLevel, ToolSchema
from contracts.task_state import CanonicalTaskState
from execution.tools.base import BaseTool
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.registry import VerificationRegistry
from orchestration.task_graph.states import TaskStatus
from orchestration.task_graph.task import Task


# ---------------------------------------------------------------------------
# Deterministic Synthetic Tools & Helpers
# ---------------------------------------------------------------------------


class _CountingReadTool(BaseTool):
    def __init__(self, tool_name: str = "bus.search"):
        super().__init__(
            name=tool_name,
            description="Deterministic synthetic travel/read tool for Phase 9E tests.",
            input_schema=ToolSchema(name=tool_name, description="Search/read", parameters={}),
            permission_level=PermissionLevel.READ_ONLY,
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
        )
        self.calls: List[Dict[str, Any]] = []
        self.entered = threading.Event()
        self.release: Optional[threading.Event] = None

    def _do_execute(self, parameters: Dict[str, Any], context: Any = None, cancellation_token: Any = None) -> ActionResult:
        self.entered.set()
        if self.release is not None:
            self.release.wait(timeout=5.0)
        self.calls.append(dict(parameters))
        return ActionResult(
            success=True,
            action=self.name,
            data={"route": f"{parameters.get('origin', '')}->{parameters.get('destination', '')}", "results": ["BusA"]},
            verified=True,
            verification_status="VERIFIED",
            tool_name=self.name,
        )

    def verify(self, params: Dict[str, Any], result: ActionResult) -> ActionResult:
        result.verified = bool(result.get("success", False))
        result.verification_status = "VERIFIED" if result.verified else "FAILED"
        return result


class _SideEffectApproveTool(BaseTool):
    def __init__(self, tool_name: str = "bus.book"):
        super().__init__(
            name=tool_name,
            description="Sensitive booking tool requiring confirmation.",
            input_schema=ToolSchema(name=tool_name, description="Book ticket", parameters={}),
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
        )
        self.calls: List[Dict[str, Any]] = []

    def _do_execute(self, parameters: Dict[str, Any], context: Any = None, cancellation_token: Any = None) -> ActionResult:
        self.calls.append(dict(parameters))
        return ActionResult(
            success=True,
            action=self.name,
            data={"booked": parameters},
            verified=True,
            verification_status="VERIFIED",
            tool_name=self.name,
        )

    def verify(self, params: Dict[str, Any], result: ActionResult) -> ActionResult:
        result.verified = bool(result.get("success", False))
        result.verification_status = "VERIFIED" if result.verified else "FAILED"
        return result


class _AlwaysPassVerifier:
    def verify(self, params, result):
        result.verified = bool(result.get("success", False))
        result.verification_status = "VERIFIED" if result.verified else "FAILED"
        return result


def _setup_runtime(tmp_path, name: str, *tools: BaseTool):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / f"{name}.db"))
    treg = ToolRegistry()
    vreg = VerificationRegistry()
    for t in tools:
        treg.register(t)
        vreg.register_verifier(t.name, _AlwaysPassVerifier())
    rt.scheduler.tool_calling_layer.registry = treg
    rt.scheduler.verifier_agent = VerifierAgent(registry=vreg)
    return rt


def _make_plan_dict(plan_id: str, parent_id: str, version: int, steps: List[Dict[str, Any]]) -> Dict[str, Any]:
    tasks_out = []
    for s in steps:
        cid = f"{parent_id}:v{version}:{s['step_id']}"
        deps = [f"{parent_id}:v{version}:{d}" for d in s.get("dependencies", [])]
        ctx = dict(s.get("input_context") or {})
        ctx.update({
            "parent_task_id": parent_id,
            "plan_id": plan_id,
            "plan_version": str(version),
            "step_id": s["step_id"],
        })
        tasks_out.append({
            "task_id": cid,
            "step_id": s["step_id"],
            "parent_task_id": parent_id,
            "session_id": s.get("session_id", "sess_9e"),
            "goal": s["goal"],
            "tool_name": s["tool_name"],
            "tool_arguments": dict(s.get("tool_arguments") or {}),
            "dependencies": deps,
            "dependents": [],
            "input_context": ctx,
            "required_resources": [],
            "timeout": 30.0,
            "status": s.get("status", "CREATED"),
        })
    return {"graph_id": plan_id, "session_id": "sess_9e", "tasks": tasks_out}


def _seed_parent_and_plan(
    rt,
    task_id: str,
    *,
    goal: str,
    status: str = "PAUSED",
    session_id: str = "sess_9e",
    steps: Optional[List[Dict[str, Any]]] = None,
    vars_: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    store = rt.task_store
    store.create_canonical_task_once(
        CanonicalTaskState(
            task_id=task_id,
            goal=goal,
            session_id=session_id,
            status=status,
            variables=vars_ or {},
            active_plan_id=f"plan_{task_id}_v1",
            active_plan_version=1,
        )
    )
    store.persist_lifecycle_event(
        task_id,
        "REQUEST_ACCEPTED",
        {"task_id": task_id, "goal": goal, "session_id": session_id, "conversation_id": "conv_9e", "metadata": {}},
    )
    plan_id = f"plan_{task_id}_v1"
    plan_data = _make_plan_dict(plan_id, task_id, 1, steps or [])
    store.save_task_plan(plan_id, task_id, 1, plan_data, status="VALIDATED")
    return plan_data


# ---------------------------------------------------------------------------
# S01 - S10: Versioning, Contention, Fences & Bengaluru->Hyderabad->Chennai
# ---------------------------------------------------------------------------


def test_s01_idle_task_modification_supersedes_v1_to_v2(tmp_path):
    tool = _CountingReadTool("weather.query")
    rt = _setup_runtime(tmp_path, "s01", tool)
    try:
        _seed_parent_and_plan(
            rt,
            "t_s01",
            goal="Weather in Bengaluru",
            status="PAUSED",
            steps=[{"step_id": "s1", "goal": "Weather in Bengaluru", "tool_name": "weather.query", "tool_arguments": {"location": "Bengaluru"}}],
        )
        res = rt.orchestrator.modify_task_detailed(
            task_id="t_s01",
            session_id="sess_9e",
            updated_goal="Weather in Chennai",
            variable_updates={"location": "Chennai"},
            reason="Actually Chennai instead",
        )
        assert res.accepted is True
        assert res.status == ModificationStatus.REPLACEMENT_ACTIVATED
        assert res.active_plan_version == 2
        plans = rt.task_store.list_task_plans("t_s01")
        assert [p["status"] for p in plans] == ["SUPERSEDED", "VALIDATED"]
        assert plans[0]["superseded_by_plan_id"] == "plan_t_s01_v2"
        assert [p["is_active"] for p in plans] == [False, True]
    finally:
        shutdown(rt)


def test_s02_concurrent_modifications_barrier_one_wins_one_conflicts(tmp_path):
    tool = _CountingReadTool("bus.search")
    rt = _setup_runtime(tmp_path, "s02", tool)
    try:
        _seed_parent_and_plan(
            rt,
            "t_s02",
            goal="Search buses to Chennai",
            status="PAUSED",
            steps=[{"step_id": "s1", "goal": "Search Chennai", "tool_name": "bus.search", "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"}}],
        )
        barrier = threading.Barrier(2)
        results = []

        def _worker(dest: str):
            barrier.wait(timeout=3.0)
            r = rt.orchestrator.modify_task_detailed(
                TaskModificationRequest(
                    parent_task_id="t_s02",
                    session_id="sess_9e",
                    expected_plan_id="plan_t_s02_v1",
                    expected_plan_version=1,
                    updated_goal=f"Search buses to {dest}",
                    updated_parameters={"destination": dest},
                    reason=f"Switch to {dest}",
                )
            )
            results.append(r)

        t1 = threading.Thread(target=_worker, args=("Pune",))
        t2 = threading.Thread(target=_worker, args=("Goa",))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        assert len(results) == 2
        statuses = {r.status for r in results}
        assert ModificationStatus.REPLACEMENT_ACTIVATED in statuses
        assert ModificationStatus.VERSION_CONFLICT in statuses
        active_plans = [p for p in rt.task_store.list_task_plans("t_s02") if p["is_active"]]
        assert len(active_plans) == 1
    finally:
        shutdown(rt)


def test_s03_live_inflight_modification_enters_settlement_then_activates_v2(tmp_path):
    tool = _CountingReadTool("bus.search")
    tool.release = threading.Event()
    rt = _setup_runtime(tmp_path, "s03", tool)
    try:
        steps = [
            {"step_id": "s1", "goal": "Search Bengaluru to Hyderabad", "tool_name": "bus.search", "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"}},
            {"step_id": "s2", "goal": "Search Hyderabad to Chennai", "tool_name": "bus.search", "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"}, "dependencies": ["s1"]},
        ]
        _seed_parent_and_plan(rt, "t_s03", goal="Search Bengaluru to Hyderabad then Chennai", status="RUNNING", steps=steps)
        plan_v1 = rt.task_store.get_active_task_plan("t_s03")
        graph_v1 = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_s03"), plan_v1, []
        )
        rt.orchestrator._schedule_parent(
            OrchestrationRequest(task_id="t_s03", goal="Search Bengaluru to Hyderabad then Chennai", session_id="sess_9e", conversation_id="conv_9e"),
            graph_v1,
            wait_for_completion=False,
        )
        assert tool.entered.wait(timeout=3.0)

        # Modify while s1 is blocked mid-invocation
        mod_res = rt.orchestrator.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_s03",
                session_id="sess_9e",
                updated_goal="Search Bengaluru to Hyderabad then Pune",
                updated_parameters={"destination": "Pune"},
                settlement_timeout_seconds=0.05,
                wait_for_settlement=False,
            )
        )
        assert mod_res.status == ModificationStatus.WAITING_FOR_SETTLEMENT
        assert mod_res.waiting_for_settlement is True
        assert len(tool.calls) == 0

        # Release s1 barrier; settlement completes cleanly -> v2 activates -> s2 runs with Pune
        tool.release.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            t = rt.task_store.get_canonical_task("t_s03")
            if t and t.active_plan_version == 2 and not t.modification_pending:
                break
            time.sleep(0.03)
        t_after = rt.task_store.get_canonical_task("t_s03")
        assert t_after.active_plan_version == 2
        assert t_after.modification_pending is False

        deadline2 = time.monotonic() + 4.0
        while time.monotonic() < deadline2 and not any(c.get("destination") == "Pune" for c in tool.calls):
            time.sleep(0.03)
        destinations = [c.get("destination") for c in tool.calls]
        assert "Pune" in destinations
        assert "Chennai" not in destinations
    finally:
        if tool.release is not None:
            tool.release.set()
        shutdown(rt)


def test_s04_s05_pre_invocation_fence_and_store_claim_guard_reject_stale_v1(tmp_path):
    tool = _CountingReadTool("bus.search")
    rt = _setup_runtime(tmp_path, "s04", tool)
    try:
        steps = [{"step_id": "s1", "goal": "Search Hyderabad to Chennai", "tool_name": "bus.search", "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"}}]
        _seed_parent_and_plan(rt, "t_s04", goal="Search Chennai", status="RUNNING", steps=steps)

        ok_before, _ = rt.task_store.is_plan_eligible("t_s04", "plan_t_s04_v1", 1)
        assert ok_before is True

        adm = rt.task_store.admit_modification_and_fence_tx(
            modification_request_id="mod_s04",
            parent_task_id="t_s04",
            session_id="sess_9e",
            expected_plan_id="plan_t_s04_v1",
            expected_plan_version=1,
        )
        assert adm["admitted"] is True

        ok_after, reason_after = rt.task_store.is_plan_eligible("t_s04", "plan_t_s04_v1", 1)
        assert ok_after is False
        assert "MODIFICATION_PENDING" in reason_after or "FENCED" in reason_after

        claim = rt.task_store.claim_dispatch(
            task_id="t_s04:v1:s1",
            step_id="s1",
            attempt_id="att_stale_1",
            worker_id="w_stale_1",
            parent_task_id="t_s04",
            plan_id="plan_t_s04_v1",
            plan_version=1,
        )
        assert claim is None

        rt.scheduler.fence_parent_plan("t_s04", plan_id="plan_t_s04_v1", reason="Superseded")
        assert len(tool.calls) == 0
    finally:
        shutdown(rt)


def test_s06_bengaluru_hyderabad_chennai_preserves_verified_leg_one(tmp_path):
    tool = _CountingReadTool("bus.search")
    rt = _setup_runtime(tmp_path, "s06", tool)
    try:
        steps = [
            {
                "step_id": "leg1_blr_hyd",
                "goal": "Search buses Bengaluru to Hyderabad",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"},
                "status": "COMPLETED",
                "input_context": {"preserved_verified": True},
            },
            {
                "step_id": "leg2_hyd_chn",
                "goal": "Search buses Hyderabad to Chennai",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"},
                "dependencies": ["leg1_blr_hyd"],
            },
        ]
        _seed_parent_and_plan(rt, "t_blr", goal="Search Bengaluru to Hyderabad then Chennai", status="RUNNING", steps=steps)
        rt.task_store.create_execution_attempt(
            attempt_id="att_leg1",
            task_id="t_blr:v1:leg1_blr_hyd",
            tool_name="bus.search",
            operation="search",
            canonical_resource_id="res_blr_hyd",
            canonical_arg_digest="dig_blr_hyd",
            status="SUCCEEDED",
        )
        rt.task_store.persist_lifecycle_event(
            "t_blr",
            "VERIFICATION_REPORT",
            {
                "plan_id": "plan_t_blr_v1",
                "child_task_id": "t_blr:v1:leg1_blr_hyd",
                "step_id": "leg1_blr_hyd",
                "report": {"verified": True, "verification_status": "VERIFIED"},
            },
        )

        res = rt.orchestrator.modify_task_detailed(
            task_id="t_blr",
            session_id="sess_9e",
            updated_goal="Search Bengaluru to Hyderabad then Pune",
            variable_updates={"destination": "Pune"},
            reason="Actually Hyderabad to Pune instead",
        )
        assert res.accepted is True
        assert res.status == ModificationStatus.REPLACEMENT_ACTIVATED
        assert "leg1_blr_hyd" in res.preserved_step_ids
        assert "leg2_hyd_chn" in res.superseded_step_ids

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and not tool.calls:
            time.sleep(0.03)
        assert len(tool.calls) == 1
        assert tool.calls[0]["origin"] == "Hyderabad"
        assert tool.calls[0]["destination"] == "Pune"
    finally:
        shutdown(rt)


def test_s07_s08_obsolete_approval_revoked_and_unclaimable_after_modification(tmp_path):
    book_tool = _SideEffectApproveTool("bus.book")
    rt = _setup_runtime(tmp_path, "s07", book_tool)
    try:
        steps = [{"step_id": "book_chn", "goal": "Book Hyderabad to Chennai bus", "tool_name": "bus.book", "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"}}]
        _seed_parent_and_plan(rt, "t_s07", goal="Book Chennai bus", status="WAITING_FOR_APPROVAL", steps=steps)

        appr_id = rt.approval_manager.create_pending_approval(
            task_id="t_s07:v1:book_chn",
            session_id="sess_9e",
            turn_id="turn_s07",
            agent_identity="executor",
            tool_name="bus.book",
            operation="book",
            canonical_resource_id="res_bus_chn",
            arguments={"origin": "Hyderabad", "destination": "Chennai"},
            human_preview_text="Book Chennai bus",
            parent_task_id="t_s07",
            plan_id="plan_t_s07_v1",
            plan_version="1",
            step_id="book_chn",
        )

        res = rt.orchestrator.modify_task_detailed(
            task_id="t_s07",
            session_id="sess_9e",
            updated_goal="Book Pune bus",
            variable_updates={"destination": "Pune"},
            reason="Switch destination to Pune",
        )
        assert res.accepted is True
        assert appr_id in res.invalidated_approval_ids

        stored_appr = rt.approval_manager.get_approval(appr_id)
        assert stored_appr["status"] == "REVOKED"

        rt.task_store.create_execution_attempt(
            attempt_id="att_stale_appr",
            task_id="t_s07:v1:book_chn",
            tool_name="bus.book",
            operation="book",
            canonical_resource_id="res_bus_chn",
            canonical_arg_digest=stored_appr["canonical_arg_digest"],
            lease_id="lease_stale",
            status="PREPARING",
        )
        with pytest.raises(Exception):
            rt.approval_manager.claim_approval_for_attempt(
                "att_stale_appr",
                appr_id,
                "lease_stale",
            )
        assert len(book_tool.calls) == 0
    finally:
        shutdown(rt)


def test_s09_s10_s11_outcome_unknown_blocks_modification(tmp_path):
    tool = _CountingReadTool("bus.search")
    rt = _setup_runtime(tmp_path, "s09", tool)
    try:
        _seed_parent_and_plan(rt, "t_s09", goal="Uncertain call", status="OUTCOME_UNKNOWN", steps=[])
        res9 = rt.orchestrator.modify_task_detailed(task_id="t_s09", session_id="sess_9e", variable_updates={"x": 1})
        assert res9.accepted is False
        assert res9.status == ModificationStatus.BLOCKED_BY_UNCERTAINTY
        assert res9.blocked_by_uncertainty is True

        _seed_parent_and_plan(rt, "t_s10", goal="Child unknown", status="RUNNING", steps=[])
        rt.task_store.create_execution_attempt(
            attempt_id="att_unk10",
            task_id="t_s10:v1:s1",
            tool_name="bus.search",
            operation="search",
            canonical_resource_id="res_s10",
            canonical_arg_digest="dig_s10",
            status="OUTCOME_UNKNOWN",
        )
        res10 = rt.orchestrator.modify_task_detailed(task_id="t_s10", session_id="sess_9e", variable_updates={"x": 2})
        assert res10.accepted is False
        assert res10.status == ModificationStatus.BLOCKED_BY_UNCERTAINTY
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# S12 - S20: Terminal, Security, Idempotency, Planning Failure, Pause & Cancel
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("term_status", ["COMPLETED", "FAILED", "CANCELLED", "EXPIRED"])
def test_s12_terminal_task_rejects_modification(tmp_path, term_status):
    tool = _CountingReadTool("bus.search")
    rt = _setup_runtime(tmp_path, f"s12_{term_status}", tool)
    try:
        _seed_parent_and_plan(rt, "t_term", goal="Done", status=term_status, steps=[])
        res = rt.orchestrator.modify_task_detailed(task_id="t_term", session_id="sess_9e", updated_goal="New goal")
        assert res.accepted is False
        assert res.status == ModificationStatus.REJECTED
        assert res.error_code == "TASK_TERMINAL"
    finally:
        shutdown(rt)


def test_s13_s14_cross_session_rejected_and_idempotent_replay_safe(tmp_path):
    tool = _CountingReadTool("weather.query")
    rt = _setup_runtime(tmp_path, "s13", tool)
    try:
        _seed_parent_and_plan(
            rt,
            "t_s13",
            goal="Weather Bengaluru",
            status="PAUSED",
            steps=[{"step_id": "s1", "goal": "Weather", "tool_name": "weather.query", "tool_arguments": {"location": "Bengaluru"}}],
        )
        cross = rt.orchestrator.modify_task_detailed(task_id="t_s13", session_id="other_sess", updated_goal="Weather Goa")
        assert cross.accepted is False
        assert cross.error_code == "REJECTED_SESSION_MISMATCH"

        req = TaskModificationRequest(
            modification_request_id="mod_idem_9e",
            parent_task_id="t_s13",
            session_id="sess_9e",
            updated_goal="Weather Goa",
            updated_parameters={"location": "Goa"},
        )
        first = rt.orchestrator.modify_task_detailed(req)
        second = rt.orchestrator.modify_task_detailed(req)
        assert first.accepted is True
        assert first.active_plan_version == 2
        assert second.idempotent_replay is True
        assert second.active_plan_version == 2
        assert len(rt.task_store.list_task_plans("t_s13")) == 2
    finally:
        shutdown(rt)


def test_s15_s16_replacement_planning_failure_never_restores_fenced_plan(tmp_path):
    tool = _CountingReadTool("bus.search")
    rt = _setup_runtime(tmp_path, "s15", tool)
    try:
        _seed_parent_and_plan(
            rt,
            "t_s15",
            goal="Search Chennai",
            status="PAUSED",
            steps=[{"step_id": "s1", "goal": "Search", "tool_name": "bus.search", "tool_arguments": {"destination": "Chennai"}}],
        )
        rt.orchestrator._planner_agent = PydanticAIPlannerAgent(
            model=TestModel(custom_output_args={
                "task_id": "t_s15",
                "goal": "Unknown operation",
                "plan_id": "plan_bad_v2",
                "steps": [{"step_id": "s1", "goal": "Unknown", "tool_name": "nonexistent.magic", "tool_args": {}}],
            })
        )
        fail_res = rt.orchestrator.modify_task_detailed(
            task_id="t_s15",
            session_id="sess_9e",
            updated_goal="Perform impossible undefined quantum teleportation",
            reason="Invalid change",
        )
        assert fail_res.accepted is False
        assert fail_res.status == ModificationStatus.REPLACEMENT_PLANNING_FAILED
        plans = rt.task_store.list_task_plans("t_s15")
        assert len(plans) == 1
        assert plans[0]["is_active"] is False
        assert plans[0]["status"] == "FENCED"

        # S16: Clarification-only modification parks cleanly into WAITING_FOR_USER without restoring v1
        _seed_parent_and_plan(
            rt,
            "t_s16",
            goal="Search Chennai",
            status="PAUSED",
            steps=[{"step_id": "s1", "goal": "Search", "tool_name": "bus.search", "tool_arguments": {"destination": "Chennai"}}],
        )
        rt.orchestrator._planner_agent = None
        clar_res = rt.orchestrator.modify_task_detailed(
            task_id="t_s16",
            session_id="sess_9e",
            updated_goal="Actually change it instead",
            reason="Incomplete target",
        )
        assert clar_res.accepted is False
        assert clar_res.status == ModificationStatus.CLARIFICATION_REQUIRED
        t16 = rt.task_store.get_canonical_task("t_s16")
        assert t16.status == "WAITING_FOR_USER"
        assert rt.task_store.get_active_task_plan("t_s16") is None
    finally:
        shutdown(rt)


def test_s17_s18_rapid_sequential_supersession_and_paused_continuation(tmp_path):
    tool = _CountingReadTool("weather.query")
    rt = _setup_runtime(tmp_path, "s17", tool)
    try:
        _seed_parent_and_plan(
            rt,
            "t_s17",
            goal="Weather in Delhi",
            status="PAUSED",
            steps=[{"step_id": "s1", "goal": "Weather", "tool_name": "weather.query", "tool_arguments": {"location": "Delhi"}}],
        )
        for idx, city in enumerate(("Mumbai", "Chennai", "Pune"), start=2):
            r = rt.orchestrator.modify_task_detailed(
                task_id="t_s17",
                session_id="sess_9e",
                updated_goal=f"Weather in {city}",
                variable_updates={"location": city},
            )
            assert r.accepted is True
            assert r.active_plan_version == idx

        plans = rt.task_store.list_task_plans("t_s17")
        assert len(plans) == 4
        assert [p["is_active"] for p in plans] == [False, False, False, True]
        assert plans[-1]["version"] == 4
        assert rt.task_store.get_canonical_task("t_s17").status == "PAUSED"
        assert len(tool.calls) == 0

        cont = rt.orchestrator.continue_task("t_s17", session_id="sess_9e", wait_for_completion=True, timeout=5.0)
        assert cont["accepted"] is True
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and not tool.calls:
            time.sleep(0.03)
        assert len(tool.calls) == 1
        assert tool.calls[0]["location"] == "Pune"
    finally:
        shutdown(rt)


def test_s19_s20_cancel_during_settlement_and_replan_guards(tmp_path):
    tool = _CountingReadTool("bus.search")
    tool.release = threading.Event()
    rt = _setup_runtime(tmp_path, "s19", tool)
    try:
        steps = [{"step_id": "s1", "goal": "Search BLR->HYD", "tool_name": "bus.search", "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"}}]
        _seed_parent_and_plan(rt, "t_s19", goal="Search BLR->HYD", status="RUNNING", steps=steps)
        graph_v1 = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_s19"), rt.task_store.get_active_task_plan("t_s19"), []
        )
        rt.orchestrator._schedule_parent(
            OrchestrationRequest(task_id="t_s19", goal="Search BLR->HYD", session_id="sess_9e", conversation_id="conv_9e"),
            graph_v1,
            wait_for_completion=False,
        )
        assert tool.entered.wait(timeout=3.0)

        mres = rt.orchestrator.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_s19",
                session_id="sess_9e",
                updated_goal="Search Pune",
                updated_parameters={"destination": "Pune"},
                wait_for_settlement=False,
            )
        )
        assert mres.status == ModificationStatus.WAITING_FOR_SETTLEMENT

        rt.orchestrator.cancel_task_detailed("t_s19", reason="Abort mid settlement", session_id="sess_9e")
        tool.release.set()
        deadline19 = time.monotonic() + 3.0
        while time.monotonic() < deadline19:
            t_mid = rt.task_store.get_canonical_task("t_s19")
            if t_mid and t_mid.status == "CANCELLED" and not t_mid.modification_pending:
                break
            time.sleep(0.02)
        t_after = rt.task_store.get_canonical_task("t_s19")
        assert t_after.status == "CANCELLED"
        assert rt.task_store.get_active_task_plan("t_s19") is None

        assert rt.orchestrator.replan_task("t_s19", reason="Late replan") is None
    finally:
        if tool.release is not None:
            tool.release.set()
        shutdown(rt)


# ---------------------------------------------------------------------------
# S21 - S30: Continue Guards, Reconciliation Deltas, Partial Index & Events
# ---------------------------------------------------------------------------


def test_s21_s22_s23_continue_task_safety_gates(tmp_path):
    tool = _CountingReadTool("weather.query")
    rt = _setup_runtime(tmp_path, "s21", tool)
    try:
        _seed_parent_and_plan(rt, "t_unk_c", goal="Unknown", status="OUTCOME_UNKNOWN", steps=[])
        c_unk = rt.orchestrator.continue_task("t_unk_c", session_id="sess_9e")
        assert c_unk["accepted"] is False
        assert c_unk["code"] == "OUTCOME_UNKNOWN_BLOCKED"

        _seed_parent_and_plan(rt, "t_app_c", goal="Send msg", status="WAITING_FOR_APPROVAL", steps=[])
        rt.approval_manager.create_pending_approval(
            task_id="t_app_c:v1:s1",
            session_id="sess_9e",
            turn_id="turn_21",
            agent_identity="executor",
            tool_name="bus.book",
            operation="book",
            canonical_resource_id="res_21",
            arguments={"x": 1},
            human_preview_text="Needs approval",
            parent_task_id="t_app_c",
            plan_id="plan_t_app_c_v1",
            plan_version="1",
            step_id="s1",
        )
        c_app = rt.orchestrator.continue_task("t_app_c", session_id="sess_9e")
        assert c_app["accepted"] is False
        assert c_app["code"] == "APPROVAL_STILL_REQUIRED"

        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="t_clar_c",
                goal="Book bus",
                session_id="sess_9e",
                status="WAITING_FOR_USER",
                pending_question="Which destination city?",
            )
        )
        c_clar = rt.orchestrator.continue_task("t_clar_c", session_id="sess_9e")
        assert c_clar["accepted"] is False
        assert c_clar["code"] == "CLARIFICATION_REQUIRED"

        c_miss = rt.orchestrator.continue_task("nonexistent", session_id="sess_9e")
        assert c_miss["accepted"] is False
        assert c_miss["code"] == "NO_ACTIVE_TASK"
    finally:
        shutdown(rt)


def test_s24_s25_s26_s27_s28_s29_s30_reconciliation_indexes_cas_and_events(tmp_path):
    tool = _CountingReadTool("bus.search")
    rt = _setup_runtime(tmp_path, "s24", tool)
    try:
        steps = [
            {
                "step_id": "leg1_blr_hyd",
                "goal": "Search buses Bengaluru to Hyderabad",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"},
                "status": "COMPLETED",
                "input_context": {"preserved_verified": True},
            },
            {
                "step_id": "leg2_hyd_chn",
                "goal": "Search buses Hyderabad to Chennai",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"},
                "dependencies": ["leg1_blr_hyd"],
            },
        ]
        _seed_parent_and_plan(rt, "t_s24", goal="Search Bengaluru to Hyderabad then Chennai", status="PAUSED", steps=steps)
        rt.task_store.create_execution_attempt(
            attempt_id="att_24",
            task_id="t_s24:v1:leg1_blr_hyd",
            tool_name="bus.search",
            operation="search",
            canonical_resource_id="res_24",
            canonical_arg_digest="dig_24",
            status="SUCCEEDED",
        )

        res = rt.orchestrator.modify_task_detailed(
            task_id="t_s24",
            session_id="sess_9e",
            updated_goal="Search Mysuru to Hyderabad then Chennai",
            variable_updates={"origin": "Mysuru"},
            reason="From Mysuru instead of Bengaluru",
        )
        assert res.accepted is True
        assert "leg1_blr_hyd" in res.superseded_step_ids
        assert "leg1_blr_hyd" not in res.preserved_step_ids

        v2 = rt.task_store.get_active_task_plan("t_s24")
        assert v2 is not None
        assert "leg1_blr_hyd" in v2["reconciled_summary"]["superseded_step_ids"]

        stale_cas = rt.orchestrator.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_s24",
                session_id="sess_9e",
                expected_plan_id="plan_t_s24_v1",
                expected_plan_version=1,
                updated_goal="Stale modification",
                updated_parameters={"origin": "Goa"},
            )
        )
        assert stale_cas.accepted is False
        assert stale_cas.status == ModificationStatus.VERSION_CONFLICT
        assert rt.task_store.get_active_task_plan("t_s24")["version"] == 2

        appr_id = rt.approval_manager.create_pending_approval(
            task_id="t_s24:v2:leg1_blr_hyd",
            session_id="sess_9e",
            turn_id="turn_26",
            agent_identity="executor",
            tool_name="bus.book",
            operation="book",
            canonical_resource_id="res_26",
            arguments={"origin": "Mysuru"},
            human_preview_text="Confirm",
            parent_task_id="t_s24",
            plan_id="plan_t_s24_v2",
            plan_version="2",
            step_id="leg1_blr_hyd",
        )
        rt.approval_manager.record_human_decision(appr_id, approved=True, user_id="u1", session_id="sess_9e")
        rt.task_store.admit_modification_and_fence_tx(
            modification_request_id="mod_s26_fence",
            parent_task_id="t_s24",
            session_id="sess_9e",
            expected_plan_version=2,
        )
        rt.task_store.create_execution_attempt(
            attempt_id="att_26",
            task_id="t_s24:v2:leg1_blr_hyd",
            tool_name="bus.book",
            operation="book",
            canonical_resource_id="res_26",
            canonical_arg_digest=rt.approval_manager.get_approval(appr_id)["canonical_arg_digest"],
            lease_id="lease_26",
            status="PREPARING",
        )
        with pytest.raises(Exception):
            rt.approval_manager.claim_approval_for_attempt(
                "att_26",
                appr_id,
                "lease_26",
            )

        fenced_step = Task(
            task_id="t_s24:v2:leg1_blr_hyd",
            parent_task_id="t_s24",
            step_id="leg1_blr_hyd",
            tool_name="bus.book",
            tool_arguments={},
            input_context={"parent_task_id": "t_s24", "plan_id": "plan_t_s24_v2", "plan_version": "2"},
        )
        fenced_step.transition_to(TaskStatus.WAITING_FOR_CONFIRMATION, force=True)
        rt.scheduler._tasks[fenced_step.task_id] = fenced_step
        assert rt.scheduler.confirm_task(fenced_step.task_id, appr_id) is False

        with pytest.raises(sqlite3.IntegrityError):
            with rt.task_store._conn() as conn:
                conn.execute(
                    "INSERT INTO task_plans (plan_id, task_id, version, status, plan_data, is_active, created_at, updated_at) "
                    "VALUES ('p_dup_1', 't_dup', 1, 'VALIDATED', '{}', 1, 1.0, 1.0)"
                )
                conn.execute(
                    "INSERT INTO task_plans (plan_id, task_id, version, status, plan_data, is_active, created_at, updated_at) "
                    "VALUES ('p_dup_2', 't_dup', 2, 'VALIDATED', '{}', 1, 1.0, 1.0)"
                )

        ev_types = [e["event_type"] for e in rt.task_store.get_task_events("t_s24", limit=50)]
        assert "MODIFICATION_ADMITTED" in ev_types
        assert "PLAN_FENCED" in ev_types
        assert "PLAN_SUPERSEDED" in ev_types
        assert "PLAN_ACTIVATED" in ev_types
    finally:
        shutdown(rt)
