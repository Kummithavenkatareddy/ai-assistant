"""
Phase 9F Comprehensive Runtime Stabilization, Invocation Safety, Bounded Resource,
Clarification Continuation, Migration Coexistence & Shutdown Isolation Tests (WP1-WP7, WP12).
All tests run offline under TESTING=1 using deterministic barriers, isolated SQLite DBs,
and fake external adapters.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List

import pytest

from agents._concurrency import AgentCapacityExceededError, BoundedAgentCallRunner
from bootstrap.composition import build_runtime, has_active_runtimes
from bootstrap.lifecycle import shutdown
from contracts.action_result import ActionResult
from contracts.agents.orchestration import (
    ModificationStatus,
    OrchestrationRequest,
    StepDisposition,
    TaskModificationRequest,
)
from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.schemas import PermissionLevel, ToolSchema
from contracts.task_state import CanonicalTaskState
from execution.tools.base import BaseTool
from execution.verification.base import BaseVerifier
from interaction.input_pipeline import UnifiedInputPipeline
from orchestration.planning.validator import PlanValidationError, PlanValidator
from orchestration.task_graph.states import TaskStatus
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from persistence.migrations.v001_task_approval_schema import (
    TASK_APPROVAL_MIGRATIONS,
    ensure_task_approval_schema,
)
from persistence.migrations.v002_contacts_schema import CONTACTS_MIGRATIONS, ensure_contacts_schema
from persistence.migrations.v003_memory_schema import (
    ensure_authoritative_memory_schema,
    ensure_layered_memory_schema,
    ensure_memory_manager_schema,
)
from persistence.task_state_store import TaskStateStore
from providers.llm.factory import close_provider_sessions, get_provider


class _FakeReadTool(BaseTool):
    def __init__(self, name: str = "bus.search") -> None:
        super().__init__(
            name=name,
            description=f"Fake {name}",
            input_schema=ToolSchema(name=name, description="Read search", parameters={}),
            permission_level=PermissionLevel.READ_ONLY,
            has_verification=True,
        )
        self.calls: List[Dict[str, Any]] = []
        self.entered: threading.Event | None = None
        self.release: threading.Event | None = None

    def _do_execute(self, params, context=None, cancellation_token=None):
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            self.release.wait(timeout=5.0)
        self.calls.append(dict(params or {}))
        return ActionResult(
            success=True,
            action=self.name,
            data={"buses": [{"origin": params.get("origin"), "destination": params.get("destination")}]},
            message="Search ok",
            verified=True,
            verification_status="VERIFIED",
        )

    def verify(self, params, result, context=None):
        result.verified = True
        result.verification_status = "VERIFIED"
        return result


class _FakeSensitiveTool(BaseTool):
    def __init__(self, name: str = "bus.book") -> None:
        super().__init__(
            name=name,
            description=f"Fake sensitive {name}",
            input_schema=ToolSchema(name=name, description="Book ticket", parameters={}),
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            has_verification=True,
        )
        self.calls: List[Dict[str, Any]] = []
        self.entered: threading.Event | None = None
        self.release: threading.Event | None = None

    def _do_execute(self, params, context=None, cancellation_token=None):
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            self.release.wait(timeout=5.0)
        self.calls.append(dict(params or {}))
        return ActionResult(
            success=True,
            action=self.name,
            data={"booking_id": "bk_9f_1", **dict(params or {})},
            message="Booked",
            verified=True,
            verification_status="VERIFIED",
        )

    def verify(self, params, result, context=None):
        result.verified = True
        result.verification_status = "VERIFIED"
        return result


class _AlwaysPassVerifier(BaseVerifier):
    def verify(
        self,
        action_result: ActionResult,
        context: Dict[str, Any] | None = None,
    ) -> ActionResult:
        action_result.verified = True
        action_result.verification_status = "VERIFIED"
        action_result.verification_details = {"source": "fake_verifier"}
        return action_result


def _setup_rt(tmp_path: Path, name: str, *tools: BaseTool):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / f"{name}.db"))
    for t in tools:
        rt.scheduler.tool_calling_layer.registry.register(t, overwrite=True)
        rt.scheduler.verifier_agent.registry.register_verifier(t.name, _AlwaysPassVerifier())
    return rt


def _seed_parent_and_plan(rt, tid: str, *, goal: str, status: str, steps: List[Dict[str, Any]], session_id: str = "sess_9f"):
    plan_id = f"plan_{tid}_v1"
    rt.task_store.create_canonical_task_once(
        CanonicalTaskState(
            task_id=tid,
            goal=goal,
            session_id=session_id,
            conversation_id="conv_9f",
            status=status,
            active_plan_id=plan_id,
            active_plan_version=1,
        )
    )
    rt.task_store.persist_lifecycle_event(
        tid,
        "REQUEST_ACCEPTED",
        {
            "task_id": tid,
            "goal": goal,
            "session_id": session_id,
            "conversation_id": "conv_9f",
        },
    )
    full_steps = []
    id_map = {st["step_id"]: f"{tid}:v1:{st['step_id']}" for st in steps}
    for st in steps:
        sid = st["step_id"]
        full_steps.append(
            {
                "task_id": id_map[sid],
                "step_id": sid,
                "parent_task_id": tid,
                "session_id": session_id,
                "goal": st.get("goal", sid),
                "tool_name": st["tool_name"],
                "tool_arguments": dict(st.get("tool_arguments") or {}),
                "dependencies": [id_map[d] for d in (st.get("dependencies") or [])],
                "permission_level": st.get("permission_level", "READ_ONLY"),
                "confirmation_state": st.get("confirmation_state"),
                "status": st.get("status", "CREATED"),
                "input_context": {
                    "parent_task_id": tid,
                    "plan_id": plan_id,
                    "plan_version": 1,
                    "step_id": sid,
                    **dict(st.get("input_context") or {}),
                },
                "required_resources": [],
                "timeout": 30.0,
            }
        )
    rt.task_store.save_task_plan(
        plan_id,
        tid,
        1,
        {"graph_id": plan_id, "goal": goal, "tasks": full_steps},
        status="VALIDATED",
    )
    return plan_id


# ---------------------------------------------------------------------------
# WP1 — Invocation Safety Closure & Deterministic Race Barriers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "barrier_stage",
    [
        "initial_eligibility",
        "dispatch_claim",
        "invoking_boundary",
    ],
)
def test_wp1_modification_wins_at_pre_invocation_barriers_zero_adapter_calls(tmp_path, barrier_stage):
    tool = _FakeReadTool("bus.search")
    rt = _setup_rt(tmp_path, f"wp1_mod_{barrier_stage}", tool)
    try:
        steps = [
            {
                "step_id": "s1",
                "goal": "Search Hyderabad to Chennai",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"},
            }
        ]
        plan_id = _seed_parent_and_plan(rt, "t_bar_mod", goal="Search Chennai", status="RUNNING", steps=steps)

        reached = threading.Event()
        proceed = threading.Event()

        def _hook(stage: str, info: Dict[str, Any]) -> None:
            if stage == barrier_stage and not reached.is_set():
                # First hit is v1's s1
                reached.set()
                proceed.wait(timeout=5.0)

        if barrier_stage == "dispatch_claim":
            rt.scheduler.set_test_barrier_hook(_hook)
        elif barrier_stage == "initial_eligibility":
            rt.scheduler.set_test_barrier_hook(_hook)
        else:
            rt.scheduler.tool_calling_layer.set_test_barrier_hook(_hook)

        graph = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_bar_mod"),
            rt.task_store.get_active_task_plan("t_bar_mod"),
            [],
        )
        rt.orchestrator._schedule_parent(
            OrchestrationRequest(task_id="t_bar_mod", goal="Search Chennai", session_id="sess_9f"),
            graph,
            wait_for_completion=False,
        )
        assert reached.wait(timeout=4.0), f"Did not reach barrier '{barrier_stage}'"

        # Modification runs and fences v1 BEFORE v1 crosses invoking boundary
        adm = rt.task_store.admit_modification_and_fence_tx(
            modification_request_id=f"mod_{barrier_stage}",
            parent_task_id="t_bar_mod",
            session_id="sess_9f",
            expected_plan_id=plan_id,
            expected_plan_version=1,
        )
        assert adm["admitted"] is True
        rt.scheduler.fence_parent_plan("t_bar_mod", plan_id=plan_id, reason="Mod wins before invocation")

        proceed.set()
        ev = rt.scheduler._graph_events.get(plan_id)
        if ev:
            ev.wait(timeout=3.0)

        # Obsolete v1 adapter MUST NOT invoke!
        assert len(tool.calls) == 0
    finally:
        rt.scheduler.set_test_barrier_hook(None)
        rt.scheduler.tool_calling_layer.set_test_barrier_hook(None)
        shutdown(rt)


def test_wp1_sensitive_atomic_invoking_boundary_fenced_inside_begin_immediate(tmp_path):
    book = _FakeSensitiveTool("bus.book")
    rt = _setup_rt(tmp_path, "wp1_sens_atomic", book)
    try:
        steps = [
            {
                "step_id": "s1",
                "goal": "Book Chennai bus",
                "tool_name": "bus.book",
                "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"},
                "permission_level": "CONFIRMATION_REQUIRED",
                "confirmation_state": "CONFIRMED",
            }
        ]
        plan_id = _seed_parent_and_plan(rt, "t_sens_bar", goal="Book Chennai", status="RUNNING", steps=steps)
        appr_id = rt.approval_manager.create_pending_approval(
            task_id="t_sens_bar:v1:s1",
            session_id="sess_9f",
            turn_id="turn_1",
            agent_identity="executor",
            tool_name="bus.book",
            operation="book",
            canonical_resource_id="bus.book",
            arguments={"origin": "Hyderabad", "destination": "Chennai"},
            human_preview_text="Book Chennai bus",
            parent_task_id="t_sens_bar",
            plan_id=plan_id,
            plan_version="1",
            step_id="s1",
        )
        rt.approval_manager.record_human_decision(approval_id=appr_id, approved=True, session_id="sess_9f")

        inv_barrier = threading.Event()
        inv_release = threading.Event()

        def _tcl_hook(stage: str, info: Dict[str, Any]) -> None:
            if stage == "invoking_boundary" and not inv_barrier.is_set():
                inv_barrier.set()
                inv_release.wait(timeout=5.0)

        rt.scheduler.tool_calling_layer.set_test_barrier_hook(_tcl_hook)
        graph = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_sens_bar"),
            rt.task_store.get_active_task_plan("t_sens_bar"),
            [],
        )
        for t in graph.get_all_tasks():
            t.confirmation_state = "CONFIRMED"
            t.execution_context["approved_approval_id"] = appr_id

        rt.orchestrator._schedule_parent(
            OrchestrationRequest(task_id="t_sens_bar", goal="Book Chennai", session_id="sess_9f"),
            graph,
            wait_for_completion=False,
        )
        assert inv_barrier.wait(timeout=4.0)

        # Admitting modification & fencing AFTER capability issuance but BEFORE record_invoking_boundary
        # must force atomic BEGIN IMMEDIATE INVOKING boundary to abort with ZERO adapter invocations!
        adm = rt.task_store.admit_modification_and_fence_tx(
            modification_request_id="mod_atomic_fence",
            parent_task_id="t_sens_bar",
            session_id="sess_9f",
            expected_plan_id=plan_id,
            expected_plan_version=1,
        )
        assert adm["admitted"] is True
        rt.approval_manager.revoke_approvals_for_plan(parent_task_id="t_sens_bar", plan_id=plan_id, obsolete_plan_version=1)
        inv_release.set()

        ev = rt.scheduler._graph_events.get(plan_id)
        if ev:
            ev.wait(timeout=3.0)
        assert len(book.calls) == 0
    finally:
        rt.scheduler.tool_calling_layer.set_test_barrier_hook(None)
        shutdown(rt)


def test_wp1_late_old_graph_finalization_callback_cannot_overwrite_v2_parent(tmp_path):
    rt = _setup_rt(tmp_path, "wp1_late_cb", _FakeReadTool("bus.search"))
    try:
        steps = [{"step_id": "s1", "goal": "Search A to B", "tool_name": "bus.search", "tool_arguments": {"origin": "A", "destination": "B"}}]
        plan_v1_id = _seed_parent_and_plan(rt, "t_late", goal="Search A to B", status="RUNNING", steps=steps)

        # Simulate replacement activation to v2
        adm = rt.task_store.admit_modification_and_fence_tx(
            modification_request_id="mod_late",
            parent_task_id="t_late",
            session_id="sess_9f",
            expected_plan_id=plan_v1_id,
            expected_plan_version=1,
        )
        assert adm["admitted"] is True
        ok_act, _, _ = rt.task_store.activate_replacement_plan_tx(
            modification_request_id="mod_late",
            parent_task_id="t_late",
            prior_plan_id=plan_v1_id,
            candidate_plan_id="plan_t_late_v2",
            candidate_version=2,
            candidate_plan_data={"graph_id": "plan_t_late_v2", "goal": "Search A to C", "tasks": []},
            updated_goal="Search A to C",
            updated_variables={},
            updated_constraints=[],
            next_parent_status="RUNNING",
        )
        assert ok_act is True

        # Invoke stale v1 finalization callback directly — CAS must ignore it completely!
        from orchestration.scheduling.models import GraphExecutionResult

        old_graph = TaskGraph(graph_id=plan_v1_id, session_id="sess_9f")
        old_step = Task(task_id="t_late:v1:s1", parent_task_id="t_late", step_id="s1", goal="Search A to B", tool_name="bus.search")
        old_graph.add_task(old_step)
        old_gres = GraphExecutionResult(
            graph_id=plan_v1_id,
            status="COMPLETED",
            completed_tasks=["t_late:v1:s1"],
            task_results={
                "t_late:v1:s1": ActionResult(success=True, action="bus.search", verified=True, verification_status="VERIFIED")
            },
        )
        res = rt.orchestrator._finalize_parent(
            OrchestrationRequest(task_id="t_late", goal="Search A to B", session_id="sess_9f"),
            old_graph,
            old_gres,
        )
        assert "superseded plan" in res.summary.lower()
        cur = rt.task_store.get_canonical_task("t_late")
        assert cur.status == "RUNNING"
        assert cur.active_plan_id == "plan_t_late_v2"
        assert cur.active_plan_version == 2
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# WP2 — Completed-Effect Reconciliation Safety & Verification Provenance
# ---------------------------------------------------------------------------


def test_wp2_unverified_succeeded_attempt_not_preserved_and_planner_cannot_forge(tmp_path):
    tool = _FakeReadTool("bus.search")
    rt = _setup_rt(tmp_path, "wp2_unver", tool)
    try:
        steps = [
            {
                "step_id": "leg1",
                "goal": "Search Bengaluru to Hyderabad",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"},
                "status": "COMPLETED",
                "input_context": {"preserved_verified": True},  # Planner/fixture marker WITHOUT verification evidence!
            },
            {
                "step_id": "leg2",
                "goal": "Search Hyderabad to Chennai",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"},
                "dependencies": ["leg1"],
            },
        ]
        _seed_parent_and_plan(rt, "t_unver", goal="Search Bengaluru to Hyderabad then Chennai", status="RUNNING", steps=steps)
        # Execution attempt says SUCCEEDED, but NO VERIFICATION_REPORT / EXECUTION_REPORT(verified=True) / artifact exists!
        rt.task_store.create_execution_attempt(
            attempt_id="att_unver_leg1",
            task_id="t_unver:v1:leg1",
            tool_name="bus.search",
            operation="search",
            canonical_resource_id="res_1",
            canonical_arg_digest="dig_1",
            status="SUCCEEDED",
        )

        attempts = rt.task_store.get_parent_and_child_execution_attempts("t_unver")
        prior_plan = rt.task_store.get_active_task_plan("t_unver")
        reconciled = rt.orchestrator._modification_coordinator._reconcile_steps(
            prior_plan=prior_plan,
            attempts=attempts,
            updated_goal="Search Bengaluru to Hyderabad then Pune",
            updated_parameters={"destination": "Pune"},
            modification_text="Actually Hyderabad to Pune instead",
        )
        by_sid = {r.step_id: r for r in reconciled}
        assert by_sid["leg1"].verified is False
        assert by_sid["leg1"].disposition == StepDisposition.REVALIDATE

        # Replacement validator also rejects forged preserved_verified / swapped parameters / swapped tools
        validator = PlanValidator(tool_registry=rt.tool_registry)
        forged_contract = PlanProposalContract(
            plan_id="p_forged",
            task_id="t_unver",
            goal="Forged",
            explanation="Forged preserved step",
            steps=[
                StepPlanContract(
                    step_id="leg1",
                    goal="Forged",
                    tool_name="bus.search",
                    tool_args={"origin": "Bengaluru", "destination": "Hyderabad"},
                    context={"preserved_verified": True, "preserved_from_step_id": "leg1"},
                )
            ],
        )
        with pytest.raises(PlanValidationError, match="non-verified|non-preservable"):
            validator.validate_replacement(
                forged_contract,
                expected_task_id="t_unver",
                reconciled_steps=[r.to_dict() for r in reconciled],
                prior_plan_data=prior_plan["plan_data"],
            )
    finally:
        shutdown(rt)


def test_wp2_changed_upstream_dependency_invalidates_downstream_verified_step(tmp_path):
    rt = _setup_rt(tmp_path, "wp2_dep_inv", _FakeReadTool("bus.search"))
    try:
        steps = [
            {
                "step_id": "s1",
                "goal": "Search Mysuru buses",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"},
            },
            {
                "step_id": "s2",
                "goal": "Filter observation from s1",
                "tool_name": "bus.search",
                "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"},
                "dependencies": ["s1"],
            },
        ]
        plan_id = _seed_parent_and_plan(rt, "t_dep_inv", goal="Search Bengaluru to Hyderabad then Chennai", status="RUNNING", steps=steps)
        for sid in ("s1", "s2"):
            rt.task_store.persist_lifecycle_event(
                "t_dep_inv",
                "VERIFICATION_REPORT",
                {
                    "plan_id": plan_id,
                    "child_task_id": f"t_dep_inv:v1:{sid}",
                    "step_id": sid,
                    "report": {"verified": True, "verification_status": "VERIFIED"},
                },
            )

        reconciled = rt.orchestrator._modification_coordinator._reconcile_steps(
            prior_plan=rt.task_store.get_active_task_plan("t_dep_inv"),
            attempts=[],
            updated_goal="Search Mysuru to Hyderabad then Chennai",
            updated_parameters={"origin": "Mysuru"},
            modification_text="From Mysuru instead of Bengaluru",
        )
        by_sid = {r.step_id: r for r in reconciled}
        assert by_sid["s1"].disposition == StepDisposition.SUPERSEDE
        # Downstream step s2 depends on invalidated upstream step s1 -> must ALSO become SUPERSEDE!
        assert by_sid["s2"].disposition == StepDisposition.SUPERSEDE
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# WP3 — Scheduler Registry Retention & Bounded Memory (GAP-15)
# ---------------------------------------------------------------------------


def test_wp3_scheduler_retires_terminal_graphs_while_preserving_active_and_waiting_and_unknown(tmp_path):
    tool = _FakeReadTool("bus.search")
    rt = _setup_rt(tmp_path, "wp3_ret", tool)
    sched = rt.scheduler
    sched._max_retained_terminal_graphs = 2
    try:
        # 1. Execute 6 terminal graphs -> active registries stay bounded (<= 2) while retired IDs block reuse
        retired_gids = []
        for idx in range(6):
            tid = f"t_ret_{idx}"
            pid = _seed_parent_and_plan(
                rt,
                tid,
                goal=f"Term {idx}",
                status="RUNNING",
                steps=[{"step_id": "s1", "goal": f"Term {idx}", "tool_name": "bus.search", "tool_arguments": {"idx": idx}}],
                session_id="s_ret",
            )
            g = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
                rt.task_store.get_canonical_task(tid),
                rt.task_store.get_active_task_plan(tid),
                [],
            )
            retired_gids.append(g.graph_id)
            res = sched.execute_graph(g, timeout=4.0)
            assert res.status == "COMPLETED"

        stats = sched.get_retention_stats()
        assert stats["graphs"] <= 2
        assert stats["tasks"] <= 2
        assert stats["graph_results"] <= 2
        assert stats["graph_cancellations"] <= 2
        assert stats["retired_graph_ids"] >= 4

        # Retired graph ID cannot be resubmitted to gain dispatch authority
        first_gid = retired_gids[0]
        dup = TaskGraph(graph_id=first_gid, session_id="s_ret")
        dup.add_task(Task(task_id=f"{first_gid}:new", goal="Dup", tool_name="bus.search"))
        dup_sub = sched.submit_graph(dup)
        assert dup_sub.accepted is False

        # 2. Protected graphs: OUTCOME_UNKNOWN and WAITING_FOR_CONFIRMATION are NEVER pruned by sweep!
        g_unk = TaskGraph(graph_id="g_unk_keep", session_id="s_ret")
        t_unk = Task(task_id="g_unk_keep:s1", goal="Unknown step", tool_name="bus.search")
        t_unk.transition_to(TaskStatus.OUTCOME_UNKNOWN, reason="uncertain", force=True)
        g_unk.add_task(t_unk)
        sched._graphs["g_unk_keep"] = g_unk
        sched._tasks["g_unk_keep:s1"] = t_unk
        sched._graph_to_tasks["g_unk_keep"] = {"g_unk_keep:s1"}
        sched._task_to_graph["g_unk_keep:s1"] = "g_unk_keep"
        sched._terminal_graph_order["g_unk_keep"] = time.time()

        swept = sched.sweep_retired_graphs(keep_recent=0)
        assert swept >= 0
        assert "g_unk_keep" in sched._graphs
        assert "g_unk_keep:s1" in sched._tasks
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# WP4 — Bounded Settlement Coordination & Shutdown Isolation
# ---------------------------------------------------------------------------


def test_wp4_settlement_bounded_capacity_and_shutdown_preserves_durable_state(tmp_path):
    tool = _FakeReadTool("bus.search")
    tool.entered = threading.Event()
    tool.release = threading.Event()
    rt = _setup_rt(tmp_path, "wp4_bound", tool)
    try:
        steps = [{"step_id": "s1", "goal": "Run step", "tool_name": "bus.search", "tool_arguments": {"origin": "A", "destination": "B"}}]
        plan_id = _seed_parent_and_plan(rt, "t_set_shut", goal="Run step", status="RUNNING", steps=steps)
        graph = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_set_shut"),
            rt.task_store.get_active_task_plan("t_set_shut"),
            [],
        )
        rt.orchestrator._schedule_parent(
            OrchestrationRequest(task_id="t_set_shut", goal="Run step", session_id="sess_9f"),
            graph,
            wait_for_completion=False,
        )
        assert tool.entered.wait(timeout=3.0)

        # Exhaust settlement slots synchronously cleanly
        coord = rt.orchestrator._modification_coordinator
        held = 0
        while coord._settlement_slots.acquire(blocking=False):
            held += 1
        try:
            cap_res = coord.modify_task_detailed(
                TaskModificationRequest(
                    parent_task_id="t_set_shut",
                    session_id="sess_9f",
                    updated_goal="Updated while saturated",
                    wait_for_settlement=False,
                )
            )
            assert cap_res.accepted is False
            assert cap_res.error_code == "SETTLEMENT_CAPACITY_EXCEEDED"
        finally:
            for _ in range(held):
                coord._settlement_slots.release()

        # Re-open a clean task and test shutdown during WAITING_FOR_SETTLEMENT
        plan_id2 = _seed_parent_and_plan(rt, "t_set_shut2", goal="Run step 2", status="RUNNING", steps=[
            {"step_id": "s1", "goal": "Run step 2", "tool_name": "bus.search", "tool_arguments": {"origin": "C", "destination": "D"}}
        ])
        graph2 = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_set_shut2"),
            rt.task_store.get_active_task_plan("t_set_shut2"),
            [],
        )
        rt.orchestrator._schedule_parent(
            OrchestrationRequest(task_id="t_set_shut2", goal="Run step 2", session_id="sess_9f"),
            graph2,
            wait_for_completion=False,
        )
        settle_res = coord.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_set_shut2",
                session_id="sess_9f",
                updated_goal="Updated before shutdown",
                wait_for_settlement=False,
            )
        )
        assert settle_res.status == ModificationStatus.WAITING_FOR_SETTLEMENT
        assert coord.get_settlement_stats()["active_settlements"] <= coord.MAX_PENDING_SETTLEMENTS

        # Shut down runtime during settlement -> settlement worker wakes & exits without activating replacement
        shutdown(rt)
        tool.release.set()
        assert coord.is_shutdown is True
        check_store = TaskStateStore(db_path=str(tmp_path / "wp4_bound.db"))
        p_after = check_store.get_canonical_task("t_set_shut2")
        assert p_after is not None
        assert p_after.active_plan_id == plan_id2
        assert p_after.active_plan_version == 1
    finally:
        tool.release.set()
        shutdown(rt)


# ---------------------------------------------------------------------------
# WP5 — Clarification Continuation & Idempotency Conflict Integrity
# ---------------------------------------------------------------------------


def test_wp5_end_to_end_modification_clarification_continuation_and_idempotency_conflicts(tmp_path):
    tool = _FakeReadTool("browser.search_buses")
    rt = _setup_rt(tmp_path, "wp5_clar", tool)
    try:
        steps = [
            {
                "step_id": "s1",
                "goal": "Search buses from Bengaluru to Hyderabad",
                "tool_name": "browser.search_buses",
                "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"},
            }
        ]
        _seed_parent_and_plan(
            rt,
            "t_clar",
            goal="Search buses from Bengaluru to Hyderabad",
            status="PAUSED",
            steps=steps,
            session_id="sess_clar",
        )
        pipe = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=rt.main_agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )

        # Turn 1: Incomplete modification -> CLARIFICATION_REQUIRED (prior v1 stays FENCED, pending_modification_id retained)
        pipe.submit("TEXT", "Change the destination", metadata={"session_id": "sess_clar"})
        mid = rt.task_store.get_canonical_task("t_clar")
        assert mid.status == "WAITING_FOR_USER"
        assert mid.pending_modification_id
        assert rt.task_store.get_task_plan_by_id("plan_t_clar_v1")["status"] == "FENCED"

        # Turn 2: Bare slot answer "Chennai." -> resumes SAME task, SAME session, activates v2 atomically!
        pipe.submit("TEXT", "Chennai.", metadata={"session_id": "sess_clar"})
        after = rt.task_store.get_canonical_task("t_clar")
        assert after.active_plan_version == 2
        assert after.active_plan_id == "plan_t_clar_v2"
        assert not after.pending_modification_id
        v2 = rt.task_store.get_active_task_plan("t_clar")
        assert v2["plan_data"]["tasks"][0]["tool_arguments"]["destination"] == "Chennai"
        assert rt.task_store.get_task_plan_by_id("plan_t_clar_v1")["status"] == "SUPERSEDED"

        # Idempotency conflict check on dedicated PAUSED task (zero worker completion race):
        # same modification_request_id with identical payload replays; changed payload/task/session rejects!
        _seed_parent_and_plan(
            rt,
            "t_idem",
            goal="Search buses from Bengaluru to Hyderabad",
            status="PAUSED",
            steps=steps,
            session_id="sess_clar",
        )
        req1 = TaskModificationRequest(
            modification_request_id="mod_idem_conflict",
            parent_task_id="t_idem",
            session_id="sess_clar",
            updated_goal="Search buses from Bengaluru to Pune",
            updated_parameters={"destination": "Pune"},
        )
        r1 = rt.orchestrator.modify_task_detailed(req1)
        assert r1.accepted is True

        req_same = TaskModificationRequest(
            modification_request_id="mod_idem_conflict",
            parent_task_id="t_idem",
            session_id="sess_clar",
            updated_goal="Search buses from Bengaluru to Pune",
            updated_parameters={"destination": "Pune"},
        )
        r_replay = rt.orchestrator.modify_task_detailed(req_same)
        assert r_replay.idempotent_replay is True
        assert rt.task_store.get_active_task_plan("t_idem")["version"] == 2

        req_mutated = TaskModificationRequest(
            modification_request_id="mod_idem_conflict",
            parent_task_id="t_idem",
            session_id="sess_clar",
            updated_goal="Search buses from Bengaluru to Goa",
            updated_parameters={"destination": "Goa"},
        )
        r_conflict = rt.orchestrator.modify_task_detailed(req_mutated)
        assert r_conflict.accepted is False
        assert r_conflict.status == ModificationStatus.REJECTED
        assert r_conflict.error_code == "IDEMPOTENCY_KEY_CONFLICT"
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# WP6 — Migration Registry Coexistence & Rollback Safety
# ---------------------------------------------------------------------------


def test_wp6_migration_coexistence_and_duplicate_active_plan_rollback(tmp_path):
    # 1. Shared single SQLite DB applying task/approval + contacts + all 3 memory domains
    shared_db = tmp_path / "shared_coexist.db"
    conn = sqlite3.connect(str(shared_db))
    conn.row_factory = sqlite3.Row
    try:
        applied_ta = ensure_task_approval_schema(conn)
        applied_co = ensure_contacts_schema(conn)
        applied_mm = ensure_memory_manager_schema(conn)
        applied_lm = ensure_layered_memory_schema(conn)
        applied_au = ensure_authoritative_memory_schema(conn)
        assert "005_phase9e_plan_versioning_and_modifications" in applied_ta
        assert "005_contacts_base_table" in applied_co
        assert "008_memory_manager_tables" in applied_mm
        assert "009_layered_memory_tables" in applied_lm
        assert "010_authoritative_memory_tables" in applied_au

        # Repeated run is strict no-op idempotency
        assert ensure_task_approval_schema(conn) == []
        assert ensure_contacts_schema(conn) == []
    finally:
        conn.close()

    # 2. Historical pre-9E DB with duplicate active rows rolls back migration 005 atomically on conflict
    conflict_db = tmp_path / "conflict_mig.db"
    c2 = sqlite3.connect(str(conflict_db))
    c2.row_factory = sqlite3.Row
    try:
        from persistence.migrations.runner import SchemaMigrationError, run_migrations

        run_migrations(c2, TASK_APPROVAL_MIGRATIONS[:4])
        c2.execute("ALTER TABLE task_plans ADD COLUMN is_active INTEGER NOT NULL DEFAULT 0")
        c2.execute(
            "INSERT INTO task_plans (plan_id, task_id, version, status, plan_data, is_active, created_at, updated_at) "
            "VALUES ('p1', 't_dup', 1, 'VALIDATED', '{}', 1, 1.0, 1.0), "
            "('p2', 't_dup', 2, 'VALIDATED', '{}', 1, 2.0, 2.0)"
        )
        c2.commit()

        with pytest.raises(SchemaMigrationError):
            ensure_task_approval_schema(c2)

        # Verify atomic rollback: task_modification_requests did not remain half-created and historical rows intact
        tbl = c2.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_modification_requests'").fetchone()
        assert tbl is None
        rows = c2.execute("SELECT plan_id FROM task_plans WHERE task_id='t_dup' ORDER BY version").fetchall()
        assert [r[0] for r in rows] == ["p1", "p2"]
    finally:
        c2.close()


# ---------------------------------------------------------------------------
# WP7 — Runtime Restart Isolation, Bounded Model Runner & HTTP Session Ownership
# ---------------------------------------------------------------------------


def test_wp7_isolated_runtime_shutdown_preserves_peer_http_sessions_and_bounded_runner(tmp_path):
    rt1 = _setup_rt(tmp_path, "wp7_rt1", _FakeReadTool("bus.search"))
    rt2 = _setup_rt(tmp_path, "wp7_rt2", _FakeReadTool("bus.search"))
    try:
        assert rt1.runtime_generation < rt2.runtime_generation
        assert has_active_runtimes(excluding=rt1) is True

        ollama = get_provider("ollama")
        assert ollama._session is not None

        # Shut down rt1 cleanly -> rt2 stays active and HTTP sessions stay open
        shutdown(rt1)
        assert rt1.is_shutdown is True
        assert rt2.is_shutdown is False
        assert has_active_runtimes() is True

        # BoundedAgentCallRunner capacity saturation raises explicit AgentCapacityExceededError
        runner = BoundedAgentCallRunner(max_workers=2, max_in_flight=2)
        gate = threading.Event()
        entered = threading.Event()
        count_lock = threading.Lock()
        started = 0

        def _hold():
            nonlocal started
            with count_lock:
                started += 1
                if started >= 2:
                    entered.set()
            gate.wait(timeout=4.0)
            return "ok"

        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                f1 = pool.submit(runner.run_sync, _hold, timeout_s=4.0)
                f2 = pool.submit(runner.run_sync, _hold, timeout_s=4.0)
                assert entered.wait(timeout=3.0)
                with pytest.raises(AgentCapacityExceededError):
                    runner.run_sync(lambda: "overflow", timeout_s=0.1)
                gate.set()
                assert f1.result(timeout=3.0) == "ok"
                assert f2.result(timeout=3.0) == "ok"
        finally:
            gate.set()
            runner.shutdown(wait=True)
    finally:
        shutdown(rt2)
        close_provider_sessions()


# ---------------------------------------------------------------------------
# WP1 / WP2 / WP3 / WP4 / WP5 / WP10 — Additional Phase 9F Closure Tests
# ---------------------------------------------------------------------------


def test_wp1_invocation_wins_barrier_enters_settlement_without_duplicate_execution(tmp_path):
    tool = _FakeReadTool("bus.search")
    tool.release = threading.Event()
    rt = _setup_rt(tmp_path, "wp1_inv_wins", tool)
    try:
        steps = [
            {"step_id": "s1", "goal": "Search buses", "tool_name": "bus.search", "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"}},
        ]
        _seed_parent_and_plan(rt, "t_inv_wins", goal="Search buses from Bengaluru to Hyderabad", status="RUNNING", steps=steps)
        graph = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_inv_wins"),
            rt.task_store.get_active_task_plan("t_inv_wins"),
            [],
        )

        adapter_entered = threading.Event()
        mod_result: Dict[str, Any] = {}

        def _barrier(stage: str, payload: Dict[str, Any]):
            if stage == "adapter_enter":
                adapter_entered.set()

        rt.scheduler.tool_calling_layer.set_test_barrier_hook(_barrier)
        try:
            rt.orchestrator._schedule_parent(
                OrchestrationRequest(task_id="t_inv_wins", goal="Search buses", session_id="sess_9f"),
                graph,
                wait_for_completion=False,
            )
            assert adapter_entered.wait(timeout=4.0)

            # Invocation won -> modification enters WAITING_FOR_SETTLEMENT safely with zero duplicate invocation
            def _do_mod():
                mod_result["res"] = rt.orchestrator.modify_task_detailed(
                    TaskModificationRequest(
                        parent_task_id="t_inv_wins",
                        session_id="sess_9f",
                        updated_goal="Search buses from Bengaluru to Mysuru",
                        updated_parameters={"destination": "Mysuru"},
                        wait_for_settlement=True,
                    )
                )

            mod_thread = threading.Thread(target=_do_mod, daemon=True)
            mod_thread.start()
            deadline = time.time() + 2.0
            while time.time() < deadline:
                cur = rt.task_store.get_canonical_task("t_inv_wins")
                if cur and cur.modification_pending:
                    break
                time.sleep(0.01)
            tool.release.set()
            mod_thread.join(timeout=5.0)
        finally:
            tool.release.set()
            rt.scheduler.tool_calling_layer.set_test_barrier_hook(None)

        res = mod_result["res"]
        assert res.accepted is True
        assert res.status in (ModificationStatus.REPLACEMENT_ACTIVATED, ModificationStatus.ACCEPTED)
        assert len(tool.calls) == 1  # Original v1 call ran once; zero duplicate v1 calls
    finally:
        shutdown(rt)


def test_wp2_irreversible_whatsapp_message_preserved_never_auto_resent(tmp_path):
    wa_tool = _FakeSensitiveTool("whatsapp.send_message")
    search_tool = _FakeReadTool("browser.search")
    rt = _setup_rt(tmp_path, "wp2_wa_irrev", wa_tool, search_tool)
    try:
        steps = [
            {
                "step_id": "s1",
                "goal": "Send confirmation message to Alice",
                "tool_name": "whatsapp.send_message",
                "tool_arguments": {"contact": "Alice", "message": "On the way"},
            },
            {
                "step_id": "s2",
                "goal": "Search weather in Hyderabad",
                "tool_name": "browser.search",
                "tool_arguments": {"query": "Hyderabad weather"},
            },
        ]
        plan_id = _seed_parent_and_plan(rt, "t_wa_irrev", goal="Send message to Alice and search weather", status="RUNNING", steps=steps)
        s1_child = "t_wa_irrev:v1:s1"
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(
                task_id=s1_child,
                goal="Send confirmation message to Alice",
                session_id="sess_9f",
                conversation_id="conv_9f",
                parent_task_id="t_wa_irrev",
                status="COMPLETED",
                active_plan_id=plan_id,
                active_plan_version=1,
            )
        )
        rt.task_store.create_execution_attempt(
            attempt_id="att_wa_1",
            task_id=s1_child,
            tool_name="whatsapp.send_message",
            operation="send_message",
            canonical_resource_id="Alice",
            canonical_arg_digest="wa_1",
            status="SUCCEEDED",
        )
        rt.task_store.persist_lifecycle_event(
            "t_wa_irrev",
            "EXECUTION_REPORT",
            {
                "step_id": "s1",
                "child_task_id": s1_child,
                "plan_id": plan_id,
                "plan_version": 1,
                "attempt_id": "att_wa_1",
                "tool_name": "whatsapp.send_message",
                "status": "SUCCEEDED",
            },
        )
        rt.task_store.persist_lifecycle_event(
            "t_wa_irrev",
            "VERIFICATION_REPORT",
            {
                "step_id": "s1",
                "child_task_id": s1_child,
                "plan_id": plan_id,
                "plan_version": 1,
                "report": {"verified": True, "outcome": "VERIFIED", "postconditions_satisfied": True},
            },
        )

        # User modifies the follow-up search city; already-sent irreversible WhatsApp step must stay PRESERVE
        res = rt.orchestrator.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_wa_irrev",
                session_id="sess_9f",
                updated_goal="Send message to Alice saying 'On the way' and search weather in Chennai",
                updated_parameters={"contact": "Alice", "message": "On the way", "destination": "Chennai", "query": "Chennai weather"},
            )
        )
        assert res.accepted is True
        by_sid = {r.step_id: r for r in res.reconciled_steps}
        assert by_sid["s1"].disposition == StepDisposition.PRESERVE
        v2 = rt.task_store.get_active_task_plan("t_wa_irrev")
        assert len(wa_tool.calls) == 0  # Preserved historical fact was NEVER re-executed / auto-resent
        s1_v2 = [t for t in v2["plan_data"]["tasks"] if t["step_id"] == "s1"][0]
        assert s1_v2["status"] == "COMPLETED"
    finally:
        shutdown(rt)


def test_wp5_ambiguous_clarification_across_two_waiting_tasks(tmp_path):
    rt = _setup_rt(tmp_path, "wp5_ambig", _FakeReadTool("browser.search_buses"))
    try:
        for tid in ("t_amb_1", "t_amb_2"):
            _seed_parent_and_plan(
                rt,
                tid,
                goal=f"Search buses ({tid})",
                status="PAUSED",
                steps=[{"step_id": "s1", "goal": f"Search {tid}", "tool_name": "browser.search_buses", "tool_arguments": {"destination": "Hyderabad"}}],
                session_id="sess_amb",
            )
            ok, reason, _ = rt.task_store.transition_canonical_task(
                tid,
                "WAITING_FOR_USER",
                updates={
                    "pending_modification_id": f"mod_{tid}",
                    "pending_question": "Which destination?",
                    "waiting_reason": "Modification requires clarification",
                    "resumable": True,
                },
            )
            assert ok, reason

        pipe = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=rt.main_agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )
        req_id = pipe.submit("TEXT", "Chennai.", metadata={"session_id": "sess_amb"})
        assert isinstance(req_id, str) and req_id.startswith("req_")
        last_decision = pipe.get_last_routing_decision(session_id="sess_amb")
        assert last_decision is not None
        assert last_decision.classification == "CLARIFICATION_REQUIRED"
        # Neither ambiguous task may be mutated without disambiguation
        assert rt.task_store.get_canonical_task("t_amb_1").active_plan_version == 1
        assert rt.task_store.get_canonical_task("t_amb_2").active_plan_version == 1
    finally:
        shutdown(rt)


def test_wp3_concurrent_retirement_sweep_and_worker_completion_race(tmp_path):
    tool = _FakeReadTool("bus.search")
    rt = _setup_rt(tmp_path, "wp3_race", tool)
    sched = rt.scheduler
    sched._max_retained_terminal_graphs = 3
    try:
        errors: List[Exception] = []
        stop_sweep = threading.Event()

        def _sweeper():
            try:
                while not stop_sweep.is_set():
                    sched.sweep_retired_graphs(keep_recent=2)
                    time.sleep(0.005)
            except Exception as e:
                errors.append(e)

        sweeper_t = threading.Thread(target=_sweeper, daemon=True)
        sweeper_t.start()
        try:
            for idx in range(15):
                tid = f"t_race_{idx}"
                _seed_parent_and_plan(
                    rt,
                    tid,
                    goal=f"Race {idx}",
                    status="RUNNING",
                    steps=[{"step_id": "s1", "goal": f"Race {idx}", "tool_name": "bus.search", "tool_arguments": {"idx": idx}}],
                    session_id="s_race",
                )
                g = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
                    rt.task_store.get_canonical_task(tid),
                    rt.task_store.get_active_task_plan(tid),
                    [],
                )
                res = sched.execute_graph(g, timeout=4.0)
                assert res.status == "COMPLETED"
        finally:
            stop_sweep.set()
            sweeper_t.join(timeout=2.0)

        assert not errors
        stats = sched.get_retention_stats()
        assert stats["graphs"] <= 3
        assert stats["tasks"] <= 3
        assert stats["retired_graph_ids"] >= 12
    finally:
        shutdown(rt)


def test_wp4_crash_restart_during_settlement_preserves_durable_recovery(tmp_path):
    db_file = str(tmp_path / "wp4_crash_rec.db")
    tool = _FakeReadTool("bus.search")
    tool.entered = threading.Event()
    tool.release = threading.Event()
    rt1 = build_runtime(isolated=True, db_path=db_file)
    rt1.scheduler.tool_calling_layer.registry.register(tool, overwrite=True)
    rt1.scheduler.verifier_agent.registry.register_verifier(tool.name, _AlwaysPassVerifier())
    try:
        steps = [{"step_id": "s1", "goal": "Slow step", "tool_name": "bus.search", "tool_arguments": {"origin": "A", "destination": "B"}}]
        p1 = _seed_parent_and_plan(rt1, "t_crash_set", goal="Slow step", status="RUNNING", steps=steps)
        g1 = rt1.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt1.task_store.get_canonical_task("t_crash_set"),
            rt1.task_store.get_active_task_plan("t_crash_set"),
            [],
        )
        rt1.orchestrator._schedule_parent(OrchestrationRequest(task_id="t_crash_set", goal="Slow step", session_id="sess_9f"), g1, wait_for_completion=False)
        assert tool.entered.wait(timeout=3.0)
        res = rt1.orchestrator.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_crash_set",
                session_id="sess_9f",
                updated_goal="Updated during crash",
                wait_for_settlement=False,
            )
        )
        assert res.status == ModificationStatus.WAITING_FOR_SETTLEMENT
        # Simulated clean/crash shutdown mid-settlement
        shutdown(rt1)
        tool.release.set()

        # Restart fresh isolated runtime pointing at same durable SQLite DB
        rt2 = build_runtime(isolated=True, db_path=db_file)
        try:
            recovered = rt2.task_store.get_canonical_task("t_crash_set")
            assert recovered is not None
            assert recovered.active_plan_id == p1
            assert recovered.active_plan_version == 1
            rt2.orchestrator.recover_durable_queue()
            after_rec = rt2.task_store.get_canonical_task("t_crash_set")
            assert after_rec is not None
            assert after_rec.active_plan_version == 1
        finally:
            shutdown(rt2)
    finally:
        tool.release.set()
        shutdown(rt1)


def test_wp9_concurrent_conversation_during_background_dag_execution(tmp_path):
    tool = _FakeReadTool("bus.search")
    tool.entered = threading.Event()
    tool.release = threading.Event()
    rt = _setup_rt(tmp_path, "wp9_conc_chat", tool)
    try:
        steps = [{"step_id": "s1", "goal": "Background step", "tool_name": "bus.search", "tool_arguments": {"origin": "X", "destination": "Y"}}]
        _seed_parent_and_plan(rt, "t_bg_dag", goal="Background step", status="RUNNING", steps=steps, session_id="sess_bg")
        g = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_bg_dag"),
            rt.task_store.get_active_task_plan("t_bg_dag"),
            [],
        )
        rt.orchestrator._schedule_parent(OrchestrationRequest(task_id="t_bg_dag", goal="Background step", session_id="sess_bg"), g, wait_for_completion=False)
        assert tool.entered.wait(timeout=3.0)

        pipe = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=rt.main_agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )
        t0 = time.monotonic()
        chat_req_id = pipe.submit("TEXT", "Hello Sam", metadata={"session_id": "sess_bg"})
        chat_elapsed = time.monotonic() - t0
        assert chat_elapsed < 5.0
        assert isinstance(chat_req_id, str) and chat_req_id.startswith("req_")

        tool.release.set()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            cur = rt.task_store.get_canonical_task("t_bg_dag")
            if cur and cur.status == "COMPLETED":
                break
            time.sleep(0.02)
        assert rt.task_store.get_canonical_task("t_bg_dag").status == "COMPLETED"
    finally:
        tool.release.set()
        shutdown(rt)


def test_wp10_source_mode_tauri_dev_config_and_readiness_contract():
    import json

    repo_root = Path(__file__).resolve().parents[2]
    prod_conf = json.loads((repo_root / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    dev_conf = json.loads((repo_root / "src-tauri" / "tauri.dev.conf.json").read_text(encoding="utf-8"))
    pkg = json.loads((repo_root / "frontend" / "package.json").read_text(encoding="utf-8"))
    backend_rs = (repo_root / "src-tauri" / "src" / "backend.rs").read_text(encoding="utf-8")
    dialog_rs = (repo_root / "src-tauri" / "src" / "commands" / "dialog.rs").read_text(encoding="utf-8")

    # Production config MUST continue to declare sidecar binary resources (never weakened)
    assert "binaries/sam-backend" in prod_conf["bundle"]["resources"]
    # Dev overlay strips bundled sidecar resources cleanly so source-mode `tauri:dev` launches
    assert dev_conf["bundle"]["resources"] is None
    assert "tauri.dev.conf.json" in pkg["scripts"]["tauri:dev"]
    # Rust dev launcher & health readiness wiring
    assert "resolve_dev_python" in backend_rs
    assert "SAM_DISABLE_INTERNAL_BACKEND" in backend_rs
    assert "is_ready" in backend_rs and "GET /health" in backend_rs
    assert "backend.is_ready()" in dialog_rs


# ---------------------------------------------------------------------------
# Phase 9G — Lifecycle, Tombstone Eviction, Capacity & Runtime Generation Closure
# ---------------------------------------------------------------------------


def test_9g_retired_tombstone_eviction_blocked_by_durable_inactive_plan(tmp_path):
    tool = _FakeReadTool("bus.search")
    rt = _setup_rt(tmp_path, "9g_tombstone", tool)
    try:
        rt.scheduler._max_retired_graph_ids = 2
        # Parent 0 executes v1 while v1 is SUPERSEDED by v2 on an active RUNNING parent
        tid0 = "t_evict_0"
        pid0 = _seed_parent_and_plan(
            rt,
            tid0,
            goal="Search 0",
            status="RUNNING",
            steps=[{"step_id": "s1", "goal": "Search 0", "tool_name": "bus.search", "tool_arguments": {"origin": "A", "destination": "B"}}],
        )
        rt.task_store.save_task_plan(
            "plan_t_evict_0_v2",
            tid0,
            2,
            {"graph_id": "plan_t_evict_0_v2", "goal": "Search 0 v2", "tasks": []},
            status="ACTIVE",
        )
        rt.task_store.update_task_plan_status(pid0, "SUPERSEDED")
        rt.scheduler._retired_graph_ids[pid0] = time.time()

        # Execute & sweep 2 terminal graphs so pid0 is evicted from bounded _retired_graph_ids (max=2)
        for idx in (1, 2):
            tid = f"t_evict_{idx}"
            pid = _seed_parent_and_plan(
                rt,
                tid,
                goal=f"Search {idx}",
                status="RUNNING",
                steps=[{"step_id": "s1", "goal": f"Search {idx}", "tool_name": "bus.search", "tool_arguments": {"origin": "A", "destination": "B"}}],
            )
            rt.task_store.update_task_plan_status(pid, "ACTIVE")
            graph = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
                rt.task_store.get_canonical_task(tid),
                rt.task_store.get_active_task_plan(tid),
                [],
            )
            rt.orchestrator._schedule_parent(
                OrchestrationRequest(task_id=tid, goal=f"Search {idx}", session_id="sess_9f"),
                graph,
                wait_for_completion=True,
                timeout=5.0,
            )

        rt.scheduler.sweep_retired_graphs(keep_recent=0)
        assert pid0 not in rt.scheduler._retired_graph_ids
        assert len(rt.scheduler._retired_graph_ids) <= 2

        # Resubmitting stale graph ID pid0 without step input_context hits durable get_task_plan_by_id check
        stale_graph = TaskGraph(graph_id=pid0)
        stale_graph.add_task(Task(task_id=f"{tid0}:v1:s1", parent_task_id=tid0, goal="Stale v1", tool_name="bus.search"))
        stale_adm = rt.scheduler.submit_graph(stale_graph)
        assert stale_adm.accepted is False
        assert "superseded" in (stale_adm.error or "") or "retired" in (stale_adm.error or "")
    finally:
        shutdown(rt)


def test_9g_pre_admission_settlement_capacity_preserves_active_running_v1(tmp_path):
    tool = _FakeReadTool("bus.search")
    tool.entered = threading.Event()
    tool.release = threading.Event()
    rt = _setup_rt(tmp_path, "9g_precap", tool)
    try:
        steps = [{"step_id": "s1", "goal": "Run v1", "tool_name": "bus.search", "tool_arguments": {"origin": "X", "destination": "Y"}}]
        plan_id = _seed_parent_and_plan(rt, "t_pre_cap", goal="Run v1", status="RUNNING", steps=steps)
        graph = rt.orchestrator._modification_coordinator._reconstruct_active_graph(
            rt.task_store.get_canonical_task("t_pre_cap"),
            rt.task_store.get_active_task_plan("t_pre_cap"),
            [],
        )
        rt.orchestrator._schedule_parent(
            OrchestrationRequest(task_id="t_pre_cap", goal="Run v1", session_id="sess_9f"),
            graph,
            wait_for_completion=False,
        )
        assert tool.entered.wait(timeout=3.0)

        coord = rt.orchestrator._modification_coordinator
        held = 0
        while coord._settlement_slots.acquire(blocking=False):
            held += 1
        try:
            cap_res = coord.modify_task_detailed(
                TaskModificationRequest(
                    parent_task_id="t_pre_cap",
                    session_id="sess_9f",
                    updated_goal="Update while saturated",
                    wait_for_settlement=False,
                )
            )
            assert cap_res.accepted is False
            assert cap_res.error_code == "SETTLEMENT_CAPACITY_EXCEEDED"
            # Running v1 MUST NOT be stranded or fenced!
            t_cur = rt.task_store.get_canonical_task("t_pre_cap")
            assert t_cur is not None and t_cur.status == "RUNNING"
            assert t_cur.active_plan_id == plan_id
            assert t_cur.active_plan_version == 1
            assert "t_pre_cap" not in rt.scheduler._fenced_parents
        finally:
            for _ in range(held):
                coord._settlement_slots.release()

        tool.release.set()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            cur = rt.task_store.get_canonical_task("t_pre_cap")
            if cur and cur.status == "COMPLETED":
                break
            time.sleep(0.02)
        assert rt.task_store.get_canonical_task("t_pre_cap").status == "COMPLETED"
    finally:
        tool.release.set()
        shutdown(rt)


def test_9g_paused_modification_and_error_exit_clear_scheduler_parent_fence_and_waiters(tmp_path):
    tool = _FakeReadTool("bus.search")
    rt = _setup_rt(tmp_path, "9g_fence_clr", tool)
    try:
        # 1. PAUSED modification activates v2 and clears scheduler parent fence
        _seed_parent_and_plan(
            rt,
            "t_paused_mod",
            goal="Search buses from Bengaluru to Hyderabad",
            status="PAUSED",
            steps=[{"step_id": "s1", "goal": "Search", "tool_name": "bus.search", "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"}}],
        )
        res = rt.orchestrator.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_paused_mod",
                session_id="sess_9f",
                updated_goal="Search buses from Bengaluru to Chennai",
                wait_for_settlement=True,
            )
        )
        assert res.status == ModificationStatus.REPLACEMENT_ACTIVATED
        assert "t_paused_mod" not in rt.scheduler._fenced_parents
        assert not rt.scheduler._settlement_waiters.get("t_paused_mod")

        # 2. Failed replacement planning clears scheduler parent fence cleanly
        _seed_parent_and_plan(
            rt,
            "t_plan_fail",
            goal="Search buses",
            status="RUNNING",
            steps=[{"step_id": "s1", "goal": "Search", "tool_name": "bus.search", "tool_arguments": {"origin": "A", "destination": "B"}}],
        )
        coord = rt.orchestrator._modification_coordinator
        coord._resolve_planner = lambda: (_ for _ in ()).throw(RuntimeError("Planner failure test"))
        fail_res = coord.modify_task_detailed(
            TaskModificationRequest(
                parent_task_id="t_plan_fail",
                session_id="sess_9f",
                updated_goal="Change to Pune",
                wait_for_settlement=True,
            )
        )
        assert fail_res.status == ModificationStatus.REPLACEMENT_PLANNING_FAILED
        assert "t_plan_fail" not in rt.scheduler._fenced_parents
        assert not rt.scheduler._settlement_waiters.get("t_plan_fail")
        assert coord._settlement_slots.acquire(blocking=False)
        coord._settlement_slots.release()
    finally:
        shutdown(rt)


def test_9g_runtime_generation_staleness_prevents_old_orchestrator_mutation(tmp_path):
    from bootstrap.composition import reset_runtime

    db_file = str(tmp_path / "9g_gen.db")
    rt1 = build_runtime(isolated=False, db_path=db_file)
    try:
        gen1 = rt1.runtime_generation
        assert rt1.orchestrator.runtime_generation == gen1
        assert rt1.orchestrator.is_runtime_stale() is False

        _seed_parent_and_plan(
            rt1,
            "t_gen_stale",
            goal="Search buses",
            status="RUNNING",
            steps=[{"step_id": "s1", "goal": "Search", "tool_name": "bus.search", "tool_arguments": {"origin": "A", "destination": "B"}}],
        )
        shutdown(rt1)
        reset_runtime()

        rt2 = build_runtime(isolated=False, db_path=db_file)
        try:
            assert rt2.runtime_generation > gen1
            assert rt1.orchestrator.is_runtime_stale() is True
            assert rt2.orchestrator.is_runtime_stale() is False

            mod_stale = rt1.orchestrator.modify_task_detailed(
                TaskModificationRequest(
                    parent_task_id="t_gen_stale",
                    session_id="sess_9f",
                    updated_goal="Should reject on stale gen",
                )
            )
            assert mod_stale.accepted is False
            assert mod_stale.error_code == "RUNTIME_SHUTDOWN"

            sched_stale = rt1.orchestrator._schedule_parent(
                OrchestrationRequest(task_id="t_gen_stale", goal="Search buses", session_id="sess_9f"),
                TaskGraph(graph_id="g_stale"),
            )
            assert getattr(sched_stale, "accepted", True) is False
        finally:
            shutdown(rt2)
            reset_runtime()
    finally:
        if not rt1.is_shutdown:
            shutdown(rt1)
        reset_runtime()
