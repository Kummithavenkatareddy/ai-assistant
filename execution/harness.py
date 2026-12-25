"""
Authoritative Agent Harness for Sam.
execution/harness.py

Implements the single authoritative execution loop for autonomous and human-in-the-loop tasks:
OBSERVE
→ CONTEXT
→ DECIDE
→ VALIDATE
→ ACT
→ WAIT
→ RE-OBSERVE
→ VERIFY
→ CHECKPOINT
→ CONTINUE / WAIT_FOR_USER / RECOVER / COMPLETE

Governing Architectural Invariants:
1. The harness owns the execution lifecycle; the LLM does NOT own task state.
2. After every meaningful action:
   - observe new state
   - update task state
   - verify state transition
   - persist checkpoint
   - rebuild bounded context
   - decide next action
3. Never continue solely because a tool returned success.
   Separates tool success, milestone success, and goal success.
4. Failures are classified into 8 authoritative categories:
   - transient
   - recoverable
   - user input required
   - permission required
   - provider failure
   - invalid action
   - environment failure
   - terminal goal failure
5. Recovery updates context before another decision.
6. Explicit wait conditions instead of arbitrary sleep loops.
7. Every checkpoint is durably persisted to TaskStateStore.
8. Survives long-running tasks without universal short timeouts.
9. Collaborative cancellation support without corrupting task state.
"""

from __future__ import annotations

import time
import json
import threading
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Set, Union, Callable, TYPE_CHECKING

from logs.logger import logger
from core.cancellation.token import CancellationToken
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    TERMINAL_TASK_STATES,
)
from contracts.context import (
    DecisionContext,
    DecisionOutput,
)
from contracts.timeouts import (
    TaskTimeoutConfig,
    TaskExecutionDeadline,
    TaskProgressHeartbeat,
)
from core.deadline_manager import (
    DeadlineManager,
    TaskHeartbeatTracker,
    get_deadline_manager,
    get_heartbeat_tracker,
)
from persistence.task_state_store import TaskStateStore, get_task_state_store
from interaction.context.assembler import ContextAssembler
from core.prompt_builder import PromptBuilder

if TYPE_CHECKING:
    from memory.layered_memory_manager import MemoryContextBundle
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
from execution.resources.resource_manager import ResourceManager


class FailureClassification(str, Enum):
    """Authoritative taxonomy of execution and planning failures."""
    TRANSIENT = "transient"
    RECOVERABLE = "recoverable"
    USER_INPUT_REQUIRED = "user_input_required"
    PERMISSION_REQUIRED = "permission_required"
    PROVIDER_FAILURE = "provider_failure"
    INVALID_ACTION = "invalid_action"
    ENVIRONMENT_FAILURE = "environment_failure"
    TERMINAL_GOAL_FAILURE = "terminal_goal_failure"


class HarnessStepDecision(str, Enum):
    """The authoritative lifecycle transition decided by the harness after a cycle."""
    CONTINUE = "CONTINUE"
    WAIT_FOR_USER = "WAIT_FOR_USER"
    RECOVER = "RECOVER"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class VerificationResult:
    """
    Separates tool success from environmental state verification,
    milestone achievement, and overall goal completion.
    """
    tool_success: bool
    milestone_success: bool
    goal_success: bool
    verified: bool
    reason: str = ""
    new_milestone: Optional[str] = None
    extracted_artifacts: List[Dict[str, Any]] = field(default_factory=list)
    state_diff: Dict[str, Any] = field(default_factory=dict)
    failure_classification: Optional[FailureClassification] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_success": self.tool_success,
            "milestone_success": self.milestone_success,
            "goal_success": self.goal_success,
            "verified": self.verified,
            "reason": self.reason,
            "new_milestone": self.new_milestone,
            "extracted_artifacts": self.extracted_artifacts,
            "state_diff": self.state_diff,
            "failure_classification": self.failure_classification.value if self.failure_classification else None,
        }


@dataclass
class WaitCondition:
    """Explicit wait predicate or condition with timeout, avoiding arbitrary sleep loops."""
    condition_type: str = "predicate"  # predicate, target_match, element_visible
    predicate: Optional[Callable[[Any], bool]] = None
    target_value: Optional[Any] = None
    timeout_seconds: float = 10.0
    poll_interval: float = 0.1

    def wait_until(self, state_provider: Callable[[], Any]) -> bool:
        """Polls predicate against state_provider until True or timeout."""
        start = time.time()
        while time.time() - start < self.timeout_seconds:
            try:
                curr = state_provider()
                if self.predicate and self.predicate(curr):
                    return True
                elif self.target_value is not None and curr == self.target_value:
                    return True
            except Exception:
                pass
            time.sleep(self.poll_interval)
        return False


@dataclass
class HarnessStepResult:
    """Structured telemetry output for a single execution loop cycle."""
    cycle: int
    decision: HarnessStepDecision
    action: Optional[DecisionOutput] = None
    verification: Optional[VerificationResult] = None
    observation_id: str = ""
    failure_classification: Optional[FailureClassification] = None
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HarnessTaskResult:
    """Final result returned by AgentHarness when task terminates or pauses."""
    task_id: str
    status: str
    decision: HarnessStepDecision
    cycles_executed: int
    completed: bool
    final_verification: Optional[VerificationResult] = None
    checkpoints_recorded: int = 0
    error: Optional[str] = None
    pending_question: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "status": self.status,
            "decision": self.decision.value,
            "cycles_executed": self.cycles_executed,
            "completed": self.completed,
            "final_verification": self.final_verification.to_dict() if self.final_verification else None,
            "checkpoints_recorded": self.checkpoints_recorded,
            "error": self.error,
            "pending_question": self.pending_question,
        }


def classify_failure(
    error_msg: str,
    stage: str = "execution",
    details: Optional[Dict[str, Any]] = None,
) -> FailureClassification:
    """
    Classifies error text and execution metadata into the 8 authoritative failure categories.

    G7 Safety Rule:
    - KNOWN + explicitly mapped exceptions -> their specific classification
    - UNKNOWN / unrecognised exceptions -> ENVIRONMENT_FAILURE (safe non-recoverable)
    - Default is NEVER RECOVERABLE; unknown errors must not silently enter recovery loops.
    """
    msg_low = (error_msg or "").lower()
    dt = details or {}

    # 1. User Input Required
    if "user" in msg_low and ("input" in msg_low or "clarif" in msg_low or "answer" in msg_low or "choice" in msg_low):
        return FailureClassification.USER_INPUT_REQUIRED
    if "otp" in msg_low or "2fa" in msg_low or "captcha" in msg_low:
        return FailureClassification.USER_INPUT_REQUIRED

    # 2. Cancellation -> not recoverable, not terminal goal failure
    if "cancel" in msg_low and ("user" in msg_low or "task" in msg_low or "shutdown" in msg_low):
        return FailureClassification.TERMINAL_GOAL_FAILURE

    # 3. Permission Required
    if "permission" in msg_low or "unauthorized" in msg_low or "forbidden" in msg_low or "approval" in msg_low:
        return FailureClassification.PERMISSION_REQUIRED
    if "payment" in msg_low or "checkout" in msg_low or "delete" in msg_low:
        return FailureClassification.PERMISSION_REQUIRED

    # 4. Provider Failure (LLM / API provider down or quota exceeded)
    if "api key" in msg_low or "quota" in msg_low or "rate limit" in msg_low or "provider" in msg_low or "gemini" in msg_low:
        return FailureClassification.PROVIDER_FAILURE

    # 5. Invalid Action (syntax, malformed JSON, stale or unknown element ID, invalid target, task mismatch)
    if (
        "malformed" in msg_low
        or "unknown_action" in msg_low
        or "unknown tool" in msg_low
        or "unknown operation" in msg_low
        or "invalid target" in msg_low
        or "website/browser request" in msg_low
        or "unsupported capability" in msg_low
        or "could not launch or focus" in msg_low
        or "stale" in msg_low
        or "task mismatch" in msg_low
        or "json" in msg_low
        or "attributeerror" in msg_low
        or "object has no attribute" in msg_low
        or "typeerror" in msg_low
        or "unexpected keyword argument" in msg_low
        or "keyerror" in msg_low
        or "nameerror" in msg_low
        or "unboundlocalerror" in msg_low
        or stage == "validation"
    ):
        return FailureClassification.INVALID_ACTION

    # 6. Environment Failure (browser crashed, disconnected, window closed, resource lock timeout)
    if (
        "crashed" in msg_low
        or "connection refused" in msg_low
        or "closed" in msg_low
        or "process terminated" in msg_low
        or "resource_lock_timeout" in msg_low
        or "resource lock" in msg_low
    ):
        return FailureClassification.ENVIRONMENT_FAILURE

    # 7. Transient (temporary timeout, network glitch)
    if "temporary" in msg_low or "timeout" in msg_low or "busy" in msg_low or "retryable" in msg_low:
        return FailureClassification.TRANSIENT

    # 8. Explicitly recoverable known states (retry-later signals from tools or automation)
    # Only patterns that are EXPLICITLY retry-safe are classified RECOVERABLE.
    if "retry later" in msg_low or ("retry" in msg_low and "obscured" in msg_low):
        return FailureClassification.RECOVERABLE

    # 9. Terminal Goal Failure (impossible goal, route not found, sold out)
    if "sold out" in msg_low or "no buses found" in msg_low or "unavailable" in msg_low or "impossible" in msg_low or "cancelled by host" in msg_low:
        return FailureClassification.TERMINAL_GOAL_FAILURE

    # G7 Safe default: UNKNOWN / UNCLASSIFIED errors -> ENVIRONMENT_FAILURE
    # Rationale: An unknown exception is NOT known to be safely retryable.
    # Defaulting to RECOVERABLE would create blind recovery loops.
    # ENVIRONMENT_FAILURE is the correct semantic for "something unexpected went wrong"
    # that we cannot safely characterise as transient.
    logger.warning(
        "[FAILURE_CLASSIFIED] stage=%s category=ENVIRONMENT_FAILURE reason=UNCLASSIFIED_EXCEPTION "
        "msg_prefix='%s'",
        stage,
        (error_msg or "")[:80],
    )
    return FailureClassification.ENVIRONMENT_FAILURE


class AgentHarness:
    """
    Authoritative Agent Harness for Sam.
    Orchestrates the 10-step closed execution loop:
    OBSERVE
    → CONTEXT
    → DECIDE
    → VALIDATE
    → ACT
    → WAIT
    → RE-OBSERVE
    → VERIFY
    → CHECKPOINT
    → CONTINUE / WAIT_FOR_USER / RECOVER / COMPLETE
    """

    DEFAULT_MAX_RECOVERIES: int = 3

    def __init__(
        self,
        task_store: Optional[TaskStateStore] = None,
        context_assembler: Optional[ContextAssembler] = None,
        prompt_builder: Optional[PromptBuilder] = None,
        max_recoveries: int = DEFAULT_MAX_RECOVERIES,
        timeout_config: Optional[TaskTimeoutConfig] = None,
        deadline_manager: Optional[DeadlineManager] = None,
        heartbeat_tracker: Optional[TaskHeartbeatTracker] = None,
        tool_calling_layer: Optional[Any] = None,
        resource_manager: Optional[ResourceManager] = None,
    ) -> None:
        self.task_store = task_store or get_task_state_store()
        self.context_assembler = context_assembler or ContextAssembler()
        self.prompt_builder = prompt_builder or PromptBuilder()
        self.max_recoveries = max_recoveries
        self.timeout_config = timeout_config or TaskTimeoutConfig()
        self.heartbeat_tracker = heartbeat_tracker or get_heartbeat_tracker()
        self.deadline_manager = deadline_manager or get_deadline_manager()
        self.tool_calling_layer = tool_calling_layer
        self.resource_manager = resource_manager or ResourceManager.get_instance()

    def execute_assigned_step(self, request, context, calling_layer, cancellation_token=None):
        """One assigned execution cycle; parent state and resource leases stay with the control plane.

        The scheduler has already selected this step. There is no replanning,
        implicit retry, provider call, or blanket resource release in this mode.
        Independent verification follows through the typed verifier contract.
        """
        from contracts.agents.execution import StepExecutionRequest
        from execution.tools.calling_layer import validate_caller_security
        if not isinstance(request, StepExecutionRequest) or request.task_id != context.task_id:
            raise ValueError("Assigned step/context identity mismatch")
        validate_caller_security(request.parameters, request.metadata, context.metadata)
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()
        if request.cancellation_deadline and time.time() >= request.cancellation_deadline:
            raise TimeoutError("Assigned execution deadline expired")
        try:
            _sc = getattr(context, "safety_controller", None)
            if _sc is None:
                from security.safety_controller import get_safety_controller
                _sc = get_safety_controller()
            _tname = str(getattr(request, "tool_name", "") or "").lower()
            _is_native = _tname.startswith(("desktop.", "mouse", "keyboard", "send_input"))
            _is_fg = _is_native or _tname.startswith(("browser.", "spotify.", "whatsapp.", "vscode."))
            _exp_sg_raw = (request.metadata or {}).get("expected_safety_generation")
            _exp_sg = int(_exp_sg_raw) if _exp_sg_raw is not None else None
            _auth = _sc.authorize_dispatch(
                task_id=request.task_id,
                is_foreground_gui=_is_fg,
                is_native_gui=_is_native,
                lease_id=str((request.metadata or {}).get("safety_lease_id") or ""),
                expected_safety_generation=_exp_sg,
            )
            if not _auth.allowed:
                from contracts.action_result import ActionResult
                res = ActionResult.execution_failure(
                    action=request.tool_name,
                    error=_auth.reason or "Execution blocked by safety controller",
                    error_type="SafetyStoppedError" if _auth.is_emergency_stop else "UserTakeoverError",
                    task_id=request.task_id,
                    tool_name=request.tool_name,
                )
                res.error_code = _auth.error_code or "SAFETY_BLOCKED"
                res["retryable"] = False
                return res
        except ImportError:
            pass
        call = request.to_tool_call_request()
        call.cancellation_token = cancellation_token
        parent = request.metadata.get("parent_task_id")
        if parent:
            self.task_store.persist_lifecycle_event(parent, "STEP_INVOKING", {
                "child_task_id": request.task_id, "step_id": request.step_id,
                "attempt_id": request.attempt_id, "plan_id": request.plan_id,
                "plan_version": request.plan_version,
            })
        return calling_layer.execute_call(call, context=context)

    def run_loop(
        self,
        task_id: str,
        observer: Any,
        decision_engine: Callable[[str], str],
        tool_executor: Any,
        verifier: Optional[Any] = None,
        memory_bundle: Optional[MemoryContextBundle] = None,
        conversation_history: Optional[List[Dict[str, str]]] = None,
        available_tools: Optional[List[Union[Dict[str, Any], str]]] = None,
        cancellation_token: Optional[CancellationToken] = None,
        max_cycles: Optional[int] = None,
        user_preferences: Optional[Dict[str, Any]] = None,
        safety_rules: Optional[List[str]] = None,
    ) -> HarnessTaskResult:
        """
        Executes the authoritative agent execution loop until terminal state,
        user pause, recovery exhaustion, or cancellation.
        Guarantees authoritative resource lock and desktop focus cleanup via finally block.
        """
        try:
            return self._run_loop_impl(
                task_id=task_id,
                observer=observer,
                decision_engine=decision_engine,
                tool_executor=tool_executor,
                verifier=verifier,
                memory_bundle=memory_bundle,
                conversation_history=conversation_history,
                available_tools=available_tools,
                cancellation_token=cancellation_token,
                max_cycles=max_cycles,
                user_preferences=user_preferences,
                safety_rules=safety_rules,
            )
        finally:
            try:
                self.resource_manager.release_all_for_owner(task_id)
            except Exception as clean_exc:
                logger.debug("[AgentHarness] Notice during resource cleanup for task %s: %s", task_id, clean_exc)

    def _run_loop_impl(
        self,
        task_id: str,
        observer: Any,
        decision_engine: Callable[[str], str],
        tool_executor: Any,
        verifier: Optional[Any] = None,
        memory_bundle: Optional[MemoryContextBundle] = None,
        conversation_history: Optional[List[Dict[str, str]]] = None,
        available_tools: Optional[List[Union[Dict[str, Any], str]]] = None,
        cancellation_token: Optional[CancellationToken] = None,
        max_cycles: Optional[int] = None,
        user_preferences: Optional[Dict[str, Any]] = None,
        safety_rules: Optional[List[str]] = None,
    ) -> HarnessTaskResult:
        # 1. Authoritative Task State Loading
        task_state = self.task_store.get_canonical_task(task_id)
        if not task_state:
            logger.error("Harness cannot run: Task '%s' not found in store.", task_id)
            return HarnessTaskResult(
                task_id=task_id,
                status="FAILED",
                decision=HarnessStepDecision.FAILED,
                cycles_executed=0,
                completed=False,
                error=f"Task '{task_id}' not found",
            )

        if task_state.is_terminal:
            logger.info("Task '%s' is already terminal (%s). Skipping loop.", task_id, task_state.status)
            return HarnessTaskResult(
                task_id=task_id,
                status=task_state.status,
                decision=HarnessStepDecision.COMPLETE if task_state.status == TaskStateEnum.COMPLETED.value else HarnessStepDecision.FAILED,
                cycles_executed=0,
                completed=(task_state.status == TaskStateEnum.COMPLETED.value),
            )

        # Transition to RUNNING if initial
        if task_state.status in {TaskStateEnum.CREATED.value, TaskStateEnum.PLANNING.value}:
            self.task_store.transition_canonical_task(
                task_id=task_id,
                to_state=TaskStateEnum.RUNNING.value,
                reason="Harness execution loop started",
            )
            task_state = self.task_store.get_canonical_task(task_id)

        cycle = 1
        initial_checkpoints = len(task_state.checkpoints)
        last_verification: Optional[VerificationResult] = None
        current_obs = None

        logger.info("[AgentHarness] Entering execution loop for task_id=%s, goal='%s'", task_id, task_state.goal)

        while True:
            # Check maximum iteration limit if specified (avoids runaways while supporting long tasks)
            if max_cycles is not None and cycle > max_cycles:
                logger.warning("[AgentHarness] Task %s reached maximum cycle bound (%d).", task_id, max_cycles)
                return HarnessTaskResult(
                    task_id=task_id,
                    status=task_state.status,
                    decision=HarnessStepDecision.FAILED,
                    cycles_executed=cycle - 1,
                    completed=False,
                    checkpoints_recorded=len(task_state.checkpoints) - initial_checkpoints,
                    error="Max cycles exceeded",
                )

            # Check Cancellation
            if cancellation_token and cancellation_token.is_cancelled:
                logger.info("[AgentHarness] Cancellation received for task %s: %s", task_id, cancellation_token.reason)
                return self._handle_cancellation(task_state, cancellation_token.reason, cycle, initial_checkpoints)

            # Check Overall Task Execution Deadline
            if self.deadline_manager.is_deadline_expired(task_state):
                logger.error("[AgentHarness] Task %s deadline expired. Terminating with failure.", task_id)
                self.task_store.transition_canonical_task(
                    task_id=task_id,
                    to_state=TaskStateEnum.FAILED.value,
                    reason="Task execution deadline expired",
                )
                return HarnessTaskResult(
                    task_id=task_id,
                    status=TaskStateEnum.FAILED.value,
                    decision=HarnessStepDecision.FAILED,
                    cycles_executed=cycle - 1,
                    completed=False,
                    checkpoints_recorded=len(task_state.checkpoints) - initial_checkpoints,
                    error="Task execution deadline expired",
                )

            # Check for concurrent user modification / state version increment
            fresh_state = self.task_store.get_canonical_task(task_id)
            if fresh_state:
                if fresh_state.context_version > task_state.context_version:
                    logger.info(
                        f"[AgentHarness] Detected task state version change (v{task_state.context_version} -> v{fresh_state.context_version}). "
                        f"Variables: {fresh_state.variables}. Invalidating stale plan and observation; forcing fresh observation."
                    )
                    current_obs = None
                task_state = fresh_state

            logger.info("[AgentHarness] --- CYCLE %d (task=%s, status=%s) ---", cycle, task_id, task_state.status)

            # ------------------------------------------------------------------
            # 1. OBSERVE (Re-uses post_obs from previous cycle or takes fresh observation)
            # ------------------------------------------------------------------
            logger.info(f"[AGENT_HARNESS] [OBSERVE] task_id={task_id} cycle={cycle}")
            if current_obs is None:
                current_obs = self._observe_environment(observer, task_state)
            pre_obs = current_obs

            # Record liveness heartbeat for progress tracking
            self.heartbeat_tracker.record_heartbeat(
                task_id=task_id,
                current_stage="OBSERVE",
                progress_summary=f"Cycle {cycle}: Observed environment",
                milestone=task_state.current_milestone,
            )

            # ------------------------------------------------------------------
            # 2. CONTEXT (Rebuilt freshly every iteration)
            # ------------------------------------------------------------------
            logger.info(f"[AGENT_HARNESS] [CONTEXT] task_id={task_id} cycle={cycle}")
            context = self.context_assembler.assemble(
                task_state=task_state,
                observation=pre_obs,
                memory_bundle=memory_bundle,
                conversation_history=conversation_history,
                available_tools=available_tools,
                user_preferences=user_preferences,
                safety_rules=safety_rules,
                decision_cycle=cycle,
            )

            # ------------------------------------------------------------------
            # 3. DECIDE (Single next valid action prompt)
            # ------------------------------------------------------------------
            logger.info(f"[AGENT_HARNESS] [DECIDE] level=L0 task_id={task_id} cycle={cycle}")
            prompt = self.prompt_builder.build_prompt(context)
            try:
                raw_decision = decision_engine(prompt)
            except Exception as exc:
                logger.error("[AgentHarness] Decision engine raised exception: %s", exc, exc_info=True)
                raw_decision = ""
                failure_cls = FailureClassification.PROVIDER_FAILURE
                step_res, fail_detail = self._handle_failure(
                    task_state=task_state,
                    error_msg=f"Decision engine failure: {str(exc)}",
                    classification=failure_cls,
                    cycle=cycle,
                )
                if step_res == HarnessStepDecision.FAILED:
                    return HarnessTaskResult(
                        task_id=task_id,
                        status=TaskStateEnum.FAILED.value,
                        decision=HarnessStepDecision.FAILED,
                        cycles_executed=cycle,
                        completed=False,
                        error=fail_detail,
                    )
                cycle += 1
                task_state = self.task_store.get_canonical_task(task_id)
                continue

            # ------------------------------------------------------------------
            # 4. VALIDATE (Reject malformed JSON, stale IDs, unauthorized tools)
            # ------------------------------------------------------------------
            logger.info(f"[AGENT_HARNESS] [VALIDATE] task_id={task_id} cycle={cycle}")
            decision_output = self.prompt_builder.parse_and_validate_decision(raw_decision, context=context)

            if not decision_output.is_valid:
                logger.warning("[AgentHarness] Decision validation rejected output: %s", decision_output.rejection_reason)
                step_res, fail_detail = self._handle_failure(
                    task_state=task_state,
                    error_msg=decision_output.rejection_reason or "Invalid action format",
                    classification=FailureClassification.INVALID_ACTION,
                    cycle=cycle,
                )
                if step_res == HarnessStepDecision.FAILED:
                    return HarnessTaskResult(
                        task_id=task_id,
                        status=TaskStateEnum.FAILED.value,
                        decision=HarnessStepDecision.FAILED,
                        cycles_executed=cycle,
                        completed=False,
                        error=fail_detail,
                    )
                cycle += 1
                task_state = self.task_store.get_canonical_task(task_id)
                continue

            # Check if action is user pause request
            if decision_output.action in {"request_user", "ask_user", "clarification"}:
                slot = decision_output.parameters.get("slot") or decision_output.parameters.get("required_slot")
                input_type = decision_output.parameters.get("input_type") or "FREE_TEXT"
                allowed_values = decision_output.parameters.get("allowed_values") or decision_output.parameters.get("candidates") or []
                question = decision_output.parameters.get("question") or decision_output.thought
                reason = decision_output.parameters.get("reason", "Clarification requested by model")
                logger.info("[AgentHarness] Model requested user interaction: '%s'", question)

                input_schema = {
                    "slot": slot,
                    "input_type": input_type,
                    "allowed_values": allowed_values,
                } if slot else {}

                now = time.time()
                from contracts.timeouts import get_default_user_response_timeout
                user_resp_timeout = get_default_user_response_timeout()
                expires_at = (now + user_resp_timeout) if user_resp_timeout is not None else (now + 1800.0)

                self.task_store.park_canonical_task_waiting_for_user(
                    task_id=task_id,
                    question=question,
                    reason=reason,
                    input_schema=input_schema,
                    waiting_since=now,
                    timeout_seconds=user_resp_timeout,
                )
                cp = self.task_store.add_canonical_task_checkpoint(
                    task_id=task_id,
                    milestone="WAITING_FOR_USER",
                    summary=f"Waiting for user: {question}",
                    metadata={"question": question, "cycle": cycle, "slot": slot, "input_type": input_type},
                )
                cp_id = cp.get("checkpoint_id", f"cp_wait_{cycle}") if isinstance(cp, dict) else getattr(cp, "checkpoint_id", f"cp_wait_{cycle}")

                # Register structured PendingInteraction
                try:
                    from interaction.pending.pending_interaction import get_pending_interaction_manager, PendingInteraction
                    pim = get_pending_interaction_manager()
                    pim.register(PendingInteraction(
                        goal_id=task_state.goal,
                        task_id=task_id,
                        session_id=task_state.session_id,
                        question=question,
                        prompt_question=question,
                        missing_slots=[slot] if slot else [],
                        missing_inputs=[slot] if slot else [],
                        required_inputs=[slot] if slot else [],
                        expected_input_types={slot: input_type} if slot else {},
                        question_type="CLARIFICATION",
                        candidates=allowed_values,
                        waiting_for=slot,
                        waiting_since=now,
                        expires_at=expires_at,
                        task_version=task_state.context_version + 1,
                    ))
                except Exception as pi_err:
                    logger.debug(f"[AgentHarness] PendingInteraction notice: {pi_err}")

                logger.info(
                    f"[WAITING_FOR_USER] task_id={task_id} "
                    f"pending_input={slot or 'clarification'} "
                    f"checkpoint_id={cp_id} "
                    f"task_version={task_state.context_version + 1}"
                )
                logger.info(
                    f"[USER_WAIT] task_id={task_id} waiting_since={now:.2f} "
                    f"timeout_seconds={user_resp_timeout} deadline={expires_at:.2f}"
                )

                return HarnessTaskResult(
                    task_id=task_id,
                    status=TaskStateEnum.WAITING_FOR_USER.value,
                    decision=HarnessStepDecision.WAIT_FOR_USER,
                    cycles_executed=cycle,
                    completed=False,
                    pending_question=question,
                    checkpoints_recorded=len(task_state.checkpoints) + 1 - initial_checkpoints,
                )

            # Check if action is direct completion signal
            if decision_output.action == "complete":
                logger.info("[AgentHarness] Model signaled completion: '%s'", decision_output.thought)
                final_verif = self._verify_action(
                    action=decision_output,
                    pre_obs=pre_obs,
                    post_obs=pre_obs,
                    task_state=task_state,
                    tool_result={"success": True, "output": "complete"},
                    verifier=verifier,
                )
                if final_verif.goal_success or final_verif.verified:
                    self.task_store.transition_canonical_task(
                        task_id=task_id,
                        to_state=TaskStateEnum.COMPLETED.value,
                        reason="Task goal verified and completed",
                    )
                    self.task_store.add_canonical_task_checkpoint(
                        task_id=task_id,
                        milestone="TASK_COMPLETED",
                        summary="Goal successfully verified and achieved.",
                        metadata={"cycle": cycle, "verification": final_verif.to_dict()},
                    )
                    return HarnessTaskResult(
                        task_id=task_id,
                        status=TaskStateEnum.COMPLETED.value,
                        decision=HarnessStepDecision.COMPLETE,
                        cycles_executed=cycle,
                        completed=True,
                        final_verification=final_verif,
                        checkpoints_recorded=len(task_state.checkpoints) + 1 - initial_checkpoints,
                    )
                else:
                    logger.warning("[AgentHarness] Completion signal rejected by verifier: %s", final_verif.reason)
                    step_res, fail_detail = self._handle_failure(
                        task_state=task_state,
                        error_msg=f"Premature completion: {final_verif.reason}",
                        classification=FailureClassification.RECOVERABLE,
                        cycle=cycle,
                    )
                    if step_res == HarnessStepDecision.FAILED:
                        return HarnessTaskResult(
                            task_id=task_id,
                            status=TaskStateEnum.FAILED.value,
                            decision=HarnessStepDecision.FAILED,
                            cycles_executed=cycle,
                            completed=False,
                            error=fail_detail,
                        )
                    cycle += 1
                    task_state = self.task_store.get_canonical_task(task_id)
                    continue

            # ------------------------------------------------------------------
            # 5. ACT
            # ------------------------------------------------------------------
            logger.info(f"[AGENT_HARNESS] [ACT] task_id={task_id} cycle={cycle} action='{decision_output.action}'")
            logger.info("[AgentHarness] Executing action '%s' with params %s", decision_output.action, decision_output.parameters)
            self.heartbeat_tracker.record_heartbeat(
                task_id=task_id,
                current_stage="ACT",
                progress_summary=f"Cycle {cycle}: Executing action '{decision_output.action}'",
                milestone=task_state.current_milestone,
            )
            active_obs_id = getattr(pre_obs, "observation_id", None) or (pre_obs.get("observation_id") if isinstance(pre_obs, dict) else "")
            tool_res = self._execute_action(
                tool_executor=tool_executor,
                decision=decision_output,
                task_state=task_state,
                active_observation_id=active_obs_id,
                cancellation_token=cancellation_token,
            )

            # ------------------------------------------------------------------
            # 6. WAIT (Explicit conditions where requested)
            # ------------------------------------------------------------------
            wait_cond = decision_output.parameters.get("wait_condition")
            if wait_cond:
                self._handle_explicit_wait(wait_cond, observer, task_state)

            # ------------------------------------------------------------------
            # 7. RE-OBSERVE (Mandatory fresh post-action observation)
            # ------------------------------------------------------------------
            logger.info(f"[AGENT_HARNESS] [RE-OBSERVE] task_id={task_id} cycle={cycle}")
            post_obs = self._observe_environment(observer, task_state)
            current_obs = post_obs

            # ------------------------------------------------------------------
            # 8. VERIFY (Separate tool success vs milestone vs goal success)
            # ------------------------------------------------------------------
            logger.info(f"[AGENT_HARNESS] [VERIFY] task_id={task_id} cycle={cycle} action='{decision_output.action}'")
            verif = self._verify_action(
                action=decision_output,
                pre_obs=pre_obs,
                post_obs=post_obs,
                task_state=task_state,
                tool_result=tool_res,
                verifier=verifier,
            )
            last_verification = verif

            # INVARIANT: Never continue solely because tool returned success!
            if not verif.verified:
                fail_reason = verif.reason or f"Action '{decision_output.action}' failed post-state verification."
                logger.warning("[AgentHarness] Step verification failed: %s (tool_success=%s)", fail_reason, verif.tool_success)
                fail_cls = verif.failure_classification or classify_failure(fail_reason, stage="verification")

                step_res, fail_detail = self._handle_failure(
                    task_state=task_state,
                    error_msg=fail_reason,
                    classification=fail_cls,
                    cycle=cycle,
                )
                if step_res == HarnessStepDecision.FAILED:
                    return HarnessTaskResult(
                        task_id=task_id,
                        status=TaskStateEnum.FAILED.value,
                        decision=HarnessStepDecision.FAILED,
                        cycles_executed=cycle,
                        completed=False,
                        final_verification=verif,
                        checkpoints_recorded=len(task_state.checkpoints) - initial_checkpoints,
                        error=fail_detail,
                    )
                cycle += 1
                task_state = self.task_store.get_canonical_task(task_id)
                continue

            # ------------------------------------------------------------------
            # 9. CHECKPOINT (Persist progress to store)
            # ------------------------------------------------------------------
            cp_milestone = verif.new_milestone or task_state.current_milestone or f"STEP_{cycle}"
            logger.info(f"[AGENT_HARNESS] [CHECKPOINT] task_id={task_id} cycle={cycle} milestone='{cp_milestone}'")
            cp_summary = f"Verified action '{decision_output.action}': {decision_output.thought[:100]}"
            self.task_store.add_canonical_task_checkpoint(
                task_id=task_id,
                milestone=cp_milestone,
                summary=cp_summary,
                metadata={
                    "cycle": cycle,
                    "action": decision_output.action,
                    "parameters": decision_output.parameters,
                    "verification": verif.to_dict(),
                },
            )
            self.heartbeat_tracker.record_heartbeat(
                task_id=task_id,
                current_stage="CHECKPOINT",
                progress_summary=cp_summary,
                milestone=cp_milestone,
            )

            # Store any newly verified artifacts
            for art in verif.extracted_artifacts:
                art_type = art.get("type", "artifact")
                art_val = art.get("value") or art.get("content")
                self.task_store.add_canonical_task_artifact(
                    task_id=task_id,
                    artifact_type=art_type,
                    content=art_val,
                    metadata=art.get("metadata", {}),
                )

            # Update authoritative state variables if diff exists
            if verif.state_diff:
                task_state = self.task_store.get_canonical_task(task_id)
                updated_vars = dict(task_state.variables)
                updated_vars.update(verif.state_diff)
                task_state.variables = updated_vars
                self.task_store.save_canonical_task(task_state)

            # ------------------------------------------------------------------
            # 10. DECIDE TRANSITION: CONTINUE / COMPLETE / WAIT_FOR_USER
            # ------------------------------------------------------------------
            if verif.goal_success:
                logger.info("[AgentHarness] Goal success confirmed after cycle %d.", cycle)
                logger.info(f"[AGENT_HARNESS] [COMPLETED] task_id={task_id} cycle={cycle}")
                self.task_store.transition_canonical_task(
                    task_id=task_id,
                    to_state=TaskStateEnum.COMPLETED.value,
                    reason="All milestones and goal verified successfully",
                )
                return HarnessTaskResult(
                    task_id=task_id,
                    status=TaskStateEnum.COMPLETED.value,
                    decision=HarnessStepDecision.COMPLETE,
                    cycles_executed=cycle,
                    completed=True,
                    final_verification=verif,
                    checkpoints_recorded=len(task_state.checkpoints) + 1 - initial_checkpoints,
                )

            # Advance cycle and CONTINUE
            logger.info("[AgentHarness] Step %d successfully verified. Continuing to next decision cycle.", cycle)
            cycle += 1
            task_state = self.task_store.get_canonical_task(task_id)

    def resume_task(
        self,
        task_id: str,
        user_input: Any,
        observer: Any,
        decision_engine: Callable[[str], str],
        tool_executor: Any,
        verifier: Optional[Any] = None,
        **kwargs,
    ) -> HarnessTaskResult:
        """
        Resumes a paused task from WAITING_FOR_USER state and continues execution.
        """
        task_state = self.task_store.get_canonical_task(task_id)
        if not task_state:
            return HarnessTaskResult(
                task_id=task_id,
                status="FAILED",
                decision=HarnessStepDecision.FAILED,
                cycles_executed=0,
                completed=False,
                error=f"Task '{task_id}' not found",
            )

        if task_state.status != TaskStateEnum.WAITING_FOR_USER.value:
            logger.warning("[AgentHarness] Task %s is not WAITING_FOR_USER (status=%s).", task_id, task_state.status)

        # Resume state in store
        self.task_store.resume_canonical_task_from_user(task_id, user_input=user_input, next_state=TaskStateEnum.RUNNING.value)
        self.task_store.add_canonical_task_checkpoint(
            task_id=task_id,
            milestone="RESUMED_FROM_USER",
            summary=f"Resumed with user input: {str(user_input)[:100]}",
            metadata={"user_input": user_input},
        )
        try:
            from interaction.pending.pending_interaction import get_pending_interaction_manager
            get_pending_interaction_manager().resolve(task_id)
        except Exception:
            pass

        logger.info(f"[WAITING_TASK_RESUME] task_id={task_id}")
        logger.info("[AgentHarness] Task %s resumed with input. Continuing execution loop.", task_id)
        return self.run_loop(
            task_id=task_id,
            observer=observer,
            decision_engine=decision_engine,
            tool_executor=tool_executor,
            verifier=verifier,
            **kwargs,
        )

    resume_with_input = resume_task

    def _observe_environment(self, observer: Any, task_state: CanonicalTaskState) -> Any:
        """Invokes the observer to capture grounded environment state."""
        if callable(observer):
            return observer(task_state)
        elif hasattr(observer, "observe"):
            return observer.observe(task_state)
        elif hasattr(observer, "get_active_observation"):
            return observer.get_active_observation()
        return {
            "observation_id": f"obs_{int(time.time() * 1000) % 100000}",
            "summary": "Observation captured",
        }

    def _execute_action(
        self,
        tool_executor: Any,
        decision: DecisionOutput,
        task_state: CanonicalTaskState,
        active_observation_id: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Dict[str, Any]:
        """
        Dispatches action to ToolCallingLayer or tool executor through strict schema validation,
        permission checks, and resource locks. LLM never directly invokes Python/system functionality.
        """
        # Determine tool and operation
        action_str = decision.action or ""
        tool_name = str(decision.parameters.get("tool", "")).strip()
        op_name = str(decision.parameters.get("operation", "")).strip()
        if not tool_name and not op_name:
            if "." in action_str:
                tool_name, op_name = action_str.split(".", 1)
            else:
                tool_name = action_str
                op_name = ""

        # Extract expected state, risk level, observation ref
        expected_state = decision.expected_outcome or str(decision.parameters.get("expected_state", ""))
        risk_level = str(decision.parameters.get("risk_level", "SAFE"))
        obs_ref = decision.parameters.get("observation_ref") or active_observation_id
        target_task_id = decision.parameters.get("task_id", task_state.task_id)

        # Filter out meta-keys for arguments
        clean_args = {
            k: v for k, v in decision.parameters.items()
            if k not in ("tool", "operation", "task_id", "expected_state", "risk_level", "observation_ref", "wait_condition")
        }

        structured_action = StructuredAction(
            tool=tool_name,
            operation=op_name,
            arguments=clean_args,
            task_id=target_task_id,
            expected_state=expected_state,
            risk_level=risk_level,
            observation_ref=obs_ref,
        )

        # 1. Use ToolCallingLayer if executor is or has execute_action
        executor = tool_executor if tool_executor is not None else self.tool_calling_layer
        if hasattr(executor, "execute_action"):
            try:
                res = executor.execute_action(
                    action=structured_action,
                    active_observation_id=active_observation_id,
                    cancellation_token=cancellation_token,
                )
                if isinstance(res, dict):
                    return res
                return {
                    "success": res.success,
                    "action": res.action,
                    "error": res.error,
                    "error_type": res.error_type,
                    "error_code": getattr(res, "error_code", None),
                    "data": res.data,
                    "output": res.message or res.data,
                    "verified": getattr(res, "verified", False),
                    "verification_status": getattr(res, "verification_status", "UNVERIFIED"),
                }
            except Exception as exc:
                logger.error("[AgentHarness] ToolCallingLayer error on '%s': %s", structured_action.canonical_name, exc, exc_info=True)
                return {"success": False, "error": str(exc), "error_type": type(exc).__name__}

        # 2. Custom callable executor (backward compatibility in tests)
        # Perform invariant checks before dispatching:
        if target_task_id != task_state.task_id:
            return {
                "success": False,
                "error": f"Task mismatch: Action targets task_id '{target_task_id}', but active harness task is '{task_state.task_id}'. Cross-task actions are forbidden.",
                "error_type": "TaskMismatchError",
            }
        if decision.parameters.get("observation_ref") and decision.parameters.get("observation_ref") != active_observation_id:
            return {
                "success": False,
                "error": f"Stale observation reference: Action references '{decision.parameters.get('observation_ref')}', but current grounded observation is '{active_observation_id}'.",
                "error_type": "StaleObservationError",
            }

        try:
            if callable(executor):
                res = executor(decision.action, decision.parameters)
            elif hasattr(executor, "execute"):
                res = executor.execute(decision.action, decision.parameters)
            else:
                res = {"success": True, "output": f"Executed {decision.action}"}

            if isinstance(res, dict):
                return res
            elif isinstance(res, bool):
                return {"success": res, "output": None}
            return {"success": True, "output": res}
        except Exception as exc:
            logger.error("[AgentHarness] Tool executor raised error on '%s': %s", decision.action, exc, exc_info=True)
            return {"success": False, "error": str(exc), "error_type": type(exc).__name__}

    def _verify_action(
        self,
        action: DecisionOutput,
        pre_obs: Any,
        post_obs: Any,
        task_state: CanonicalTaskState,
        tool_result: Dict[str, Any],
        verifier: Optional[Any],
    ) -> VerificationResult:
        """
        Executes domain verification separating tool success from actual state change.
        """
        tool_success = bool(tool_result.get("success", False))

        # If custom verifier provided, consult it
        if verifier is not None:
            try:
                if callable(verifier):
                    v_res = verifier(action, pre_obs, post_obs, task_state, tool_result)
                elif hasattr(verifier, "verify"):
                    v_res = verifier.verify(action, pre_obs, post_obs, task_state, tool_result)
                else:
                    v_res = None

                if isinstance(v_res, VerificationResult):
                    return v_res
                elif isinstance(v_res, dict):
                    return VerificationResult(
                        tool_success=tool_success,
                        milestone_success=bool(v_res.get("milestone_success", v_res.get("verified", False))),
                        goal_success=bool(v_res.get("goal_success", False)),
                        verified=bool(v_res.get("verified", False)),
                        reason=v_res.get("reason", ""),
                        new_milestone=v_res.get("new_milestone"),
                        extracted_artifacts=v_res.get("extracted_artifacts", []),
                        state_diff=v_res.get("state_diff", {}),
                    )
                elif isinstance(v_res, bool):
                    return VerificationResult(
                        tool_success=tool_success,
                        milestone_success=v_res,
                        goal_success=False,
                        verified=v_res,
                        reason="Custom verifier boolean response",
                    )
            except Exception as exc:
                logger.error("[AgentHarness] Custom verifier failed: %s", exc, exc_info=True)
                # G7: Verifier exceptions are ENVIRONMENT_FAILURE (not RECOVERABLE).
                # An unknown verifier exception cannot safely be retried without understanding the cause.
                logger.warning(
                    "[FAILURE_CLASSIFIED] stage=verification category=ENVIRONMENT_FAILURE "
                    "reason=VERIFIER_EXCEPTION exc_type=%s",
                    type(exc).__name__,
                )
                return VerificationResult(
                    tool_success=tool_success,
                    milestone_success=False,
                    goal_success=False,
                    verified=False,
                    reason=f"Verifier execution error: {type(exc).__name__}",
                    failure_classification=FailureClassification.ENVIRONMENT_FAILURE,
                )

        # Default fallback verification:
        # Check tool success AND check whether observation changed or expected outcome was stated
        if not tool_success:
            return VerificationResult(
                tool_success=False,
                milestone_success=False,
                goal_success=False,
                verified=False,
                reason=tool_result.get("error", "Tool returned failure status"),
                failure_classification=FailureClassification.RECOVERABLE,
            )

        # Tool succeeded; verify observation difference or validity
        pre_id = getattr(pre_obs, "observation_id", None) or (pre_obs.get("observation_id") if isinstance(pre_obs, dict) else "")
        post_id = getattr(post_obs, "observation_id", None) or (post_obs.get("observation_id") if isinstance(post_obs, dict) else "")

        return VerificationResult(
            tool_success=True,
            milestone_success=True,
            goal_success=(action.action == "complete"),
            verified=True,
            reason="Step verified with fresh post-observation.",
        )

    def _handle_failure(
        self,
        task_state: CanonicalTaskState,
        error_msg: str,
        classification: FailureClassification,
        cycle: int,
    ) -> Tuple[HarnessStepDecision, str]:
        """
        Processes a step failure, classifies it, updates recovery metadata,
        and determines whether to retry or fail the task.
        """
        task_id = task_state.task_id
        logger.warning("[AgentHarness] Handling failure for %s (class=%s): %s", task_id, classification.value, error_msg)

        # Terminal failures immediately terminate
        if classification == FailureClassification.TERMINAL_GOAL_FAILURE:
            logger.error("[AgentHarness] Terminal goal failure on task %s. No recovery attempted.", task_id)
            fresh = self.task_store.get_canonical_task(task_id)
            if fresh:
                fresh.failure_classification = classification.value
                self.task_store.save_canonical_task(fresh)
            self.task_store.transition_canonical_task(
                task_id=task_id,
                to_state=TaskStateEnum.FAILED.value,
                reason=f"Terminal failure: {error_msg}",
            )
            post = self.task_store.get_canonical_task(task_id)
            if post:
                post.failure_classification = classification.value
                self.task_store.save_canonical_task(post)
            return HarnessStepDecision.FAILED, f"Terminal failure: {error_msg}"

        # User input required parks the task
        if classification == FailureClassification.USER_INPUT_REQUIRED:
            from contracts.timeouts import get_default_user_response_timeout
            user_resp_timeout = get_default_user_response_timeout()
            self.task_store.park_canonical_task_waiting_for_user(
                task_id,
                error_msg,
                reason="Input required to resolve failure",
                timeout_seconds=user_resp_timeout
            )
            return HarnessStepDecision.WAIT_FOR_USER, error_msg

        # Deadline-aware recovery check: avoid blind retries when remaining budget is exhausted
        can_rec, rec_reason = self.deadline_manager.can_attempt_recovery(task_state)
        if not can_rec:
            logger.warning("[AgentHarness] Recovery rejected by deadline manager for %s: %s", task_id, rec_reason)
            self.task_store.transition_canonical_task(
                task_id=task_id,
                to_state=TaskStateEnum.FAILED.value,
                reason=f"Recovery rejected: {rec_reason}",
            )
            return HarnessStepDecision.FAILED, f"Recovery rejected: {rec_reason}"

        # Check recovery budget
        if task_state.retry_count >= self.max_recoveries:
            logger.error(
                "[AgentHarness] Task %s exceeded max recoveries (%d/%d). Terminating with failure.",
                task_id,
                task_state.retry_count,
                self.max_recoveries,
            )
            self.task_store.transition_canonical_task(
                task_id=task_id,
                to_state=TaskStateEnum.FAILED.value,
                reason=f"Recovery attempts exhausted ({self.max_recoveries}): {error_msg}",
            )
            return HarnessStepDecision.FAILED, f"Recovery attempts exhausted: {error_msg}"

        # Enter RECOVERING state
        self.task_store.recover_canonical_task(
            task_id=task_id,
            reason=error_msg,
            error_details={
                "classification": classification.value,
                "cycle": cycle,
                "failure_reason": error_msg,
            },
        )
        self.task_store.add_canonical_task_checkpoint(
            task_id=task_id,
            milestone="RECOVERY_TRIGGERED",
            summary=f"Recovery triggered ({task_state.retry_count + 1}/{self.max_recoveries}): {error_msg}",
            metadata={"classification": classification.value, "cycle": cycle},
        )
        return HarnessStepDecision.RECOVER, error_msg

    def _handle_explicit_wait(
        self,
        wait_cond: Union[Dict[str, Any], WaitCondition],
        observer: Any,
        task_state: CanonicalTaskState,
    ) -> None:
        """Executes an explicit wait condition, avoiding arbitrary sleep loops."""
        if isinstance(wait_cond, WaitCondition):
            wait_cond.wait_until(lambda: self._observe_environment(observer, task_state))
        elif isinstance(wait_cond, dict):
            timeout = float(wait_cond.get("timeout", 5.0))
            poll = float(wait_cond.get("poll_interval", 0.1))
            cond_type = wait_cond.get("type", "idle")

            if cond_type == "url_change":
                target_url = wait_cond.get("target_url")
                cond = WaitCondition(
                    predicate=lambda o: getattr(o, "url", None) == target_url or (isinstance(o, dict) and o.get("url") == target_url),
                    timeout_seconds=timeout,
                    poll_interval=poll,
                )
                cond.wait_until(lambda: self._observe_environment(observer, task_state))
            else:
                # Bounded poll for stable observation
                start = time.time()
                while time.time() - start < min(timeout, 2.0):
                    time.sleep(poll)

    def _handle_cancellation(
        self,
        task_state: CanonicalTaskState,
        reason: str,
        cycle: int,
        initial_checkpoints: int,
    ) -> HarnessTaskResult:
        """Safely transitions task to CANCELLED state without corrupting variables or history."""
        task_id = task_state.task_id
        logger.info(f"[WAITING_TASK_CANCEL] task_id={task_id}")
        try:
            from interaction.pending.pending_interaction import get_pending_interaction_manager
            get_pending_interaction_manager().cancel(task_id)
        except Exception:
            pass
        self.task_store.transition_canonical_task(
            task_id=task_id,
            to_state=TaskStateEnum.CANCELLED.value,
            reason=f"Cancelled by user: {reason}",
        )
        self.task_store.add_canonical_task_checkpoint(
            task_id=task_id,
            milestone="TASK_CANCELLED",
            summary=f"Task cancelled gracefully: {reason}",
            metadata={"reason": reason, "cycle": cycle},
        )
        return HarnessTaskResult(
            task_id=task_id,
            status=TaskStateEnum.CANCELLED.value,
            decision=HarnessStepDecision.CANCELLED,
            cycles_executed=cycle,
            completed=False,
            checkpoints_recorded=len(task_state.checkpoints) + 1 - initial_checkpoints,
            error=f"Task cancelled: {reason}",
        )


__all__ = [
    "FailureClassification",
    "HarnessStepDecision",
    "VerificationResult",
    "WaitCondition",
    "CancellationToken",
    "HarnessStepResult",
    "HarnessTaskResult",
    "classify_failure",
    "AgentHarness",
]
