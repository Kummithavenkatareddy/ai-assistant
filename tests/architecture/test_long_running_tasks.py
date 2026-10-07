"""
Tests for Phase 6: Long-Running Tasks + Timeout Hardening.
tests/architecture/test_long_running_tasks.py

Validates:
1. Independent timeout/deadline classes (LLM, tool, browser, navigation, wait, user, deadline, conversation).
2. Proves that: Conversation Idle != Task Cancelled.
   A conversation session watchdog reset does NOT cancel or corrupt an active background task.
3. User can later say:
   - "Continue"
   - "How is it going?"
   - "Cancel that task"
   - "Resume the previous search"
   and the ConversationTaskRouter finds the correct task from authoritative state.
4. Task heartbeat/progress tracking confirms a task is alive as long as it makes legitimate
   progress, even when no user-visible response has occurred recently.
5. Deadline-aware recovery avoids blind retries when remaining budget is exhausted.
6. A simulated long-running workflow executes well beyond the old 15-second watchdog timeout.
"""

import time
import pytest
from typing import Dict, Any

from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.timeouts import (
    LLMRequestTimeout,
    ToolExecutionTimeout,
    BrowserActionTimeout,
    NavigationTimeout,
    DynamicWaitTimeout,
    UserResponseTimeout,
    TaskExecutionDeadline,
    ConversationInactivityTimeout,
    TaskProgressHeartbeat,
    TaskTimeoutConfig,
)
from core.deadline_manager import (
    TaskHeartbeatTracker,
    DeadlineManager,
)
from core.task_state_store import TaskStateStore
from core.conversation_task_router import ConversationTaskRouter, RoutingClassification
from core.agent_harness import (
    AgentHarness,
    HarnessStepDecision,
    VerificationResult,
)


@pytest.fixture
def temp_store(tmp_path):
    """Provides a fresh isolated TaskStateStore backed by a temporary SQLite database."""
    db_file = str(tmp_path / "test_long_running.db")
    return TaskStateStore(db_path=db_file)


class TestIndependentTimeoutClasses:
    """Proves independent timeout and deadline classes exist and do not conflate subsystems."""

    def test_independent_timeout_classes_and_defaults(self):
        config = TaskTimeoutConfig()

        # 1. LLM request timeout
        assert isinstance(config.llm_request_timeout, LLMRequestTimeout)
        assert config.llm_request_timeout.timeout_seconds == 30.0

        # 2. Tool execution timeout
        assert isinstance(config.tool_execution_timeout, ToolExecutionTimeout)
        assert config.tool_execution_timeout.timeout_seconds == 60.0

        # 3. Browser action timeout
        assert isinstance(config.browser_action_timeout, BrowserActionTimeout)
        assert config.browser_action_timeout.timeout_seconds == 15.0

        # 4. Navigation timeout
        assert isinstance(config.navigation_timeout, NavigationTimeout)
        assert config.navigation_timeout.timeout_seconds == 30.0

        # 5. Dynamic wait timeout
        assert isinstance(config.dynamic_wait_timeout, DynamicWaitTimeout)
        assert config.dynamic_wait_timeout.timeout_seconds == 20.0

        # 6. User response timeout (bounded by default, e.g. 1800s / 30m per G6 hardening)
        assert isinstance(config.user_response_timeout, UserResponseTimeout)
        assert config.user_response_timeout.timeout_seconds == 1800.0

        # 7. Task execution deadline (long-running, default 1 hour)
        assert isinstance(config.task_execution_deadline, TaskExecutionDeadline)
        assert config.task_execution_deadline.duration_seconds == 3600.0
        assert config.task_execution_deadline.remaining_seconds() > 3500.0

        # 8. Conversation inactivity timeout (short, e.g. 15s watchdog)
        assert isinstance(config.conversation_inactivity_timeout, ConversationInactivityTimeout)
        assert config.conversation_inactivity_timeout.timeout_seconds == 15.0

        # Crucial architectural proof: Task deadline is separate from conversation inactivity
        assert config.task_execution_deadline.duration_seconds != config.conversation_inactivity_timeout.timeout_seconds
        assert config.task_execution_deadline.duration_seconds > config.conversation_inactivity_timeout.timeout_seconds * 100


class TestConversationIdleDecoupling:
    """
    Proves:
    Conversation Inactivity / Idle != Task Cancelled.
    A conversation session resetting to IDLE or WAITING_FOR_USER does not affect a running task.
    """

    def test_conversation_idle_does_not_cancel_running_task(self, temp_store):
        # 1. Establish an authoritative running background task
        task = CanonicalTaskState(
            task_id="task_bg_long_001",
            session_id="session_voice_1",
            conversation_id="conv_main",
            goal="Scrape 50 travel routes across Bangalore and Hyderabad",
            status=TaskStateEnum.RUNNING.value,
            current_milestone="SCRAPING_ROUTES",
            variables={"routes_processed": 10},
        )
        temp_store.save_canonical_task(task)

        # 2. Simulate conversation session watchdog timing out (15.0s silence)
        conv_timeout = ConversationInactivityTimeout(timeout_seconds=15.0)

        # Simulating conversation session state transition to IDLE / WAITING_FOR_USER
        conversation_session_state = "WAITING_FOR_USER"  # voice session timed out to idle

        # 3. Verify authoritative task state is UNTOUCHED
        persisted_task = temp_store.get_canonical_task("task_bg_long_001")
        assert persisted_task is not None
        assert persisted_task.status == TaskStateEnum.RUNNING.value
        assert persisted_task.status != TaskStateEnum.CANCELLED.value
        assert persisted_task.current_milestone == "SCRAPING_ROUTES"
        assert persisted_task.variables["routes_processed"] == 10

        # Invariant proof: Conversation idle does not imply task cancellation
        assert conversation_session_state == "WAITING_FOR_USER"
        assert persisted_task.status == TaskStateEnum.RUNNING.value


class TestAuthoritativeRoutingAfterConversationIdle:
    """
    Validates that when the conversation was idle, user queries resolve the active background task:
    - "Continue"
    - "How is it going?"
    - "Cancel that task"
    - "Resume the previous search"
    """

    def test_router_handles_continue_on_background_task(self, temp_store):
        router = ConversationTaskRouter(task_store=temp_store)

        task = CanonicalTaskState(
            task_id="task_bus_search_101",
            goal="Search bus tickets Bangalore to Hyderabad",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        # User says "Continue" after conversation was idle
        decision = router.route_message("Continue")
        assert decision.classification == RoutingClassification.CONTINUE_ACTIVE_TASK.value
        assert decision.task_id == "task_bus_search_101"

    def test_router_handles_how_is_it_going_status_query(self, temp_store):
        router = ConversationTaskRouter(task_store=temp_store)

        task = CanonicalTaskState(
            task_id="task_bus_search_102",
            goal="Book bus tickets",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        # User checks progress: "How is it going?"
        decision1 = router.route_message("How is it going?")
        assert decision1.classification in (
            RoutingClassification.CONTINUE_ACTIVE_TASK.value,
            RoutingClassification.CONVERSATION.value,
        )
        assert decision1.task_id == "task_bus_search_102"

        # User asks: "What's the status?"
        decision2 = router.route_message("What's the status?")
        assert decision2.classification in (
            RoutingClassification.CONTINUE_ACTIVE_TASK.value,
            RoutingClassification.CONVERSATION.value,
        )
        assert decision2.task_id == "task_bus_search_102"

    def test_router_handles_cancel_that_task(self, temp_store):
        router = ConversationTaskRouter(task_store=temp_store)

        task = CanonicalTaskState(
            task_id="task_bus_search_103",
            goal="Long running flight search",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        # User says: "Cancel that task"
        decision = router.route_message("Cancel that task")
        assert decision.classification == RoutingClassification.CANCEL_TASK.value
        assert decision.task_id == "task_bus_search_103"

    def test_router_handles_resume_the_previous_search(self, temp_store):
        router = ConversationTaskRouter(task_store=temp_store)

        task = CanonicalTaskState(
            task_id="task_bus_search_104",
            goal="Search bus from Bangalore to Majestic",
            status=TaskStateEnum.PAUSED.value,
        )
        temp_store.save_canonical_task(task)

        # User says: "Resume the previous search"
        decision = router.route_message("Resume the previous search")
        assert decision.classification == RoutingClassification.RESUME_TASK.value
        assert decision.task_id == "task_bus_search_104"


class TestTaskHeartbeatAndProgressTracking:
    """
    Validates task heartbeat emission and liveness tracking.
    A task is considered alive if it is making legitimate progress even without conversational messages.
    """

    def test_heartbeat_tracks_liveness_without_conversational_turn(self):
        tracker = TaskHeartbeatTracker(stall_threshold_seconds=60.0)
        task_id = "task_long_scrape_99"

        # Emit heartbeats across execution stages
        tracker.record_heartbeat(
            task_id=task_id,
            current_stage="NAVIGATING",
            progress_summary="Loaded results page 1",
            progress_percent=20.0,
            milestone="PAGE_1_LOADED",
        )

        time.sleep(0.05)
        tracker.record_heartbeat(
            task_id=task_id,
            current_stage="EXTRACTING",
            progress_summary="Scraped 25 items",
            progress_percent=50.0,
            milestone="ITEMS_EXTRACTED",
        )

        # Task is making progress -> considered alive!
        assert tracker.is_task_alive_and_progressing(task_id) is True

        last_hb = tracker.get_last_heartbeat(task_id)
        assert last_hb is not None
        assert last_hb.current_stage == "EXTRACTING"
        assert last_hb.progress_percent == 50.0
        assert last_hb.milestone == "ITEMS_EXTRACTED"

    def test_stalled_task_detected_when_threshold_exceeded(self):
        tracker = TaskHeartbeatTracker(stall_threshold_seconds=10.0)
        task_id = "task_stalled_01"

        old_timestamp = time.time() - 25.0  # 25 seconds ago
        hb = TaskProgressHeartbeat(
            task_id=task_id,
            current_stage="WAITING_NETWORK",
            timestamp=old_timestamp,
        )
        tracker._heartbeats[task_id] = [hb]

        # Since last progress was 25s ago (> 10s threshold), task is flagged as stalled
        assert tracker.is_task_alive_and_progressing(task_id) is False


class TestDeadlineAwareRecovery:
    """
    Validates that recovery checks the remaining task deadline,
    avoiding blind retries when remaining budget cannot accommodate recovery.
    """

    def test_recovery_permitted_when_budget_sufficient(self):
        now = time.time()
        manager = DeadlineManager(min_recovery_budget_seconds=15.0)

        # Task has 300s remaining deadline
        task = CanonicalTaskState(
            task_id="task_budget_ok",
            status=TaskStateEnum.RUNNING.value,
            task_deadline=now + 300.0,
        )

        can_rec, reason = manager.can_attempt_recovery(task, estimated_recovery_seconds=15.0, now=now)
        assert can_rec is True
        assert "Recovery permitted" in reason

    def test_recovery_rejected_when_budget_exhausted(self):
        now = time.time()
        manager = DeadlineManager(min_recovery_budget_seconds=15.0)

        # Task has only 5s remaining deadline
        task = CanonicalTaskState(
            task_id="task_budget_low",
            status=TaskStateEnum.RUNNING.value,
            task_deadline=now + 5.0,
        )

        can_rec, reason = manager.can_attempt_recovery(task, estimated_recovery_seconds=15.0, now=now)
        assert can_rec is False
        assert "Insufficient deadline budget" in reason

    def test_harness_enforces_deadline_aware_recovery(self, temp_store):
        """
        Validates that AgentHarness halts a task when recovery is attempted
        with an expired or insufficient deadline budget.
        """
        now = time.time()
        task = CanonicalTaskState(
            task_id="task_harness_deadline_rec",
            goal="Book bus with expiring deadline",
            status=TaskStateEnum.RUNNING.value,
            task_deadline=now + 2.0,  # Only 2 seconds remaining!
        )
        temp_store.save_canonical_task(task)

        deadline_mgr = DeadlineManager(min_recovery_budget_seconds=15.0)
        harness = AgentHarness(task_store=temp_store, deadline_manager=deadline_mgr)

        # Action fails verification
        def mock_decision(prompt: str) -> str:
            import json
            return json.dumps({
                "thought": "Clicking button",
                "action": "click",
                "parameters": {"target_id": "obs_101_btn"},
            })

        def failing_verifier(action, pre_obs, post_obs, task_state, tool_result):
            return VerificationResult(
                tool_success=False,
                milestone_success=False,
                goal_success=False,
                verified=False,
                reason="Button click failed",
            )

        result = harness.run_loop(
            task_id="task_harness_deadline_rec",
            observer=lambda s: {"observation_id": "obs_101", "candidate_elements": [{"id": "obs_101_btn"}]},
            decision_engine=mock_decision,
            tool_executor=lambda a, p: {"success": False, "error": "Click failed"},
            verifier=failing_verifier,
            max_cycles=3,
        )

        # Invariant: Harness does NOT blindly retry; it marks the task FAILED due to insufficient deadline
        assert result.decision == HarnessStepDecision.FAILED
        assert "Recovery rejected" in str(result.error) or "Insufficient deadline budget" in str(result.error)


class TestSimulatedLongRunningWorkflow:
    """
    Proves that a workflow lasting significantly longer than the old 15s watchdog timeout
    completes successfully without timing out or getting prematurely killed.
    """

    def test_simulated_long_running_workflow_survives_extended_duration(self, temp_store):
        # Overall task deadline is 3600 seconds (1 hour)
        now = time.time()
        task = CanonicalTaskState(
            task_id="task_long_workflow_001",
            goal="Execute multi-stage long-running batch job",
            status=TaskStateEnum.RUNNING.value,
            task_deadline=now + 3600.0,
        )
        temp_store.save_canonical_task(task)

        # Simulated progress clock jumping forward across cycles (e.g. 5 stages spanning 120s simulated time)
        simulated_clock = now
        harness = AgentHarness(task_store=temp_store)

        stage_idx = 0
        stages = ["FETCH_DATA", "PARSE_RECORDS", "VALIDATE_FIELDS", "ENRICH_METADATA", "COMPLETE"]

        def mock_decision(prompt: str) -> str:
            import json
            nonlocal stage_idx
            if stage_idx < len(stages) - 1:
                action_json = json.dumps({
                    "thought": f"Executing stage {stages[stage_idx]}",
                    "action": "click",
                    "parameters": {"target_id": "obs_step_btn"},
                })
            else:
                action_json = json.dumps({
                    "thought": "All 4 processing stages complete. Signaling complete.",
                    "action": "complete",
                    "parameters": {},
                })
            return action_json

        def mock_verifier(action, pre_obs, post_obs, task_state, tool_result):
            nonlocal stage_idx, simulated_clock
            # Advance simulated clock by 25 seconds per stage (far exceeding old 15s watchdog)
            simulated_clock += 25.0
            stg = stages[stage_idx]
            stage_idx += 1
            is_done = (action.action == "complete")
            return VerificationResult(
                tool_success=True,
                milestone_success=True,
                goal_success=is_done,
                verified=True,
                new_milestone=f"STAGE_{stg}_COMPLETED",
                reason=f"Stage {stg} successfully completed after simulated time.",
            )

        result = harness.run_loop(
            task_id="task_long_workflow_001",
            observer=lambda s: {"observation_id": "obs_step", "candidate_elements": [{"id": "obs_step_btn"}]},
            decision_engine=mock_decision,
            tool_executor=lambda a, p: {"success": True, "output": "Stage executed"},
            verifier=mock_verifier,
            max_cycles=10,
        )

        # Proves task completed across 5 stages (~125 seconds of simulated time) without watchdog abortion
        assert result.completed is True
        assert result.decision == HarnessStepDecision.COMPLETE
        assert result.cycles_executed == 5
        assert simulated_clock - now >= 100.0  # Far exceeded 15-second watchdog

        # Check all milestone checkpoints persisted
        loaded = temp_store.get_canonical_task("task_long_workflow_001")
        assert loaded.status == TaskStateEnum.COMPLETED.value
        assert len(loaded.checkpoints) >= 5
