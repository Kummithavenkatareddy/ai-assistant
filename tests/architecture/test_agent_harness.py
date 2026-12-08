"""
Tests for Phase 5: Authoritative Agent Harness.
tests/architecture/test_agent_harness.py

Validates:
1. Successful multi-step task execution following the 10-step lifecycle:
   OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> ACT -> WAIT -> RE-OBSERVE -> VERIFY -> CHECKPOINT -> DECIDE
2. Action failure handling and classification.
3. Recoverable failure with context update and retry.
4. Wait for user interaction and clean resume.
5. Never continuing solely because a tool returned success (separation of tool, milestone, and goal success).
6. Checkpoint recovery across store instances.
7. Final verification guarding goal completion.
8. Safe collaborative cancellation without corrupting task state.
9. Failure classification across all 8 required categories.
10. Explicit wait conditions avoiding arbitrary sleep loops.
"""

import json
import pytest
from typing import Dict, Any, List

from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    TERMINAL_TASK_STATES,
)
from contracts.context import DecisionOutput
from persistence.task_state_store import TaskStateStore
from interaction.context.assembler import ContextAssembler
from core.prompt_builder import PromptBuilder
from execution.harness import (
    AgentHarness,
    FailureClassification,
    HarnessStepDecision,
    VerificationResult,
    WaitCondition,
    CancellationToken,
    HarnessTaskResult,
    classify_failure,
)


@pytest.fixture
def temp_store(tmp_path):
    """Provides a fresh isolated TaskStateStore backed by a temporary SQLite database."""
    db_file = str(tmp_path / "test_harness_tasks.db")
    return TaskStateStore(db_path=db_file)


class MockEnvironment:
    """Mock environment tracking observations and simulating browser/UI transitions."""
    def __init__(self, initial_url: str = "https://travel.example.com", initial_title: str = "Home"):
        self.url = initial_url
        self.title = initial_title
        self.obs_counter = 100
        self.elements: List[Dict[str, Any]] = [
            {"id": "src_input", "role": "textbox", "name": "Source"},
            {"id": "dest_input", "role": "textbox", "name": "Destination"},
            {"id": "btn_search", "role": "button", "name": "Search Buses"},
        ]
        self.history: List[Dict[str, Any]] = []

    def observe(self, task_state: CanonicalTaskState) -> Dict[str, Any]:
        self.obs_counter += 1
        return {
            "observation_id": f"obs_{self.obs_counter}",
            "url": self.url,
            "title": self.title,
            "candidate_elements": list(self.elements),
            "visible_summary": f"Current page: {self.title} at {self.url}",
        }

    def execute_action(self, action: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
        self.history.append({"action": action, "parameters": parameters})
        if action == "click" and "btn_search" in str(parameters.get("target_id", "")):
            self.url = "https://travel.example.com/results"
            self.title = "Search Results"
            self.elements = [
                {"id": "bus_card_1", "role": "card", "name": "Express 101"},
                {"id": "btn_select", "role": "button", "name": "Select Bus"},
            ]
            return {"success": True, "output": "Navigated to results"}
        elif action == "click" and "btn_select" in str(parameters.get("target_id", "")):
            self.url = "https://travel.example.com/checkout"
            self.title = "Checkout"
            self.elements = [
                {"id": "btn_pay", "role": "button", "name": "Pay Now"},
            ]
            return {"success": True, "output": "Selected bus"}
        elif action == "fill":
            return {"success": True, "output": f"Filled {parameters.get('value')}"}
        return {"success": True, "output": f"Action {action} executed"}


class TestAgentHarness:
    """Comprehensive test suite for the authoritative agent harness."""

    def test_successful_multi_step_task(self, temp_store):
        """
        Validates complete multi-step execution:
        Step 1: Fill search -> Step 2: Click search -> Step 3: Complete.
        Verifies checkpoints, state updates, and final completion.
        """
        task = CanonicalTaskState(
            task_id="task_harness_001",
            goal="Search and select bus from Bangalore to Hyderabad",
            status=TaskStateEnum.CREATED.value,
        )
        temp_store.save_canonical_task(task)

        env = MockEnvironment()
        harness = AgentHarness(task_store=temp_store)

        # Pre-scripted decision sequence for 3 cycles
        decisions = [
            # Cycle 1: Click search
            json.dumps({
                "thought": "Parameters filled, clicking search button.",
                "action": "click",
                "parameters": {"target_id": "obs_101_btn_search"},
                "expected_outcome": "Navigates to search results",
            }),
            # Cycle 2: Click select bus
            json.dumps({
                "thought": "On results page, selecting the first bus.",
                "action": "click",
                "parameters": {"target_id": "obs_102_btn_select"},
                "expected_outcome": "Navigates to checkout",
            }),
            # Cycle 3: Signal complete
            json.dumps({
                "thought": "Bus successfully selected and checkout reached.",
                "action": "complete",
                "parameters": {},
                "expected_outcome": "Goal fulfilled",
            }),
        ]
        decision_idx = 0

        def mock_decision_engine(prompt: str) -> str:
            nonlocal decision_idx
            res = decisions[decision_idx]
            decision_idx += 1
            return res

        def custom_verifier(action, pre_obs, post_obs, task_state, tool_result):
            if action.action == "complete":
                return VerificationResult(
                    tool_success=True,
                    milestone_success=True,
                    goal_success=True,
                    verified=True,
                    reason="Checkout verified and goal satisfied.",
                )
            return VerificationResult(
                tool_success=True,
                milestone_success=True,
                goal_success=False,
                verified=True,
                reason=f"Step {action.action} verified.",
                new_milestone=f"MILESTONE_{action.action.upper()}",
            )

        result = harness.run_loop(
            task_id="task_harness_001",
            observer=env.observe,
            decision_engine=mock_decision_engine,
            tool_executor=env.execute_action,
            verifier=custom_verifier,
            max_cycles=5,
        )

        assert result.completed is True
        assert result.decision == HarnessStepDecision.COMPLETE
        assert result.cycles_executed == 3
        assert result.checkpoints_recorded >= 3

        # Verify persisted task state
        loaded_task = temp_store.get_canonical_task("task_harness_001")
        assert loaded_task.status == TaskStateEnum.COMPLETED.value
        assert len(loaded_task.checkpoints) >= 3

    def test_never_continue_solely_on_tool_success_when_verification_fails(self, temp_store):
        """
        Validates that tool returning success=True does NOT cause the harness to continue
        if post-action observation verification fails.
        """
        task = CanonicalTaskState(
            task_id="task_harness_verif_002",
            goal="Book bus",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        env = MockEnvironment()
        harness = AgentHarness(task_store=temp_store, max_recoveries=2)

        call_count = 0
        def mock_decision_engine(prompt: str) -> str:
            nonlocal call_count
            call_count += 1
            import re
            match = re.search(r"- ID:\s*(obs_\w+)", prompt)
            target_id = match.group(1) if match else "obs_101_btn_search"
            return json.dumps({
                "thought": "Clicking submit button",
                "action": "click",
                "parameters": {"target_id": target_id},
            })

        attempt = 0
        def form_validation_executor(action: str, parameters: Dict[str, Any]):
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                # Tool call succeeds, but form stayed on same page with error
                return {"success": True, "output": "Clicked search, but validation error on field"}
            return env.execute_action(action, parameters)

        # Tool returns success=True, but Verifier rejects it because form was invalid
        attempts = 0
        def failing_verifier(action, pre_obs, post_obs, task_state, tool_result):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return VerificationResult(
                    tool_success=True,  # Tool claimed success!
                    milestone_success=False,
                    goal_success=False,
                    verified=False,  # But environment state verification failed!
                    reason="Required field 'Source' was rejected by form validator",
                    failure_classification=FailureClassification.RECOVERABLE,
                )
            else:
                return VerificationResult(
                    tool_success=True,
                    milestone_success=True,
                    goal_success=True,
                    verified=True,
                    reason="Successfully recovered and submitted.",
                )

        result = harness.run_loop(
            task_id="task_harness_verif_002",
            observer=env.observe,
            decision_engine=mock_decision_engine,
            tool_executor=form_validation_executor,
            verifier=failing_verifier,
            max_cycles=3,
        )

        # Invariant: Cycle 1 failed verification, triggered recovery, then Cycle 2 succeeded
        assert attempts == 2
        assert result.completed is True

        # Check that RECOVERY_TRIGGERED was checkpointed
        loaded_task = temp_store.get_canonical_task("task_harness_verif_002")
        checkpoints = [cp["milestone"] for cp in loaded_task.checkpoints]
        assert "RECOVERY_TRIGGERED" in checkpoints

    def test_action_failure_classified_and_recovered(self, temp_store):
        """
        Validates handling when a tool execution fails with an error:
        classified as RECOVERABLE, recovery state updated, retried with new context.
        """
        task = CanonicalTaskState(
            task_id="task_harness_rec_003",
            goal="Navigate and download ticket",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        env = MockEnvironment()
        harness = AgentHarness(task_store=temp_store, max_recoveries=3)

        execution_attempt = 0
        def flaky_tool_executor(action: str, parameters: Dict[str, Any]):
            nonlocal execution_attempt
            execution_attempt += 1
            if execution_attempt == 1:
                return {"success": False, "error": "Element obs_101_dest_input not clickable at point"}
            return {"success": True, "output": "Element clicked"}

        cycle_count = 0
        def decision_engine(prompt: str) -> str:
            nonlocal cycle_count
            cycle_count += 1
            if cycle_count == 1:
                return json.dumps({
                    "thought": "Filling destination",
                    "action": "click",
                    "parameters": {"target_id": "obs_101_dest_input"},
                })
            else:
                # Recovery context informs model of previous failure
                assert "RECOVERY MODE ACTIVE" in prompt
                return json.dumps({
                    "thought": "Retrying click with fresh target",
                    "action": "complete",
                    "parameters": {},
                })

        result = harness.run_loop(
            task_id="task_harness_rec_003",
            observer=env.observe,
            decision_engine=decision_engine,
            tool_executor=flaky_tool_executor,
            max_cycles=3,
        )

        assert result.completed is True
        loaded = temp_store.get_canonical_task("task_harness_rec_003")
        assert loaded.retry_count == 1
        assert "Element obs_101_dest_input not clickable" in str(loaded.recovery_state)

    def test_wait_for_user_and_resume(self, temp_store):
        """
        Validates:
        1. Model requests user interaction -> harness parks task in WAITING_FOR_USER.
        2. Harness cleanly returns without terminating with failure.
        3. resume_task() reactivates task with user input and continues execution.
        """
        task = CanonicalTaskState(
            task_id="task_harness_user_004",
            goal="Book bus requiring OTP confirmation",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        env = MockEnvironment()
        harness = AgentHarness(task_store=temp_store)

        # Decision engine requests OTP on cycle 1
        def request_user_engine(prompt: str) -> str:
            return json.dumps({
                "thought": "Payment page reached. OTP is required to proceed.",
                "action": "request_user",
                "parameters": {
                    "question": "Please enter the 6-digit OTP sent to your phone.",
                    "reason": "Payment 2FA verification",
                },
            })

        # Run loop - must stop at WAITING_FOR_USER
        res1 = harness.run_loop(
            task_id="task_harness_user_004",
            observer=env.observe,
            decision_engine=request_user_engine,
            tool_executor=env.execute_action,
        )

        assert res1.decision == HarnessStepDecision.WAIT_FOR_USER
        assert res1.completed is False
        assert "Please enter the 6-digit OTP" in res1.pending_question

        # Verify task state in database
        paused_task = temp_store.get_canonical_task("task_harness_user_004")
        assert paused_task.status == TaskStateEnum.WAITING_FOR_USER.value
        assert paused_task.pending_question == "Please enter the 6-digit OTP sent to your phone."

        # Now simulate user resuming with OTP "992831"
        def resume_engine(prompt: str) -> str:
            # Model receives user input in context
            return json.dumps({
                "thought": "User provided OTP. Completing task.",
                "action": "complete",
                "parameters": {},
            })

        res2 = harness.resume_task(
            task_id="task_harness_user_004",
            user_input="992831",
            observer=env.observe,
            decision_engine=resume_engine,
            tool_executor=env.execute_action,
        )

        assert res2.completed is True
        assert res2.decision == HarnessStepDecision.COMPLETE

        resumed_task = temp_store.get_canonical_task("task_harness_user_004")
        assert resumed_task.status == TaskStateEnum.COMPLETED.value
        assert resumed_task.pending_user_input == "992831"

    def test_cancellation_preserves_task_state_without_corruption(self, temp_store):
        """
        Validates cancellation:
        1. CancellationToken signals cancel mid-execution.
        2. Harness cleanly halts and marks status=CANCELLED.
        3. Checkpoints and task variables are preserved without corruption.
        """
        task = CanonicalTaskState(
            task_id="task_harness_cancel_005",
            goal="Long running data extraction",
            status=TaskStateEnum.RUNNING.value,
            variables={"extracted_count": 42, "auth_token": "token_xyz"},
            checkpoints=[{"milestone": "STEP_1_DONE", "summary": "Extracted 42 records"}],
        )
        temp_store.save_canonical_task(task)

        env = MockEnvironment()
        harness = AgentHarness(task_store=temp_store)

        token = CancellationToken()
        # Cancel before loop executes
        token.cancel(reason="User clicked cancel button in UI")

        def never_called_engine(prompt: str) -> str:
            pytest.fail("Decision engine should not be called after cancellation")

        result = harness.run_loop(
            task_id="task_harness_cancel_005",
            observer=env.observe,
            decision_engine=never_called_engine,
            tool_executor=env.execute_action,
            cancellation_token=token,
        )

        assert result.decision == HarnessStepDecision.CANCELLED
        assert result.completed is False
        assert "User clicked cancel button" in result.error

        # Ensure task state was preserved in store without corruption
        cancelled_task = temp_store.get_canonical_task("task_harness_cancel_005")
        assert cancelled_task.status == TaskStateEnum.CANCELLED.value
        assert cancelled_task.variables["extracted_count"] == 42
        assert cancelled_task.variables["auth_token"] == "token_xyz"
        assert len(cancelled_task.checkpoints) == 2
        assert cancelled_task.checkpoints[-1]["milestone"] == "TASK_CANCELLED"

    def test_checkpoint_recovery_after_interruption(self, temp_store, tmp_path):
        """
        Validates checkpoint recovery:
        1. Task executes step 1 and persists checkpoint.
        2. Process restarts with fresh store instance pointing to same DB.
        3. Task resumes from last checkpoint without redoing step 1.
        """
        task = CanonicalTaskState(
            task_id="task_harness_restart_006",
            goal="Book flight ticket",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        env = MockEnvironment()
        harness = AgentHarness(task_store=temp_store)

        # Step 1 execution
        def step1_engine(prompt: str) -> str:
            return json.dumps({
                "thought": "Filled flight details",
                "action": "click",
                "parameters": {"target_id": "obs_101_btn_search"},
            })

        # Run 1 cycle only
        harness.run_loop(
            task_id="task_harness_restart_006",
            observer=env.observe,
            decision_engine=step1_engine,
            tool_executor=env.execute_action,
            max_cycles=1,
        )

        # Simulate process restart with fresh store instance
        fresh_store = TaskStateStore(db_path=temp_store.db_path)
        fresh_harness = AgentHarness(task_store=fresh_store)

        loaded = fresh_store.get_canonical_task("task_harness_restart_006")
        assert len(loaded.checkpoints) >= 1

        # Step 2 execution on new harness
        def step2_engine(prompt: str) -> str:
            return json.dumps({
                "thought": "Booking confirmed",
                "action": "complete",
                "parameters": {},
            })

        final_res = fresh_harness.run_loop(
            task_id="task_harness_restart_006",
            observer=env.observe,
            decision_engine=step2_engine,
            tool_executor=env.execute_action,
            max_cycles=1,
        )

        assert final_res.completed is True
        assert final_res.status == TaskStateEnum.COMPLETED.value

    def test_failure_classification_categories(self):
        """
        Validates that classify_failure accurately identifies all 8 failure categories.
        """
        # 1. Transient
        assert classify_failure("Temporary connection timeout", "execution") == FailureClassification.TRANSIENT

        # 2. Recoverable
        assert classify_failure("Element obscured by dropdown, retry later", "execution") == FailureClassification.RECOVERABLE

        # 3. User Input Required
        assert classify_failure("User clarification required on bus time", "execution") == FailureClassification.USER_INPUT_REQUIRED
        assert classify_failure("OTP verification failed", "execution") == FailureClassification.USER_INPUT_REQUIRED

        # 4. Permission Required
        assert classify_failure("Permission required for checkout payment", "execution") == FailureClassification.PERMISSION_REQUIRED

        # 5. Provider Failure
        assert classify_failure("Gemini API rate limit quota exceeded", "decision") == FailureClassification.PROVIDER_FAILURE

        # 6. Invalid Action
        assert classify_failure("Malformed JSON missing field", "validation") == FailureClassification.INVALID_ACTION
        assert classify_failure("Stale or unobserved element ID", "validation") == FailureClassification.INVALID_ACTION

        # 7. Environment Failure
        assert classify_failure("Browser process crashed unexpectedly", "execution") == FailureClassification.ENVIRONMENT_FAILURE

        # 8. Terminal Goal Failure
        assert classify_failure("No buses found for this date; all routes sold out", "execution") == FailureClassification.TERMINAL_GOAL_FAILURE

    def test_explicit_wait_condition_executed_without_arbitrary_sleep(self):
        """
        Validates explicit wait condition evaluation using a predicate.
        """
        counter = 0
        def provider():
            nonlocal counter
            counter += 1
            return counter >= 3

        cond = WaitCondition(
            predicate=lambda val: val is True,
            timeout_seconds=2.0,
            poll_interval=0.01,
        )

        passed = cond.wait_until(provider)
        assert passed is True
        assert counter >= 3

    def test_final_verification_guards_goal_completion(self, temp_store):
        """
        Validates that goal completion is strictly protected by final verification.
        If the model signals 'complete' prematurely, verifier rejects it,
        harness triggers recovery and does NOT mark the task completed.
        """
        task = CanonicalTaskState(
            task_id="task_harness_final_verif_007",
            goal="Book flight to Tokyo",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        env = MockEnvironment()
        harness = AgentHarness(task_store=temp_store, max_recoveries=2)

        completion_attempts = 0
        def premature_complete_engine(prompt: str) -> str:
            nonlocal completion_attempts
            completion_attempts += 1
            if completion_attempts == 1:
                # Premature complete signal
                return json.dumps({
                    "thought": "I think I am done",
                    "action": "complete",
                    "parameters": {},
                })
            else:
                # Legitimate second action
                return json.dumps({
                    "thought": "Actually filling missing passport info",
                    "action": "click",
                    "parameters": {"target_id": "obs_101_btn_search"},
                })

        def strict_verifier(action, pre_obs, post_obs, task_state, tool_result):
            if action.action == "complete" and completion_attempts == 1:
                return VerificationResult(
                    tool_success=True,
                    milestone_success=False,
                    goal_success=False,
                    verified=False,
                    reason="Passport number was not provided; cannot complete booking.",
                )
            return VerificationResult(
                tool_success=True,
                milestone_success=True,
                goal_success=False,
                verified=True,
                reason="Passport field click verified",
            )

        result = harness.run_loop(
            task_id="task_harness_final_verif_007",
            observer=env.observe,
            decision_engine=premature_complete_engine,
            tool_executor=env.execute_action,
            verifier=strict_verifier,
            max_cycles=2,
        )

        # Invariant: Premature completion was rejected
        assert completion_attempts == 2
        loaded = temp_store.get_canonical_task("task_harness_final_verif_007")
        assert loaded.status != TaskStateEnum.COMPLETED.value
        assert loaded.retry_count >= 1
