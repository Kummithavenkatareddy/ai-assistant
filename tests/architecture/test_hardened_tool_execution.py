"""
Tests for Phase 7: Hardened Tool Calling and Execution.
tests/architecture/test_hardened_tool_execution.py

Validates:
1. Strict structured action schema declaration (tool, operation, arguments, task_id, expected_state, risk_level, observation_ref).
2. Rejection of unknown tools (UnknownToolError).
3. Rejection of unknown operations (UnknownOperationError).
4. Rejection of malformed arguments (MalformedArgumentsError).
5. Rejection of stale observation references (StaleObservationError).
6. Rejection of actions targeting another task (TaskMismatchError).
7. Rejection of actions violating permissions (PermissionDeniedError).
8. Concurrency & authoritative resource locking (Task 1 holds lock, Task 2 blocked/timed out).
9. Desktop focus exclusive input lifecycle: ACQUIRE -> execute -> verify -> release.
10. Lock cleanup guarantees: locks are never left held after execution failure or task termination.
11. End-to-end pipeline through Agent Harness -> ToolCallingLayer -> Task State Update.
"""

from __future__ import annotations

import time
import threading
from typing import Dict, Any, List, Optional
from unittest.mock import patch, MagicMock

import pytest

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.action_schema import (
    StructuredAction,
    ActionRiskLevel,
    UnknownToolError,
    UnknownOperationError,
    MalformedArgumentsError,
    StaleObservationError,
    TaskMismatchError,
    PermissionDeniedError,
    ResourceLockTimeoutError,
)
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.context import DecisionOutput
from execution.tools.base import BaseTool
from contracts.schemas import ToolSchema, ToolParameter, PermissionLevel
from interaction.sessions.context import TaskContext
from execution.resources.resource_manager import ResourceManager
from execution.resources.desktop_focus import DesktopFocusManager, get_desktop_focus_manager
from execution.resources.resource import LockMode
from persistence.task_state_store import TaskStateStore
from execution.harness import AgentHarness, HarnessStepDecision, VerificationResult
from execution.tools.registry import ToolRegistry, get_tool_registry
from execution.tools.calling_layer import ToolCallingLayer, get_tool_calling_layer
from security.permission_manager import PermissionManager, RiskLevel, PermissionResult


@pytest.fixture
def clean_resource_manager():
    """Provides a fresh isolated ResourceManager."""
    ResourceManager.reset()
    rm = ResourceManager.get_instance()
    yield rm
    ResourceManager.reset()


@pytest.fixture
def fresh_calling_layer(clean_resource_manager):
    """Provides a ToolCallingLayer wired to standard registry and clean resource manager."""
    registry = get_tool_registry()
    pm = PermissionManager()
    tcl = ToolCallingLayer(
        registry=registry,
        permission_manager=pm,
        resource_manager=clean_resource_manager,
    )
    return tcl


@pytest.fixture
def temp_task_store(tmp_path):
    """Provides a temporary isolated TaskStateStore."""
    db_file = str(tmp_path / "test_phase7_tasks.db")
    return TaskStateStore(db_path=db_file)


# ============================================================================
# 1. Action Schema Structure & Rejections
# ============================================================================

class TestStructuredActionValidation:
    """Validates strict action schema attributes and deterministic rejections."""

    def test_structured_action_attributes(self):
        """Action must declare tool, operation, arguments, task_id, expected_state, risk_level, observation_ref."""
        action = StructuredAction(
            tool="spotify",
            operation="search",
            arguments={"query": "Viva La Vida"},
            task_id="task_spotify_1",
            expected_state="Song list displayed with search results",
            risk_level="SAFE",
            observation_ref="obs_step_1",
        )
        assert action.tool == "spotify"
        assert action.operation == "search"
        assert action.canonical_name == "spotify.search"
        assert action.arguments == {"query": "Viva La Vida"}
        assert action.task_id == "task_spotify_1"
        assert action.expected_state == "Song list displayed with search results"
        assert action.risk_level == "SAFE"
        assert action.observation_ref == "obs_step_1"
        assert action.action_id.startswith("act_")

    def test_reject_unknown_tool(self, fresh_calling_layer):
        """Must reject unknown/unregistered tools with UnknownToolError."""
        action = StructuredAction(
            tool="quantum_teleporter",
            operation="engage_warp",
            arguments={"coordinates": [0, 0, 0]},
            task_id="task_test_1",
        )
        result = fresh_calling_layer.execute_action(action)
        assert result.is_success is False
        assert result.error_type == "UnknownToolError"
        assert result.error_code == "UNKNOWN_TOOL"
        assert "Unknown tool 'quantum_teleporter'" in result.error

    def test_reject_unknown_operation(self, fresh_calling_layer):
        """Must reject unknown operations for a known tool family with UnknownOperationError."""
        action = StructuredAction(
            tool="spotify",
            operation="format_hard_drive",
            arguments={"confirm": True},
            task_id="task_test_2",
        )
        result = fresh_calling_layer.execute_action(action)
        assert result.is_success is False
        assert result.error_type == "UnknownOperationError"
        assert result.error_code == "UNKNOWN_OPERATION"
        assert "Unknown operation 'format_hard_drive' for tool 'spotify'" in result.error
        # Check that supported operations are reported
        assert "search" in result.error
        assert "play" in result.error

    def test_reject_malformed_arguments(self, fresh_calling_layer):
        """Must reject actions with missing required parameters with MalformedArgumentsError."""
        action = StructuredAction(
            tool="desktop",
            operation="open_app",
            arguments={},  # app_name is required by desktop.open_app
            task_id="task_test_3",
        )
        result = fresh_calling_layer.execute_action(action)
        assert result.is_success is False
        assert result.error_type == "MalformedArgumentsError"
        assert result.error_code == "MALFORMED_ARGUMENTS"
        assert "Missing required parameter 'app_name'" in result.error

    def test_reject_stale_observation_reference(self, fresh_calling_layer):
        """Must reject actions planned against a superseded observation ID."""
        action = StructuredAction(
            tool="desktop",
            operation="open_app",
            arguments={"app_name": "calc"},
            task_id="task_test_4",
            observation_ref="obs_version_1",
        )
        result = fresh_calling_layer.execute_action(
            action=action,
            active_observation_id="obs_version_2",  # Current state has progressed
        )
        assert result.is_success is False
        assert result.error_type == "StaleObservationError"
        assert result.error_code == "STALE_OBSERVATION"
        assert "Stale observation reference" in result.error
        assert "obs_version_1" in result.error
        assert "obs_version_2" in result.error

    def test_reject_action_targeting_another_task(self, fresh_calling_layer):
        """Must reject actions targeting a task_id different from the active context."""
        action = StructuredAction(
            tool="desktop",
            operation="open_app",
            arguments={"app_name": "calc"},
            task_id="task_rogue_999",  # Targets other task
        )
        ctx = TaskContext(task_id="task_active_123", goal="Open calculator")
        result = fresh_calling_layer.execute_action(action, context=ctx)

        assert result.is_success is False
        assert result.error_type == "TaskMismatchError"
        assert result.error_code == "TASK_MISMATCH"
        assert "Task mismatch" in result.error
        assert "task_rogue_999" in result.error
        assert "task_active_123" in result.error


# ============================================================================
# 2. Permission Denial & Safety Boundaries
# ============================================================================

class TestPermissionDenial:
    """Validates that dangerous or unauthorized actions are stopped before execution."""

    def test_action_violating_permissions_is_rejected(self, clean_resource_manager):
        """Actions violating permissions must be blocked with PermissionDeniedError."""
        registry = get_tool_registry()
        mock_pm = MagicMock(spec=PermissionManager)
        mock_pm._evaluate_risk.return_value = PermissionResult(
            is_allowed=False,
            risk=RiskLevel.DANGEROUS,
            reason="Destructive operations forbidden by active policy.",
        )
        tcl = ToolCallingLayer(
            registry=registry,
            permission_manager=mock_pm,
            resource_manager=clean_resource_manager,
        )

        action = StructuredAction(
            tool="desktop",
            operation="open_app",
            arguments={"app_name": "cmd.exe"},
            task_id="task_perm_1",
        )
        result = tcl.execute_action(action)
        assert result.is_success is False
        assert result.error_type == "PermissionDeniedError"
        assert result.error_code == "PERMISSION_DENIED"
        assert "Destructive operations forbidden" in result.error

    def test_dangerous_risk_level_without_confirmation_is_blocked(self, fresh_calling_layer):
        """Actions declaring DANGEROUS risk level without context confirmation must be blocked."""
        action = StructuredAction(
            tool="desktop",
            operation="open_app",
            arguments={"app_name": "notepad"},
            task_id="task_perm_2",
            risk_level="DANGEROUS",
        )
        ctx = TaskContext(task_id="task_perm_2", metadata={"confirmed": False})
        result = fresh_calling_layer.execute_action(action, context=ctx)

        assert result.is_success is False
        assert result.error_type == "PermissionDeniedError"
        assert "blocked without explicit confirmation" in result.error


# ============================================================================
# 3. Concurrency & Authoritative Resource Locking
# ============================================================================

class TestResourceLockingAndConcurrency:
    """Validates that resource locks prevent conflicting concurrent execution."""

    def test_concurrency_exclusive_lock_blocks_other_task(self, clean_resource_manager):
        """Task 1 holding exclusive resource lock blocks Task 2 from concurrent acquisition."""
        rm = clean_resource_manager

        # Task 1 acquires exclusive lock on desktop_focus
        grant_1 = rm.acquire(task_id="task_alpha", resource_ids=["desktop_focus"], mode=LockMode.EXCLUSIVE)
        assert grant_1 is not None
        assert rm.is_locked("desktop_focus") is True

        # Task 2 attempts to acquire the same lock with non-blocking try_acquire -> must fail
        grant_2 = rm.try_acquire(task_id="task_beta", resource_ids=["desktop_focus"], mode=LockMode.EXCLUSIVE)
        assert grant_2 is None, "Task 2 must be blocked while Task 1 holds exclusive lock"

        # Task 1 releases lock
        rm.release(grant_1)
        assert rm.is_locked("desktop_focus") is False

        # Task 2 can now acquire
        grant_2_retry = rm.try_acquire(task_id="task_beta", resource_ids=["desktop_focus"], mode=LockMode.EXCLUSIVE)
        assert grant_2_retry is not None
        rm.release(grant_2_retry)

    def test_concurrent_tool_execution_respects_resource_locks(self, fresh_calling_layer, clean_resource_manager):
        """When Task 1 executes with exclusive desktop lock, Task 2 is blocked."""
        rm = clean_resource_manager
        order_of_events = []
        task_1_barrier = threading.Event()

        # Custom tool requiring SPOTIFY lock
        class LongRunningTool(BaseTool):
            def __init__(self):
                schema = ToolSchema(name="mock.heavy_tool", description="Long tool", parameters={})
                super().__init__(
                    name="mock.heavy_tool",
                    description="Long tool",
                    input_schema=schema,
                    permission_level=PermissionLevel.SAFE_WRITE,
                    required_resources=["HEAVY_COMPUTE"],
                    timeout=5.0,
                )
            def execute(self, params, context=None, cancellation_token=None):
                order_of_events.append("task_1_executing")
                task_1_barrier.set()
                time.sleep(0.15)
                order_of_events.append("task_1_done")
                return ActionResult.execution_success(action=self.name, message="Done 1")

        fresh_calling_layer.registry.register(LongRunningTool(), overwrite=True)

        def worker_task_1():
            action_1 = StructuredAction(tool="mock", operation="heavy_tool", task_id="task_worker_1")
            fresh_calling_layer.execute_action(action_1)

        t1 = threading.Thread(target=worker_task_1)
        t1.start()

        # Wait until task 1 is inside the locked execution
        assert task_1_barrier.wait(timeout=1.0) is True

        # Task 2 attempts to acquire HEAVY_COMPUTE with timeout 0.05s while Task 1 is holding it
        with pytest.raises(Exception):
            rm.acquire(task_id="task_worker_2", resource_ids=["heavy_compute"], timeout=0.05)

        t1.join()
        assert "task_1_executing" in order_of_events
        assert "task_1_done" in order_of_events
        assert rm.is_locked("heavy_compute") is False


# ============================================================================
# 4. Desktop Focus: ACQUIRE -> execute -> verify -> release
# ============================================================================

class TestDesktopFocusLifecycle:
    """Validates exclusive desktop focus acquisition, verification, and release lifecycle."""

    def test_desktop_focus_lifecycle_acquire_execute_verify_release(self, fresh_calling_layer, clean_resource_manager):
        """Desktop input action executes the complete ACQUIRE -> execute -> verify -> release cycle."""
        rm = clean_resource_manager
        focus_mgr = DesktopFocusManager(resource_manager=rm)
        fresh_calling_layer.desktop_focus_manager = focus_mgr

        execution_log = []

        class FocusedInputTool(BaseTool):
            def __init__(self):
                schema = ToolSchema(
                    name="desktop.type_text",
                    description="Types text",
                    parameters={"text": ToolParameter(name="text", type_name="string", required=True)},
                )
                super().__init__(
                    name="desktop.type_text",
                    description="Types text",
                    input_schema=schema,
                    permission_level=PermissionLevel.SAFE_WRITE,
                    required_resources=[],  # DesktopFocusManager auto-injects desktop_focus
                    has_verification=True,
                )

            def execute(self, params, context=None, cancellation_token=None):
                # Verify lock is strictly ACQUIRED and HELD during execute
                is_held = focus_mgr.is_focus_held()
                owner = focus_mgr.get_focus_owner()
                execution_log.append(("execute", is_held, owner))
                return ActionResult.execution_success(action=self.name, message=f"Typed {params['text']}")

            def verify(self, params, result, context=None):
                # Verify lock is STILL HELD during verification probe
                is_held = focus_mgr.is_focus_held()
                owner = focus_mgr.get_focus_owner()
                execution_log.append(("verify", is_held, owner))
                result.verified = True
                return result

        fresh_calling_layer.registry.register(FocusedInputTool(), overwrite=True)

        action = StructuredAction(
            tool="desktop",
            operation="type_text",
            arguments={"text": "Hello World"},
            task_id="task_focus_test",
            requires_desktop_focus=True,
        )

        # Before execution: focus is released
        assert focus_mgr.is_focus_held() is False

        # Execute
        res = fresh_calling_layer.execute_action(action)

        # After execution: focus is guaranteed RELEASED
        assert res.is_success is True
        assert res.verified is True
        assert focus_mgr.is_focus_held() is False

        # Verify exact sequence
        assert len(execution_log) == 2
        assert execution_log[0] == ("execute", True, "task_focus_test")
        assert execution_log[1] == ("verify", True, "task_focus_test")


# ============================================================================
# 5. Lock Cleanup Guarantees (No Locks Left Held on Failure)
# ============================================================================

class TestLockCleanupOnFailure:
    """Validates that exceptions and task failures never leave locks held."""

    def test_lock_cleanup_when_tool_crashes(self, fresh_calling_layer, clean_resource_manager):
        """When a tool raises an unhandled exception midway, the lock must be cleanly released."""
        rm = clean_resource_manager
        focus_mgr = DesktopFocusManager(resource_manager=rm)
        fresh_calling_layer.desktop_focus_manager = focus_mgr

        class CrashingTool(BaseTool):
            def __init__(self):
                schema = ToolSchema(name="desktop.crash_test", description="Crashes", parameters={})
                super().__init__(
                    name="desktop.crash_test",
                    description="Crashes",
                    input_schema=schema,
                    permission_level=PermissionLevel.SAFE_WRITE,
                    required_resources=["DESKTOP_INPUT"],
                )
            def execute(self, params, context=None, cancellation_token=None):
                raise RuntimeError("Hardware device unplugged during desktop operation!")

        fresh_calling_layer.registry.register(CrashingTool(), overwrite=True)

        action = StructuredAction(
            tool="desktop",
            operation="crash_test",
            task_id="task_crash_1",
            requires_desktop_focus=True,
        )

        res = fresh_calling_layer.execute_action(action)
        assert res.is_success is False
        assert "Hardware device unplugged" in res.error

        # CRITICAL INVARIANT: Locks must not be held after tool failure!
        assert rm.is_locked("desktop_focus") is False
        assert rm.is_locked("desktop_input") is False

    def test_harness_lock_cleanup_on_task_failure(self, temp_task_store, clean_resource_manager):
        """When an AgentHarness execution loop terminates with failure, all task locks are released."""
        rm = clean_resource_manager

        # Task manually holds a lock that simulates leaked state
        rm.acquire(task_id="task_harness_clean", resource_ids=["desktop_focus", "browser"])
        assert rm.is_locked("desktop_focus") is True
        assert rm.is_locked("browser") is True

        # Initialize canonical task
        task = CanonicalTaskState(
            task_id="task_harness_clean",
            goal="Test lock cleanup",
            intent="clean_intent",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task)

        harness = AgentHarness(
            task_store=temp_task_store,
            resource_manager=rm,
        )

        # Decision engine triggers an immediate provider failure
        def failing_engine(prompt: str):
            raise ValueError("LLM inference service quota exhausted")

        result = harness.run_loop(
            task_id=task.task_id,
            observer=lambda s: {"observation_id": "obs_1"},
            decision_engine=failing_engine,
            tool_executor=lambda a, p: {"success": True},
        )

        # Task ended in failure
        assert result.completed is False
        assert result.decision == HarnessStepDecision.FAILED

        # INVARIANT: Harness finally block must sweep and release all locks for this task!
        assert rm.is_locked("desktop_focus") is False
        assert rm.is_locked("browser") is False


# ============================================================================
# 6. End-to-End Pipeline Integration
# ============================================================================

class TestHardenedExecutionPipelineIntegration:
    """Validates the complete 8-step pipeline through the Agent Harness."""

    def test_agent_harness_dispatches_through_tool_calling_layer(self, temp_task_store, clean_resource_manager):
        """All agent actions flow: Harness -> ToolCallingLayer -> Schema -> Perms -> Lock -> Exec -> Verify -> Store."""
        rm = clean_resource_manager
        registry = get_tool_registry()
        tcl = ToolCallingLayer(registry=registry, resource_manager=rm)

        executed_actions = []

        class PipelineTrackTool(BaseTool):
            def __init__(self):
                schema = ToolSchema(
                    name="pipeline.search_bus",
                    description="Search buses",
                    parameters={"route": ToolParameter(name="route", type_name="string", required=True)},
                )
                super().__init__(
                    name="pipeline.search_bus",
                    description="Search buses",
                    input_schema=schema,
                    permission_level=PermissionLevel.SAFE_WRITE,
                    required_resources=["BROWSER_WINDOW"],
                    has_verification=True,
                )
            def execute(self, params, context=None, cancellation_token=None):
                executed_actions.append(params["route"])
                return ActionResult.execution_success(
                    action=self.name,
                    data={"results": ["Bus 101 Express"]},
                )
            def verify(self, params, result, context=None):
                result.verified = True
                result.verification_status = "VERIFIED"
                return result

        registry.register(PipelineTrackTool(), overwrite=True)

        task = CanonicalTaskState(
            task_id="task_pipeline_e2e",
            goal="Book travel bus",
            intent="travel_search",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task)

        harness = AgentHarness(
            task_store=temp_task_store,
            tool_calling_layer=tcl,
            resource_manager=rm,
        )

        step_counter = 0

        def decision_engine(prompt: str) -> str:
            nonlocal step_counter
            step_counter += 1
            if step_counter == 1:
                return '{"thought": "Search buses", "action": "pipeline.search_bus", "parameters": {"route": "Nellore-Bangalore"}}'
            return '{"thought": "Task goal verified", "action": "complete", "parameters": {}}'

        res = harness.run_loop(
            task_id=task.task_id,
            observer=lambda s: {"observation_id": f"obs_{step_counter}"},
            decision_engine=decision_engine,
            tool_executor=tcl,  # Passes through ToolCallingLayer
            available_tools=["pipeline.search_bus", "complete"],
            verifier=lambda a, pre, post, s, r: VerificationResult(
                tool_success=True,
                milestone_success=True,
                goal_success=(a.action == "complete"),
                verified=True,
            ),
        )

        assert res.completed is True
        assert res.decision == HarnessStepDecision.COMPLETE
        assert executed_actions == ["Nellore-Bangalore"]

        # Check authoritative task store updated
        final_task = temp_task_store.get_canonical_task(task.task_id)
        assert final_task.status == TaskStateEnum.COMPLETED.value
        assert len(final_task.checkpoints) >= 2
        # Verify no resource locks remain held
        assert rm.is_locked("browser_window") is False
