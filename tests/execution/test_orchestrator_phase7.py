"""
Comprehensive Integration Test Suite for SAM Orchestration Hardening Phase 7.
tests/execution/test_orchestrator_phase7.py

Verifies:
- Group A: Single Authority (TaskStateStore sole authority, agent boundary enforcement, claim fencing).
- Group B: Durable Queue & Restart Reconstruction (crash consistency, pre vs post invocation recovery).
- Group C: Agent Communication (versioned typed contracts, attempt binding, anti-spoofing).
- Group D: Scheduling and Concurrency (dependency ordering, exclusive resource locks, deadlock prevention).
- Group E: Retry and Replanning Policies (transient retries, replan versioning, no blind retry of OUTCOME_UNKNOWN).
- Group F: Approval Coordination (ApprovalManager sole authority, boundary validation, replay prevention).
- Group G: Cancellation and Modification (safe cancellation, token propagation, parameter updates).
- Group H: End-to-End Scenarios (Scenarios 1 through 6).
"""

import gc
import os
import time
import uuid
import pytest
from unittest.mock import MagicMock, patch

from persistence.task_state_store import TaskStateStore, get_task_state_store
from orchestration.orchestrator import Orchestrator, get_orchestrator, _contract_to_task_graph
from orchestration.scheduling.scheduler import DeterministicScheduler
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from orchestration.task_graph.states import TaskStatus
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    TERMINAL_TASK_STATES,
)
from contracts.agents.orchestration import (
    OrchestrationRequest,
    OrchestrationResponse,
    FinalTaskResult,
    FinalTaskOutcome,
)
from contracts.agents.execution import (
    StepExecutionRequest,
    StepExecutionReport,
    ExecutionOutcome,
)
from contracts.agents.verification import (
    VerificationRequest,
    VerificationReport,
    VerificationOutcome,
)
from contracts.action_result import ActionResult
from core.system_events.event_types import SystemEventType
from execution.resources.resource_manager import ResourceManager
from core.cancellation.token import CancellationToken, CancellationTokenSource


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Provides an isolated SQLite database and DeterministicScheduler for each test."""
    orig_instance = TaskStateStore._instance
    db_path = str(tmp_path / "test_orchestrator.db")
    monkeypatch.setenv("SAM_DATABASE_PATH", db_path)

    # Force re-instantiation of TaskStateStore with isolated DB
    store = TaskStateStore(db_path=db_path)
    TaskStateStore.set_instance(store)

    scheduler = DeterministicScheduler(max_workers=2)
    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)

    def _seed_durable_parent(task_id: str, goal: str, status: str, *, with_plan: bool = False, tool_name: str = "safe.op"):
        req = OrchestrationRequest(task_id=task_id, goal=goal, session_id="default_session")
        store.save_canonical_task(CanonicalTaskState(task_id=task_id, goal=goal, session_id="default_session", status=status))
        store.persist_lifecycle_event(task_id, "REQUEST_ACCEPTED", req.model_dump(mode="json"))
        if with_plan:
            plan_id = f"plan_{task_id}_v1"
            step_tid = f"{task_id}:v1:step_1"
            store.save_task_plan(
                plan_id=plan_id,
                task_id=task_id,
                version=1,
                plan_data={
                    "tasks": [
                        {
                            "task_id": step_tid,
                            "parent_task_id": task_id,
                            "step_id": "step_1",
                            "goal": goal,
                            "tool_name": tool_name,
                            "tool_arguments": {},
                            "input_context": {
                                "parent_task_id": task_id,
                                "plan_id": plan_id,
                                "plan_version": "1",
                                "step_id": "step_1",
                            },
                            "required_resources": [],
                            "timeout": 10.0,
                            "dependencies": [],
                        }
                    ]
                },
                status="VALIDATED",
            )
            return step_tid
        return task_id

    def _bind_graph_identity(graph: TaskGraph, parent_id: str) -> None:
        plan_id = f"plan_{graph.graph_id}"
        store.create_canonical_task_once(
            CanonicalTaskState(task_id=parent_id, goal="Test parent", session_id="default_session", status=TaskStateEnum.RUNNING.value)
        )
        store.save_task_plan(plan_id, parent_id, 1, {"graph_id": graph.graph_id, "tasks": []})
        for idx, t in enumerate(graph.get_all_tasks(), 1):
            t.parent_task_id = parent_id
            t.step_id = t.step_id or f"step_{idx}_{t.task_id}"
            t.input_context = {
                **(t.input_context or {}),
                "parent_task_id": parent_id,
                "plan_id": plan_id,
                "plan_version": "1",
                "step_id": t.step_id,
            }

    yield {
        "store": store,
        "scheduler": scheduler,
        "orchestrator": orchestrator,
        "db_path": db_path,
        "seed_durable_parent": _seed_durable_parent,
        "bind_graph_identity": _bind_graph_identity,
    }

    try:
        scheduler.shutdown(wait=True)
    finally:
        TaskStateStore.set_instance(orig_instance)
        try:
            from persistence.database import reset_in_memory_connections
            reset_in_memory_connections()
        except Exception:
            pass
        gc.collect()


# ===========================================================================
# GROUP A: Single Authority Enforcement
# ===========================================================================

class TestSingleAuthorityEnforcement:
    """Verifies that only TaskStateStore/Orchestrator can transition canonical state."""

    def test_task_state_store_is_sole_authority(self, isolated_env):
        store = isolated_env["store"]
        task = CanonicalTaskState(
            task_id="task_auth_1",
            goal="Test sole authority",
            status=TaskStateEnum.CREATED.value,
        )
        assert store.save_canonical_task(task) is True

        # Valid canonical transition
        success, new_state, _ = store.transition_canonical_task("task_auth_1", TaskStateEnum.QUEUED.value)
        assert success is True
        assert new_state == TaskStateEnum.QUEUED.value
        loaded = store.get_canonical_task("task_auth_1")
        assert loaded.status == TaskStateEnum.QUEUED.value

    def test_agents_cannot_mutate_canonical_state_directly(self, isolated_env):
        """Planner, Executor, and Verifier outputs do NOT mutate canonical DB state."""
        store = isolated_env["store"]
        task = CanonicalTaskState(
            task_id="task_auth_2",
            goal="Test agent mutation prohibition",
            status=TaskStateEnum.RUNNING.value,
        )
        store.save_canonical_task(task)

        # Verifier produces a report claiming VERIFIED
        v_report = VerificationReport(
            task_id="task_auth_2",
            step_id="step_1",
            attempt_id="exec_1",
            outcome=VerificationOutcome.VERIFIED,
            explanation="Outcome verified independently",
        )
        # Producing or inspecting a report does NOT change the DB record
        loaded = store.get_canonical_task("task_auth_2")
        assert loaded.status == TaskStateEnum.RUNNING.value

        # Executor produces an execution report claiming SUCCEEDED
        e_report = StepExecutionReport(
            task_id="task_auth_2",
            step_id="step_1",
            attempt_id="exec_1",
            tool_name="test_tool",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        loaded2 = store.get_canonical_task("task_auth_2")
        assert loaded2.status == TaskStateEnum.RUNNING.value

    def test_duplicate_scheduler_instances_cannot_claim_same_step(self, isolated_env):
        store = isolated_env["store"]
        # Worker 1 claims step
        claim1 = store.claim_dispatch(
            task_id="task_auth_3",
            step_id="step_1",
            attempt_id="att_1",
            worker_id="worker_A",
            lease_duration=10.0,
        )
        assert claim1 is not None
        assert claim1["generation"] == 1

        # Worker 2 attempts to claim the same unexpired step -> must be rejected
        claim2 = store.claim_dispatch(
            task_id="task_auth_3",
            step_id="step_1",
            attempt_id="att_2",
            worker_id="worker_B",
            lease_duration=10.0,
        )
        assert claim2 is None

    def test_expired_lease_fences_stale_worker(self, isolated_env):
        store = isolated_env["store"]
        # Worker 1 claims with very short lease (0.1s)
        claim1 = store.claim_dispatch(
            task_id="task_auth_4",
            step_id="step_1",
            attempt_id="att_1",
            worker_id="worker_A",
            lease_duration=0.1,
        )
        assert claim1 is not None
        time.sleep(0.2)  # Allow lease to expire

        # Worker 2 claims -> succeeds with incremented generation
        claim2 = store.claim_dispatch(
            task_id="task_auth_4",
            step_id="step_1",
            attempt_id="att_2",
            worker_id="worker_B",
            lease_duration=10.0,
        )
        assert claim2 is not None
        assert claim2["generation"] == 2

        # Worker 1 attempts to finalize with stale generation -> must be rejected
        finalized_stale = store.finalize_claim(
            claim1["claim_id"], status="COMPLETED", generation=claim1["generation"]
        )
        assert finalized_stale is False


# ===========================================================================
# GROUP B: Durable Queue & Restart Reconstruction
# ===========================================================================

class TestDurableQueueAndRestartReconstruction:
    """Verifies crash consistency and state reconstruction rules."""

    def test_queued_task_survives_restart_and_is_reconstructed(self, isolated_env):
        from pydantic_ai.models.test import TestModel
        from agents.planner_agent import PydanticAIPlannerAgent

        store = isolated_env["store"]
        orchestrator = isolated_env["orchestrator"]
        isolated_env["seed_durable_parent"]("task_rec_queued", "Open Calculator", TaskStateEnum.QUEUED.value)
        orchestrator._planner_agent = PydanticAIPlannerAgent(
            model=TestModel(custom_output_args={
                "plan_id": "plan_rec_queued",
                "task_id": "task_rec_queued",
                "goal": "Open Calculator",
                "steps": [{"step_id": "step_1", "goal": "Open calc", "tool_name": "desktop.open_app", "tool_args": {"app_name": "calc"}, "dependencies": [], "expected_postconditions": ["calc open"]}],
            })
        )

        # Trigger recovery
        recovery = orchestrator.recover_durable_queue()
        assert recovery["recovered_count"] >= 1
        found = next((x for x in recovery["tasks"] if x["task_id"] == "task_rec_queued"), None)
        assert found is not None
        assert found["action"] == "PLANNING_RESUMED"

    def test_interrupted_pre_invocation_attempt_resets_safely(self, isolated_env):
        store = isolated_env["store"]
        orchestrator = isolated_env["orchestrator"]

        step_tid = isolated_env["seed_durable_parent"](
            "task_rec_pre_inv", "Write File", TaskStateEnum.RUNNING.value, with_plan=True, tool_name="files.write"
        )

        # Create an attempt in PREPARING status (never reached INVOKING)
        store.create_execution_attempt(
            attempt_id="att_pre_1",
            task_id=step_tid,
            tool_name="files.write",
            operation="write",
            canonical_resource_id="file:///test.txt",
            canonical_arg_digest="digest_123",
            lease_id="lease_1",
            process_instance_id="proc_old",
        )

        recovery = orchestrator.recover_durable_queue()
        found = next((x for x in recovery["tasks"] if x["task_id"] == "task_rec_pre_inv"), None)
        assert found is not None
        assert found["action"] == "PLAN_RESUMED"

    def test_interrupted_post_invocation_attempt_strictly_preserves_outcome_unknown(self, isolated_env):
        """CRITICAL INVARIANT: Interrupted after external invocation is preserved as OUTCOME_UNKNOWN without blind retry."""
        store = isolated_env["store"]
        orchestrator = isolated_env["orchestrator"]

        step_tid = isolated_env["seed_durable_parent"](
            "task_rec_post_inv", "Send Email via External API", TaskStateEnum.RUNNING.value, with_plan=True, tool_name="email.send"
        )

        # Create an attempt in INVOKING status (post-external invocation)
        store.create_execution_attempt(
            attempt_id="att_post_1",
            task_id=step_tid,
            tool_name="email.send",
            operation="send",
            canonical_resource_id="mailto:user@example.com",
            canonical_arg_digest="digest_email",
            lease_id="lease_2",
            status="INVOKING",
            process_instance_id="proc_old",
        )

        recovery = orchestrator.recover_durable_queue()
        found = next((x for x in recovery["tasks"] if x["task_id"] == "task_rec_post_inv"), None)
        assert found is not None
        assert found["action"] == "PRESERVED_OUTCOME_UNKNOWN"

        # Verify DB state preserved OUTCOME_UNKNOWN (not blindly retried)
        loaded = store.get_canonical_task("task_rec_post_inv")
        assert loaded.status == TaskStateEnum.OUTCOME_UNKNOWN.value

    def test_recovery_is_idempotent_on_repeated_invocations(self, isolated_env):
        orchestrator = isolated_env["orchestrator"]
        rec1 = orchestrator.recover_durable_queue()
        rec2 = orchestrator.recover_durable_queue()
        assert rec1["recovered_count"] == rec2["recovered_count"]

    def test_terminal_tasks_are_never_reopened(self, isolated_env):
        store = isolated_env["store"]
        orchestrator = isolated_env["orchestrator"]

        t = CanonicalTaskState(
            task_id="task_terminal",
            goal="Completed task",
            status=TaskStateEnum.COMPLETED.value,
        )
        store.save_canonical_task(t)

        recovery = orchestrator.recover_durable_queue()
        found = next((x for x in recovery["tasks"] if x["task_id"] == "task_terminal"), None)
        assert found is None


# ===========================================================================
# GROUP C: Agent Communication & Contract Validation
# ===========================================================================

class TestAgentCommunicationAndContracts:
    """Verifies typed, versioned contracts and anti-spoofing validations."""

    def test_orchestration_request_rejects_caller_bypass_flags(self):
        with pytest.raises(ValueError, match="Security violation.*skip_verification"):
            OrchestrationRequest(
                goal="Malicious task",
                metadata={"skip_verification": True},
            )

        with pytest.raises(ValueError, match="Security violation.*confirmed"):
            OrchestrationRequest(
                goal="Malicious task",
                metadata={"confirmed": True},
            )

    def test_valid_orchestration_request_creation(self):
        req = OrchestrationRequest(
            task_id="task_valid_1",
            goal="Analyze codebase",
            parameters={"target": "src/"},
            priority="HIGH",
        )
        assert req.task_id == "task_valid_1"
        assert req.priority == "HIGH"
        assert req.is_authorization is False

    def test_final_task_result_mapping_to_canonical_state(self):
        res_completed = FinalTaskResult(
            task_id="t1",
            session_id="s1",
            goal="Test",
            outcome=FinalTaskOutcome.COMPLETED,
            summary="Success",
        )
        assert res_completed.canonical_task_state == TaskStateEnum.COMPLETED
        assert res_completed.is_terminal is True

        res_unknown = FinalTaskResult(
            task_id="t2",
            session_id="s1",
            goal="Test",
            outcome=FinalTaskOutcome.OUTCOME_UNKNOWN,
            summary="Uncertain",
        )
        assert res_unknown.canonical_task_state == TaskStateEnum.OUTCOME_UNKNOWN
        assert res_unknown.is_terminal is True

        res_waiting = FinalTaskResult(
            task_id="t3",
            session_id="s1",
            goal="Test",
            outcome=FinalTaskOutcome.WAITING_FOR_USER,
            summary="Waiting for input",
        )
        assert res_waiting.canonical_task_state == TaskStateEnum.WAITING_FOR_USER
        assert res_waiting.is_terminal is False


# ===========================================================================
# GROUP D: Scheduling and Concurrency Consolidation
# ===========================================================================

class TestSchedulingAndConcurrency:
    """Verifies DeterministicScheduler concurrency, dependency ordering, and resource arbitration."""

    def test_dependency_ordering_enforced(self, isolated_env):
        scheduler = isolated_env["scheduler"]
        graph = TaskGraph(graph_id="g_dep_order")

        execution_order = []

        def make_task(tid, tool):
            t = Task(
                task_id=tid,
                goal=f"Step {tid}",
                tool_name=tool,
            )
            return t

        t1 = make_task("t1", "step_one")
        t2 = make_task("t2", "step_two")
        graph.add_task(t1)
        graph.add_task(t2)
        graph.add_dependency(dependent_id="t2", prerequisite_id="t1")
        isolated_env["bind_graph_identity"](graph, "parent_dep_order")

        from contracts.schemas import PermissionLevel, ToolSchema
        from execution.tools.base import BaseTool
        from execution.tools.registry import ToolRegistry

        class _StepTool(BaseTool):
            def __init__(self, name: str):
                super().__init__(name=name, description=name, input_schema=ToolSchema(name=name, description=name, parameters={}), permission_level=PermissionLevel.READ_ONLY)
            def _do_execute(self, params, context=None, cancellation_token=None):
                execution_order.append(self.name)
                return ActionResult(success=True, verified=True, output=f"Executed {self.name}")

        reg = ToolRegistry()
        reg.register(_StepTool("step_one"))
        reg.register(_StepTool("step_two"))
        from execution.tools.calling_layer import ToolCallingLayer
        scheduler.tool_calling_layer = ToolCallingLayer(registry=reg)

        with patch.object(scheduler, "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", output=res.output)):
            res = scheduler.execute_graph(graph, timeout=5.0)
            assert res.is_success is True
            assert execution_order == ["step_one", "step_two"]

    def test_exclusive_resource_contention(self, isolated_env):
        scheduler = isolated_env["scheduler"]
        graph = TaskGraph(graph_id="g_res_contention")

        t1 = Task(
            task_id="t_res_1",
            goal="Exclusive Task 1",
            tool_name="desktop.click",
            required_resources=["DESKTOP_INPUT"],
        )
        t2 = Task(
            task_id="t_res_2",
            goal="Exclusive Task 2",
            tool_name="desktop.type",
            required_resources=["DESKTOP_INPUT"],
        )
        graph.add_task(t1)
        graph.add_task(t2)
        isolated_env["bind_graph_identity"](graph, "parent_res_contention")

        concurrent_count = 0
        max_concurrent = 0

        from contracts.schemas import PermissionLevel
        mock_tool = MagicMock()
        mock_tool.permission_level = PermissionLevel.READ_ONLY

        mock_tcl = MagicMock()
        def mock_execute(req, **kwargs):
            nonlocal concurrent_count, max_concurrent
            concurrent_count += 1
            if concurrent_count > max_concurrent:
                max_concurrent = concurrent_count
            time.sleep(0.05)
            concurrent_count -= 1
            return ActionResult(success=True, verified=True, output="Done")
        mock_tcl.execute_call.side_effect = mock_execute
        mock_tcl.resolve_tool_and_operation.return_value = (mock_tool, None, None, None, None)
        scheduler.tool_calling_layer = mock_tcl

        with patch.object(scheduler, "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", output=res.output)):
            res = scheduler.execute_graph(graph, timeout=5.0)
            assert res.is_success is True
            # Exclusive resource DESKTOP_INPUT means tasks cannot run concurrently
            assert max_concurrent == 1


# ===========================================================================
# GROUP E: Retry, Replanning & Failure Recovery
# ===========================================================================

class TestRetryAndReplanning:
    """Verifies deterministic retry policies and versioned replanning."""

    def test_versioned_replanning_creates_new_plan_version(self, isolated_env):
        from pydantic_ai.models.test import TestModel
        from agents.planner_agent import PydanticAIPlannerAgent

        orchestrator = isolated_env["orchestrator"]
        store = isolated_env["store"]
        orchestrator._planner_agent = PydanticAIPlannerAgent(
            model=TestModel(custom_output_args={
                "plan_id": "plan_task_replan_1_v2",
                "task_id": "task_replan_1",
                "goal": "Open Spotify and play music",
                "steps": [{"step_id": "step_1", "goal": "Open Spotify", "tool_name": "desktop.open_app", "tool_args": {"app_name": "spotify"}, "dependencies": [], "expected_postconditions": ["spotify running"]}],
            })
        )

        task = CanonicalTaskState(
            task_id="task_replan_1",
            goal="Open Spotify and play music",
            status=TaskStateEnum.RUNNING.value,
        )
        store.save_canonical_task(task)
        store.save_task_plan(
            plan_id="plan_task_replan_1_v1",
            task_id="task_replan_1",
            version=1,
            plan_data={"tasks": []},
            status="VALIDATED",
        )

        new_plan = orchestrator.replan_task(
            task_id="task_replan_1",
            reason="Dependency failed on step 2",
        )
        assert new_plan is not None
        assert new_plan["version"] == 2
        assert new_plan["plan_id"] == "plan_task_replan_1_v2"

        # Previous plan is superseded
        p1 = store.get_task_plan("task_replan_1", version=1)
        assert p1["status"] == "SUPERSEDED"

        # New plan is latest and VALIDATED
        latest = store.get_latest_task_plan("task_replan_1")
        assert latest["version"] == 2
        assert latest["status"] == "VALIDATED"


# ===========================================================================
# GROUP F: Approval Integration
# ===========================================================================

class TestApprovalIntegration:
    """Verifies ApprovalManager integration and execution gating."""

    def test_unconfirmed_sensitive_action_halts_in_waiting_for_confirmation(self, isolated_env):
        scheduler = isolated_env["scheduler"]
        graph = TaskGraph(graph_id="g_approval_gate")

        t_sens = Task(
            task_id="t_sensitive_1",
            goal="Delete production database",
            tool_name="db.delete",
            permission_level="CONFIRMATION_REQUIRED",
            confirmation_state="PENDING",
        )
        graph.add_task(t_sens)

        # Submit graph asynchronously
        scheduler.submit_graph(graph)
        time.sleep(0.1)

        # Task must transition to WAITING_FOR_CONFIRMATION, not execute
        assert t_sens.status == TaskStatus.WAITING_FOR_CONFIRMATION

    def test_confirm_task_allows_execution_to_proceed(self, isolated_env):
        scheduler = isolated_env["scheduler"]
        graph = TaskGraph(graph_id="g_approval_confirm")

        t_sens = Task(
            task_id="t_sensitive_2",
            goal="Delete temporary file",
            tool_name="file.delete",
            permission_level="CONFIRMATION_REQUIRED",
            confirmation_state="PENDING",
        )
        graph.add_task(t_sens)
        isolated_env["bind_graph_identity"](graph, "parent_approval_confirm")

        from contracts.schemas import PermissionLevel
        mock_tool = MagicMock()
        mock_tool.permission_level = PermissionLevel.READ_ONLY

        mock_tcl = MagicMock()
        mock_tcl.execute_call.side_effect = lambda req, **kwargs: ActionResult(success=True, verified=True, output="Deleted")
        mock_tcl.resolve_tool_and_operation.return_value = (mock_tool, None, None, None, None)
        scheduler.tool_calling_layer = mock_tcl

        with patch.object(scheduler, "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", output=res.output)):
            scheduler.submit_graph(graph)
            deadline = time.time() + 2.0
            while t_sens.status != TaskStatus.WAITING_FOR_CONFIRMATION and time.time() < deadline:
                time.sleep(0.02)
            assert t_sens.status == TaskStatus.WAITING_FOR_CONFIRMATION

            # User confirms
            assert scheduler.confirm_task("t_sensitive_2") is True
            deadline = time.time() + 2.0
            while t_sens.status != TaskStatus.COMPLETED and time.time() < deadline:
                time.sleep(0.02)
            assert t_sens.status == TaskStatus.COMPLETED


# ===========================================================================
# GROUP G: Cancellation & Task Modification
# ===========================================================================

class TestCancellationAndModification:
    """Verifies authoritative cancellation and modification semantics."""

    def test_cancel_task_authoritatively_updates_store_and_scheduler(self, isolated_env):
        orchestrator = isolated_env["orchestrator"]
        store = isolated_env["store"]

        t = CanonicalTaskState(
            task_id="task_cancel_test",
            goal="Long running crawl",
            status=TaskStateEnum.RUNNING.value,
        )
        store.save_canonical_task(t)

        success = orchestrator.cancel_task("task_cancel_test", reason="User aborted")
        assert success is True

        loaded = store.get_canonical_task("task_cancel_test")
        assert loaded.status == TaskStateEnum.CANCELLED.value

    def test_task_modification_updates_parameters_and_triggers_replanning(self, isolated_env):
        from pydantic_ai.models.test import TestModel
        from agents.planner_agent import PydanticAIPlannerAgent

        orchestrator = isolated_env["orchestrator"]
        store = isolated_env["store"]
        orchestrator._planner_agent = PydanticAIPlannerAgent(
            model=TestModel(custom_output_args={
                "plan_id": "plan_mod_v2",
                "task_id": "task_mod_test",
                "goal": "Send email",
                "steps": [{"step_id": "step_1", "goal": "Send email to new@example.com", "tool_name": "desktop.open_app", "tool_args": {"app_name": "mail"}, "dependencies": [], "expected_postconditions": ["sent"]}],
            })
        )

        t = CanonicalTaskState(
            task_id="task_mod_test",
            goal="Send email",
            status=TaskStateEnum.RUNNING.value,
            variables={"recipient": "old@example.com"},
        )
        store.save_canonical_task(t)
        store.save_task_plan(
            plan_id="plan_mod_v1",
            task_id="task_mod_test",
            version=1,
            plan_data={"tasks": []},
            status="VALIDATED",
        )

        assert orchestrator.modify_task(
            "task_mod_test",
            variable_updates={"recipient": "new@example.com"},
            reason="Corrected email address",
        ) is True

        loaded = store.get_canonical_task("task_mod_test")
        assert loaded.variables.get("recipient") == "new@example.com"

        # A new plan version 2 was created
        latest_plan = store.get_latest_task_plan("task_mod_test")
        assert latest_plan["version"] == 2


# ===========================================================================
# GROUP H: End-to-End Scenarios (Scenarios 1 through 6)
# ===========================================================================

class TestEndToEndScenarios:
    """Implements and verifies all 6 mandatory end-to-end scenarios from Section 16."""

    def test_scenario_1_general_conversation(self, isolated_env):
        """Scenario 1: User asks knowledge question -> CHAT selected, no task record created."""
        from agents.main_agent import get_main_agent, MainAgentContext
        from contracts.agents.intent import IntentType

        main_agent = get_main_agent()
        ctx = MainAgentContext(
            user_text="What is the speed of light?",
            session_id="sess_scen1",
            conversation_id="conv_scen1",
        )
        decision = main_agent.classify_sync(ctx)
        assert decision.intent_type == IntentType.CHAT
        assert decision.intent_type != IntentType.ACTIONABLE_TASK

        # Invariant: No canonical task record created for pure conversation
        store = isolated_env["store"]
        active = store.get_active_canonical_task_for_session("sess_scen1")
        assert active is None

    def test_scenario_2_simple_desktop_task_lifecycle(self, isolated_env):
        """Scenario 2: User requests app launch -> planned, scheduled, executed, verified, completed."""
        orchestrator = isolated_env["orchestrator"]
        store = isolated_env["store"]

        from contracts.schemas import PermissionLevel
        mock_tool = MagicMock()
        mock_tool.permission_level = PermissionLevel.READ_ONLY

        mock_tcl = MagicMock()
        mock_tcl.execute_call.side_effect = lambda req, **kwargs: ActionResult(success=True, verified=True, output="App opened")
        mock_tcl.resolve_tool_and_operation.return_value = (mock_tool, None, None, None, None)
        sched = orchestrator.get_scheduler()
        sched.tool_calling_layer = mock_tcl

        with patch.object(sched, "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", output=res.output)):
            # Submit with wait_for_completion=True
            final_result = orchestrator.submit_task(
                request="Open Spotify",
                session_id="sess_scen2",
                wait_for_completion=True,
                timeout=5.0,
            )
            assert isinstance(final_result, FinalTaskResult)
            assert final_result.outcome == FinalTaskOutcome.COMPLETED
            assert final_result.is_terminal is True

            # Canonical task state in DB is COMPLETED
            canonical = store.get_canonical_task(final_result.task_id)
            assert canonical.status == TaskStateEnum.COMPLETED.value

    def test_scenario_3_sensitive_external_action_approval_flow(self, isolated_env):
        """Scenario 3: Sensitive action blocked until valid approval, then executed."""
        scheduler = isolated_env["scheduler"]
        store = isolated_env["store"]

        t_sensitive = Task(
            task_id="task_scen3",
            goal="Send message to external recipient",
            tool_name="whatsapp.send_message",
            permission_level="CONFIRMATION_REQUIRED",
            confirmation_state="PENDING",
        )
        graph = TaskGraph(graph_id="g_scen3")
        graph.add_task(t_sensitive)
        isolated_env["bind_graph_identity"](graph, "parent_scen3")

        from contracts.schemas import PermissionLevel
        mock_tool = MagicMock()
        mock_tool.permission_level = PermissionLevel.READ_ONLY

        mock_tcl = MagicMock()
        mock_tcl.execute_call.side_effect = lambda req, **kwargs: ActionResult(success=True, verified=True, output="Message sent")
        mock_tcl.resolve_tool_and_operation.return_value = (mock_tool, None, None, None, None)
        scheduler.tool_calling_layer = mock_tcl

        with patch.object(scheduler, "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", output=res.output)):
            # Dispatch graph
            scheduler.submit_graph(graph)
            deadline = time.time() + 2.0
            while t_sensitive.status != TaskStatus.WAITING_FOR_CONFIRMATION and time.time() < deadline:
                time.sleep(0.02)

            # Execution blocked waiting for confirmation
            assert t_sensitive.status == TaskStatus.WAITING_FOR_CONFIRMATION

            # User grants confirmation
            scheduler.confirm_task("task_scen3")
            deadline = time.time() + 2.0
            while t_sensitive.status != TaskStatus.COMPLETED and time.time() < deadline:
                time.sleep(0.02)
            assert t_sensitive.status == TaskStatus.COMPLETED

    def test_scenario_4_interrupted_execution_recovery(self, isolated_env):
        """Scenario 4: Backend crashes after external dispatch -> recovered as uncertain, NO blind replay."""
        store = isolated_env["store"]
        orchestrator = isolated_env["orchestrator"]

        step_tid = isolated_env["seed_durable_parent"](
            "task_scen4", "Dispatch external webhook", TaskStateEnum.RUNNING.value, with_plan=True, tool_name="webhook.dispatch"
        )

        # Record attempt that reached external invocation boundary
        store.create_execution_attempt(
            task_id=step_tid,
            tool_name="webhook.dispatch",
            operation="dispatch",
            canonical_resource_id="https://api.external.com",
            canonical_arg_digest="digest_scen4",
            attempt_id="att_scen4",
            lease_id="lease_scen4",
            status="INVOKING",
            process_instance_id="proc_dead",
        )

        # Simulate system restart & recovery
        recovery = orchestrator.recover_durable_queue()
        found = next((x for x in recovery["tasks"] if x["task_id"] == "task_scen4"), None)
        assert found is not None
        assert found["action"] == "PRESERVED_OUTCOME_UNKNOWN"

        # Invariant: Never automatically replayed
        loaded = store.get_canonical_task("task_scen4")
        assert loaded.status == TaskStateEnum.OUTCOME_UNKNOWN.value

    def test_scenario_5_multiple_independent_tasks_isolation(self, isolated_env):
        """Scenario 5: One task waiting for approval does not block unrelated safe work."""
        scheduler = isolated_env["scheduler"]

        g1 = TaskGraph(graph_id="g_blocked")
        t_blocked = Task(
            task_id="t_sens_scen5",
            goal="Format Drive",
            tool_name="disk.format",
            permission_level="CONFIRMATION_REQUIRED",
            confirmation_state="PENDING",
        )
        g1.add_task(t_blocked)

        g2 = TaskGraph(graph_id="g_safe")
        t_safe = Task(
            task_id="t_safe_scen5",
            goal="Read system time",
            tool_name="system.time",
            permission_level="SAFE",
        )
        g2.add_task(t_safe)
        isolated_env["bind_graph_identity"](g1, "parent_scen5_blocked")
        isolated_env["bind_graph_identity"](g2, "parent_scen5_safe")

        from contracts.schemas import PermissionLevel
        mock_tool = MagicMock()
        mock_tool.permission_level = PermissionLevel.READ_ONLY

        mock_tcl = MagicMock()
        mock_tcl.execute_call.side_effect = lambda req, **kwargs: ActionResult(success=True, verified=True, output="Time: 12:00")
        mock_tcl.resolve_tool_and_operation.return_value = (mock_tool, None, None, None, None)
        scheduler.tool_calling_layer = mock_tcl

        with patch.object(scheduler, "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", output=res.output)):
            # Submit both graphs
            scheduler.submit_graph(g1)
            scheduler.submit_graph(g2)
            deadline = time.time() + 2.0
            while t_safe.status != TaskStatus.COMPLETED and time.time() < deadline:
                time.sleep(0.02)

            # Blocked task waits
            assert t_blocked.status == TaskStatus.WAITING_FOR_CONFIRMATION
            # Safe task completes without waiting for t_blocked
            assert t_safe.status == TaskStatus.COMPLETED

    def test_scenario_6_restart_recovery_multi_task(self, isolated_env):
        """Scenario 6: Mixed batch of queued, planning, executing, verifying, completed tasks recover correctly."""
        from pydantic_ai.models.test import TestModel
        from agents.planner_agent import PydanticAIPlannerAgent

        store = isolated_env["store"]
        orchestrator = isolated_env["orchestrator"]
        orchestrator._planner_agent = PydanticAIPlannerAgent(
            model=TestModel(custom_output_args={
                "plan_id": "plan_multi",
                "task_id": "m_queued",
                "goal": "G1",
                "steps": [{"step_id": "step_1", "goal": "Run op", "tool_name": "desktop.open_app", "tool_args": {"app_name": "calc"}, "dependencies": [], "expected_postconditions": ["ok"]}],
            })
        )

        # 1. Queued task
        isolated_env["seed_durable_parent"]("m_queued", "G1", TaskStateEnum.QUEUED.value)
        # 2. Planning task
        isolated_env["seed_durable_parent"]("m_plan", "G2", TaskStateEnum.PLANNING.value)
        # 3. Running task with pre-invocation attempt
        m3_step = isolated_env["seed_durable_parent"]("m_run_pre", "G3", TaskStateEnum.RUNNING.value, with_plan=True)
        store.create_execution_attempt(
            task_id=m3_step,
            tool_name="tool",
            operation="op",
            canonical_resource_id="res",
            canonical_arg_digest="dig",
            attempt_id="att_m3",
            lease_id="l3",
            process_instance_id="proc",
        )
        # 4. Running task with post-invocation attempt
        m4_step = isolated_env["seed_durable_parent"]("m_run_post", "G4", TaskStateEnum.RUNNING.value, with_plan=True)
        store.create_execution_attempt(
            task_id=m4_step,
            tool_name="tool",
            operation="op",
            canonical_resource_id="res",
            canonical_arg_digest="dig",
            attempt_id="att_m4",
            lease_id="l4",
            status="INVOKING",
            process_instance_id="proc",
        )
        # 5. Completed task
        store.save_canonical_task(CanonicalTaskState(task_id="m_comp", goal="G5", status=TaskStateEnum.COMPLETED.value))

        recovery = orchestrator.recover_durable_queue()
        rec_map = {x["task_id"]: x for x in recovery["tasks"]}

        assert rec_map["m_queued"]["action"] == "PLANNING_RESUMED"
        assert rec_map["m_plan"]["action"] == "PLANNING_RESUMED"
        assert rec_map["m_run_pre"]["action"] == "PLAN_RESUMED"
        assert rec_map["m_run_post"]["action"] == "PRESERVED_OUTCOME_UNKNOWN"
        # Completed task was never touched
        assert "m_comp" not in rec_map
