"""
Phase 9R-C4 Wave 4.3 & 4.4 Verification:
- Canonical planning consolidation (orchestration.planning.graph_builder, Planner, PlanValidator)
- Decomposed Orchestrator & subordinate lifecycle/recovery coordinators
- Live scheduler worker projection in get_agents_panel_state()
- Durable recovery OUTCOME_UNKNOWN preservation & live modification safety guards
"""

from __future__ import annotations

import os
import pytest


def test_orchestrator_shim_preserves_identity_and_subordinate_coordinators():
    import orchestration.orchestrator as core_orch
    import orchestration.orchestrator as canon_orch
    from orchestration.lifecycle import (
        ApprovalResumptionCoordinator,
        OutcomeEvaluationService,
        TaskCancellationCoordinator,
        TaskContextController,
    )
    from orchestration.recovery import DurableQueueRecoveryService

    assert core_orch.Orchestrator is canon_orch.Orchestrator
    assert core_orch.get_orchestrator is canon_orch.get_orchestrator

    orch = canon_orch.Orchestrator()
    assert isinstance(orch._outcome_evaluator, OutcomeEvaluationService)
    assert isinstance(orch._approval_resumption, ApprovalResumptionCoordinator)
    assert isinstance(orch._cancellation_coordinator, TaskCancellationCoordinator)
    assert isinstance(orch._context_controller, TaskContextController)
    assert isinstance(orch._recovery_service, DurableQueueRecoveryService)


def test_planning_graph_builder_and_identity_binding():
    from contracts.planner import PlannedTask, PlannerOutput
    from orchestration.planning.graph_builder import (
        DeterministicTaskGraphBuilder,
        bind_graph_step_identities,
        contract_to_task_graph,
    )

    output = PlannerOutput(
        goal="Search and play track",
        tasks=[
            PlannedTask(
                task_id="step_1",
                goal="Search Spotify",
                tool_name="spotify.search",
                tool_args={"query": "relaxing piano"},
                resources=["spotify"],
            ),
            PlannedTask(
                task_id="step_2",
                goal="Play track",
                tool_name="spotify.play",
                tool_args={"query": "relaxing piano"},
                dependencies=["step_1"],
                resources=["spotify"],
            ),
        ],
    )
    graph = contract_to_task_graph(output)
    graph.validate()
    assert len(graph.get_all_tasks()) == 2

    bound = bind_graph_step_identities(
        graph,
        parent_task_id="parent_1",
        plan_id="plan_parent_1_v1",
        plan_version=1,
        session_id="sess_a",
        correlation_id="corr_1",
        conversation_id="conv_1",
    )
    bound.validate()
    tasks_by_id = {t.task_id: t for t in bound.get_all_tasks()}
    assert "parent_1:v1:step_1" in tasks_by_id
    assert "parent_1:v1:step_2" in tasks_by_id
    assert tasks_by_id["parent_1:v1:step_2"].dependencies == ["parent_1:v1:step_1"]
    assert tasks_by_id["parent_1:v1:step_1"].input_context["plan_id"] == "plan_parent_1_v1"

    builder = DeterministicTaskGraphBuilder()
    assert callable(getattr(builder, "create_plan", None))
    assert callable(getattr(builder, "plan", None))


def test_agents_panel_state_projects_scheduler_workers(tmp_path):
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "panel_test.db"))
    try:
        panel = rt.orchestrator.get_agents_panel_state()
        assert "system_roles" in panel
        assert "actual_agent_pool" in panel
        assert "scheduler_workers" in panel
        assert isinstance(panel["scheduler_workers"], list)
        assert len(panel["scheduler_workers"]) == rt.scheduler.max_workers
        assert all("worker_id" in w and "is_busy" in w for w in panel["scheduler_workers"])
    finally:
        shutdown(rt)


def test_recovery_preserves_outcome_unknown_and_invalid_running_parent(tmp_path):
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown
    from contracts.task_state import CanonicalTaskState

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "rec_test.db"))
    try:
        store = rt.task_store
        # 1. OUTCOME_UNKNOWN task must remain untouched by recovery
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="parent_unk",
                goal="Sensitive transfer",
                session_id="sess_1",
                status="OUTCOME_UNKNOWN",
            )
        )
        # 2. COMPLETED task must not replay
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="parent_done",
                goal="Completed task",
                session_id="sess_1",
                status="COMPLETED",
            )
        )
        # 3. RUNNING task without valid REQUEST_ACCEPTED must fail closed to OUTCOME_UNKNOWN
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="parent_orphan_run",
                goal="Orphan running task",
                session_id="sess_1",
                status="RUNNING",
            )
        )

        summary = rt.orchestrator.recover_durable_queue()
        assert summary["recovered_count"] == 1
        assert summary["tasks"] == [{"task_id": "parent_orphan_run", "action": "REVIEW_REQUIRED"}]
        assert store.get_canonical_task("parent_unk").status == "OUTCOME_UNKNOWN"
        assert store.get_canonical_task("parent_done").status == "COMPLETED"
        orphan = store.get_canonical_task("parent_orphan_run")
        assert orphan.status == "OUTCOME_UNKNOWN"
        assert orphan.resumable is False
    finally:
        shutdown(rt)


def test_cancellation_and_modification_safety_guards(tmp_path):
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown
    from contracts.task_state import CanonicalTaskState

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "cancel_test.db"))
    try:
        store = rt.task_store
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="task_unk",
                goal="Uncertain external call",
                session_id="sess_owner",
                status="OUTCOME_UNKNOWN",
            )
        )
        # Live/uncertain modification must be rejected
        assert rt.orchestrator.modify_task("task_unk", {"target": "other"}) is False

        # Cross-session cancellation must be rejected
        wrong_sess = rt.orchestrator.cancel_task_detailed("task_unk", session_id="sess_other")
        assert wrong_sess["success"] is False
        assert wrong_sess["cancellation_state"] == "REJECTED_SESSION_MISMATCH"

        # Same-session cancellation on OUTCOME_UNKNOWN preserves safety state
        same_sess = rt.orchestrator.cancel_task_detailed("task_unk", session_id="sess_owner")
        assert isinstance(same_sess, dict)
        assert store.get_canonical_task("task_unk").status in ("OUTCOME_UNKNOWN", "CANCELLED")
    finally:
        shutdown(rt)
