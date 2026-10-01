"""
Central Authoritative Orchestrator for Sam.

Provides the single authoritative orchestration layer responsible for deciding
what should happen with every normalized user input:
- CONTINUE_TASK: Input fills missing slots / clarifies an active pending task.
- NEW_TASK: Input starts a fresh deterministic command or scheduled goal.
- INTERRUPT_TASK: User requested an immediate speech or execution abort.
- CANCEL_TASK: User explicitly cancelled an active pending task.
- CONVERSATION: Input is a conversational dialogue query.
- CLARIFICATION_REQUIRED: Input is ambiguous and requires downstream clarification.
- NO_ACTION: Empty or discarded input.

The Orchestrator does NOT execute actions directly. It decides WHAT SHOULD HAPPEN
and delegates execution cleanly to subordinate delegates (SamHarness, TaskScheduler, ExecutiveAgent).

TASK OWNERSHIP INVARIANT:
An active or pending task NEVER automatically captures the next user input.
The Orchestrator deterministically evaluates:
1. Cancellation / stop handling
2. Task ownership evaluation (Does this input belong to the currently active task?)
3. If owned -> continuation (only then perform slot filling)
4. If not owned -> new task routing
"""

from __future__ import annotations

import re
import time
import uuid
import threading
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Tuple

from logs.logger import logger
from core.events import emit_event
from core.fast_router import fast_classify_intent, normalize_addressing
from core.task_context import TaskContext
from core.workflow_state_machine import (
    BaseWorkflowStateMachine,
    WhatsAppWorkflowStateMachine,
    SpotifyWorkflowStateMachine,
    BrowserSearchWorkflowStateMachine,
    WorkflowType,
    InvalidWorkflowTransitionError,
)


class OrchestrationDecisionType(str, Enum):
    NEW_TASK = "NEW_TASK"
    CONTINUE_TASK = "CONTINUE_TASK"
    INTERRUPT_TASK = "INTERRUPT_TASK"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    CONVERSATION = "CONVERSATION"
    CANCEL_TASK = "CANCEL_TASK"
    NO_ACTION = "NO_ACTION"


class ExecutionRoute(str, Enum):
    """
    Authoritative routing categories for execution delegation.
    Guarantees that exactly one component handles execution.
    """
    DETERMINISTIC_COMMAND = "DETERMINISTIC_COMMAND"
    APPLICATION_ACTION = "APPLICATION_ACTION"
    COMPLEX_TASK = "COMPLEX_TASK"
    WORKFLOW = "WORKFLOW"
    CONVERSATION = "CONVERSATION"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    TASK_CONTROL = "TASK_CONTROL"
    UNSUPPORTED = "UNSUPPORTED"


class ExecutionMode(str, Enum):
    """
    Execution strategy decided authoritatively by the Orchestrator:
    - DIRECT: Single-step deterministic execution without a planning phase (goal -> execute -> verify -> complete)
    - PLANNED: Multi-step workflow / plan requiring step sequencing (goal -> plan -> steps -> execute -> verify -> complete)
    - CONVERSATIONAL: Dialogue / conversational response via ConversationManager
    - CONTROL: Task cancellation / speech interruption
    """
    DIRECT = "DIRECT"
    PLANNED = "PLANNED"
    CONVERSATIONAL = "CONVERSATIONAL"
    CONTROL = "CONTROL"


class ActionVerificationStatus(str, Enum):
    """Execution and verification outcome status recognized by the Orchestrator."""
    ACTION_ACCEPTED = "ACTION_ACCEPTED"
    ACTION_EXECUTED = "ACTION_EXECUTED"
    ACTION_VERIFIED = "ACTION_VERIFIED"
    ACTION_FAILED = "ACTION_FAILED"
    ACTION_TIMED_OUT = "ACTION_TIMED_OUT"
    ACTION_NEEDS_RETRY = "ACTION_NEEDS_RETRY"
    ACTION_NEEDS_USER = "ACTION_NEEDS_USER"
    ACTION_UNSUPPORTED = "ACTION_UNSUPPORTED"


class RecoveryDecisionType(str, Enum):
    """Deterministic recovery decision emitted by the Orchestrator after action evaluation."""
    SUCCESS = "SUCCESS"
    TRANSIENT_FAILURE = "TRANSIENT_FAILURE"
    VERIFICATION_FAILURE = "VERIFICATION_FAILURE"
    USER_REQUIRED = "USER_REQUIRED"
    UNSUPPORTED = "UNSUPPORTED"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"


@dataclass
class ActionResultEvaluation:
    """Evaluation of an action execution & verification outcome."""
    status: ActionVerificationStatus
    recovery_decision: RecoveryDecisionType
    can_proceed: bool
    reason: str = ""
    retry_allowed: bool = False
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value if hasattr(self.status, "value") else str(self.status),
            "recovery_decision": self.recovery_decision.value if hasattr(self.recovery_decision, "value") else str(self.recovery_decision),
            "can_proceed": self.can_proceed,
            "reason": self.reason,
            "retry_allowed": self.retry_allowed,
            "details": self.details,
        }


@dataclass
class OrchestrationDecision:
    """Authoritative decision emitted by the central Orchestrator."""
    decision_type: OrchestrationDecisionType
    command: str
    source: str = "TEXT"
    request_id: str = ""
    target_goal_id: Optional[str] = None
    target_task_id: Optional[str] = None
    filled_slots: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    intent_type: str = "UNKNOWN"
    classification: str = "ACTION"  # ACTION | CHAT | COMPLEX
    execution_route: ExecutionRoute = ExecutionRoute.DETERMINISTIC_COMMAND
    execution_mode: ExecutionMode = ExecutionMode.DIRECT
    delegate: str = "SamHarness"  # SamHarness | ActionExecutor | TaskScheduler | ExecutiveAgent | ConversationManager | SystemControl | PendingInteractionManager
    plan: List[Dict[str, Any]] = field(default_factory=list)
    deterministic_response: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision_type": self.decision_type.value,
            "command": self.command,
            "source": self.source,
            "request_id": self.request_id,
            "target_goal_id": self.target_goal_id,
            "target_task_id": self.target_task_id,
            "filled_slots": self.filled_slots,
            "reason": self.reason,
            "intent_type": self.intent_type,
            "classification": self.classification,
            "execution_route": self.execution_route.value if hasattr(self.execution_route, "value") else str(self.execution_route),
            "execution_mode": self.execution_mode.value if hasattr(self.execution_mode, "value") else str(self.execution_mode),
            "delegate": self.delegate,
            "plan": self.plan,
            "deterministic_response": self.deterministic_response,
            "metadata": self.metadata,
        }




def is_valid_contact_name(text: str) -> bool:
    """
    Validates whether an input string is a plausible person or entity contact name.
    Rejects strings containing command verbs, conversational phrases, or non-name structures.
    """
    if not text:
        return False
    clean = text.strip().strip("\"'").rstrip(".!?")
    if not clean:
        return False
    words = clean.split()
    # Contact names are typically 1 to 4 words (e.g., "Rahul", "Suhas Naik", "Mom", "Dr. John")
    if len(words) > 4:
        return False
    action_verbs = {
        "open", "launch", "start", "play", "search", "close", "browse", "run",
        "switch", "calculate", "show", "create", "delete", "give", "make", "find",
        "set", "get", "turn", "read", "write", "check", "listen", "volume", "mute",
        "lock", "shut", "quit", "exit", "help", "what", "where", "how", "why", "when"
    }
    lower_words = [w.lower().rstrip(".,!?") for w in words]
    if any(w in action_verbs for w in lower_words):
        return False
    lower_full = clean.lower()
    conversational_phrases = {
        "i don't know", "never mind", "good one", "round out", "what's up",
        "how are you", "nothing", "nothing much", "yes please", "no thanks"
    }
    if lower_full in conversational_phrases:
        return False
    # Only allow characters valid in person names
    if not re.match(r"^[A-Za-z0-9\.\'\-\s]+$", clean):
        return False
    return True


class Orchestrator:
    """
    Central Authoritative Orchestrator.
    Single decision point for all normalized user inputs and task ownership.
    """

    def __init__(self, scheduler=None, harness=None, pending_manager=None) -> None:
        self._scheduler = scheduler
        self._harness = harness
        self._pending_manager = pending_manager
        self._retryable_task: Optional[Dict[str, Any]] = None
        self._retry_lock = threading.Lock()

    def plan_task_graph(
        self,
        command: str,
        session_id: str = "default_session",
        request_id: Optional[str] = None,
    ) -> Any:
        """
        Creates, validates, and returns an authoritative TaskGraphContract.
        Uses fast deterministic construction for single known commands, or
        the LLM TaskGraphPlanner for complex / multi-intent requests.
        """
        from contracts.task_graph import TaskGraphContract
        from core.task_graph.validator import TaskGraphValidator
        from core.planner.task_graph_planner import get_task_graph_planner

        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        clean_text = command.strip()

        planner = get_task_graph_planner()

        fast_res = fast_classify_intent(clean_text)
        intent = fast_res.get("intent_type", "")
        is_multiline = "\n" in clean_text
        lines = [l.strip() for l in clean_text.splitlines() if l.strip()]

        is_deterministic = (
            planner.is_fast_deterministic(clean_text)
            or intent in (
                "open_app", "spotify_play", "spotify_compound_play", "spotify_search",
                "spotify_next", "spotify_prev", "spotify_pause", "spotify_resume",
                "system_action", "browser_open", "whatsapp_send", "whatsapp_search"
            )
        )

        if not is_multiline and len(lines) <= 1 and is_deterministic:
            logger.info(f"[Orchestrator] Direct TaskGraph path selected for deterministic command: '{clean_text}'")
            graph = planner.create_direct_graph(clean_text, session_id=session_id)
        else:
            logger.info(f"[Orchestrator] LLM TaskGraphPlanner path selected for: '{clean_text[:60]}...'")
            graph = planner.plan(clean_text, session_id=session_id)

        # Strict validation
        TaskGraphValidator.validate(graph)
        emit_event("PLAN_CREATED", {"goal_id": graph.goal_id, "tasks_count": len(graph.tasks), "request_id": req_id})
        emit_event("PLAN_VALIDATED", {"goal_id": graph.goal_id, "tasks_count": len(graph.tasks), "request_id": req_id})
        return graph

    def execute_task_graph(
        self,
        graph_or_command: Any,
        session_id: str = "default_session",
        request_id: Optional[str] = None,
        timeout: float = 60.0,
    ) -> Dict[str, Any]:
        """
        Authoritatively plans, schedules, executes, and aggregates a TaskGraph.
        Enforces MAX_ACTIVE_AGENTS=3, resource locks, dependency unlocks, and result aggregation.
        """
        from core.task_graph.validator import TaskGraphValidator
        from orchestration.aggregator import TaskResultAggregator

        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        t0 = time.time()

        if isinstance(graph_or_command, str):
            graph = self.plan_task_graph(graph_or_command, session_id=session_id, request_id=req_id)
        else:
            graph = graph_or_command
            TaskGraphValidator.validate(graph)

        sched = self._scheduler
        if sched is None:
            from core.task_scheduler import get_task_scheduler
            sched = get_task_scheduler()
            self._scheduler = sched

        engine = sched.schedule_graph(graph)
        raw_results = sched.wait_for_graph(engine, timeout=timeout)

        # Aggregate results across all branches
        aggregator = TaskResultAggregator()
        aggregated = aggregator.aggregate(engine, raw_results)

        # Emit goal completion event
        goal_status = aggregated.get("status", "COMPLETED")
        if goal_status == "COMPLETED":
            emit_event("GOAL_COMPLETED", {"goal_id": graph.goal_id, "request_id": req_id, "duration": time.time() - t0})
        elif goal_status == "PARTIAL":
            emit_event("GOAL_PARTIAL", {"goal_id": graph.goal_id, "request_id": req_id, "duration": time.time() - t0})
        else:
            emit_event("GOAL_FAILED", {"goal_id": graph.goal_id, "request_id": req_id, "duration": time.time() - t0})

        sam_resp = aggregated.get("response_text", "")
        if sam_resp:
            logger.info(f"[Orchestrator] SAM_RESPONSE: {sam_resp}")
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", sam_resp)
            except Exception:
                pass
            try:
                from core.event_bus import get_event_bus
                get_event_bus().publish("assistant_response", {"role": "sam", "content": sam_resp})
            except Exception:
                pass

        return aggregated

    def get_agents_panel_state(self) -> Dict[str, Any]:
        """
        Exposes TaskGraph and AgentPool state for UI Agents Panel (Requirement 26).
        Differentiates System Roles from Actual Worker Agents (Agent-01..Agent-03).
        """
        from core.agent_pool import get_agent_pool
        pool = get_agent_pool()
        workers = pool.get_all_agents()

        sched = self._scheduler
        if sched is None:
            from core.task_scheduler import get_task_scheduler
            sched = get_task_scheduler()

        active_tasks = sched.get_active_tasks() if sched else []

        return {
            "system_roles": [
                {"role": "Coordinator", "status": "ACTIVE", "description": "Global routing, intent classification & session arbitration"},
                {"role": "Planner", "status": "ACTIVE", "description": "DAG task graph planning & schema validation"},
                {"role": "Executor", "status": "ACTIVE", "description": "Resource-safe subordinate tool execution via AgentPool"},
                {"role": "Verifier", "status": "ACTIVE", "description": "Execution-level postcondition verification"},
            ],
            "actual_agent_pool": [
                {
                    "agent_id": w.agent_id,
                    "task_id": w.current_task_id,
                    "state": w.state.value if hasattr(w.state, "value") else str(w.state),
                    "current_operation": w.current_action,
                    "resources": [r[0] for r in w.held_resources],
                    "llm_usage": w.llm_in_use,
                    "started_at": w.assigned_at,
                    "queue_position": 0 if w.is_active() else None,
                }
                for w in workers
            ],
            "max_active_agents": pool.max_active_agents,
            "active_tasks_count": len(active_tasks),
            "queued_tasks": [
                {
                    "task_id": t.task_id,
                    "command": t.command,
                    "status": t.status.value if hasattr(t.status, "value") else str(t.status),
                    "priority": t.priority.value if hasattr(t.priority, "value") else str(t.priority),
                    "required_resources": t.required_resources,
                }
                for t in active_tasks
            ],
        }

    def record_retryable_task(
        self,
        task_id: str,
        goal_id: Optional[str] = None,
        action: Any = None,
        command: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        plan: Optional[List[Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Records a failed retryable task for deterministic single-invocation retry."""
        with self._retry_lock:
            self._retryable_task = {
                "task_id": task_id,
                "goal_id": goal_id or task_id,
                "action": action or "unknown",
                "command": command or "",
                "details": details or {},
                "plan": plan or [],
                "metadata": metadata or {},
                "created_at": time.time(),
                "retried": False,
            }
            logger.info(f"[Orchestrator] Recorded retryable task: id={task_id} goal_id={goal_id} action={action}")

    def get_retryable_task(self) -> Optional[Dict[str, Any]]:
        """Returns the active retryable task if unexpired and not already retried."""
        with self._retry_lock:
            if not self._retryable_task:
                return None
            if self._retryable_task.get("retried"):
                return None
            if time.time() - self._retryable_task.get("created_at", 0) > 300.0:
                self._retryable_task = None
                return None
            return dict(self._retryable_task)

    def mark_retryable_task_retried(self) -> None:
        """Marks the active retryable task as retried to prevent duplicate retries."""
        with self._retry_lock:
            if self._retryable_task:
                self._retryable_task["retried"] = True

    def clear_retryable_task(self) -> None:
        """Clears active retryable task state."""
        with self._retry_lock:
            self._retryable_task = None

    def _get_harness(self):
        if self._harness is None:
            from core.harness import get_harness
            self._harness = get_harness()
        return self._harness

    def _get_pending_manager(self):
        from core.pending_interaction import get_pending_interaction_manager
        return get_pending_interaction_manager()

    # ------------------------------------------------------------------
    # Persistent Task Context Management & Inspection
    # ------------------------------------------------------------------
    def get_active_task_context(self, session_id: Optional[str] = None) -> Optional[TaskContext]:
        """
        Authoritatively inspects and returns the active TaskContext.
        Ensures no stale ownership or orphaned pending interactions exist.
        """
        pim = self._get_pending_manager()
        active_pending = pim.get_active()
        if not active_pending:
            return None

        # Filter by session_id if specified
        if session_id and getattr(active_pending, "session_id", None) and active_pending.session_id != session_id:
            return None

        task_ctx = TaskContext.from_pending_interaction(active_pending)
        if not task_ctx.is_valid:
            logger.info(f"[Orchestrator] Active task context {task_ctx.task_id} is invalid or expired. Releasing ownership.")
            pim.clear()
            return None

        return task_ctx

    def inspect_active_task(
        self,
        task_context: Optional[TaskContext] = None,
        session_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Authoritatively inspects the active task context and answers the 8 core orchestration questions:
        1. What task is active?
        2. What is it waiting for?
        3. Does this input belong to it? (delegates to evaluate_task_ownership)
        4. What execution route should continue?
        5. Is the task still valid?
        6. Can it be resumed?
        7. Has ownership expired?
        8. Should a new task supersede it? (delegates to should_supersede)
        """
        ctx = task_context or self.get_active_task_context(session_id=session_id)
        if ctx is None:
            return {
                "active_task_id": None,
                "task_type": None,
                "current_state": "NONE",
                "waiting_for": None,
                "is_valid": False,
                "can_resume": False,
                "has_ownership_expired": False,
                "execution_route": None,
                "execution_mode": None,
                "missing_slots": [],
                "required_slots": [],
                "session_id": session_id or "default_session",
            }

        return {
            "active_task_id": ctx.task_id or ctx.goal_id,
            "goal_id": ctx.goal_id,
            "task_type": ctx.task_type or ctx.action,
            "current_state": ctx.current_state,
            "waiting_for": ctx.waiting_for or (ctx.missing_slots[0] if ctx.missing_slots else None),
            "is_valid": ctx.is_valid,
            "can_resume": ctx.can_resume,
            "has_ownership_expired": ctx.is_expired,
            "execution_route": ctx.execution_route or ExecutionRoute.WORKFLOW.value,
            "execution_mode": ctx.execution_mode or ExecutionMode.PLANNED.value,
            "missing_slots": list(ctx.missing_slots),
            "required_slots": list(ctx.required_slots),
            "session_id": ctx.session_id,
            "created_at": ctx.created_at,
            "last_activity": ctx.last_activity,
            "expires_at": ctx.expires_at,
        }

    def should_supersede(
        self,
        new_input: str,
        task_context: Optional[TaskContext] = None,
        fast_res: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str]:
        """
        Evaluates whether an incoming user input should supersede or bypass the active task context.
        Returns:
            (should_supersede: bool, reason: str)
        """
        ctx = task_context or self.get_active_task_context()
        if ctx is None or not ctx.is_valid:
            return True, "NO_VALID_ACTIVE_TASK"

        clean = (new_input or "").strip()
        lower = clean.lower().rstrip(".!?")

        if lower in ("cancel", "abort", "never mind", "stop", "forget it", "quit", "exit"):
            return True, "USER_CANCELLATION"

        is_cmd, cmd_reason, _ = self.is_new_command(clean, fast_res=fast_res)
        if is_cmd:
            return True, f"NEW_COMMAND_{cmd_reason}"

        # If it belongs as a continuation slot, do NOT supersede
        belongs, _, match_reason = self.evaluate_task_ownership(clean, ctx)
        if belongs:
            return False, f"VALID_CONTINUATION_{match_reason}"

        return True, "UNRELATED_INPUT"

    def serialize_task_context(self, task_context: TaskContext) -> Dict[str, Any]:
        """Serializes a TaskContext to a dict for persistence / recovery."""
        return task_context.to_dict()

    def deserialize_task_context(self, data: Dict[str, Any]) -> TaskContext:
        """Deserializes a dict back into a TaskContext."""
        return TaskContext.from_dict(data)

    def restore_task_context(self, task_context: TaskContext) -> None:
        """Restores an active task context into the active interaction manager."""
        if not task_context.is_valid:
            logger.warning(f"[Orchestrator] Refusing to restore expired or invalid task context {task_context.task_id}.")
            return
        pim = self._get_pending_manager()
        pim.register(task_context.to_pending_interaction())
        logger.info(f"[Orchestrator] Restored task context for {task_context.task_id} (goal_id={task_context.goal_id}).")

    # ------------------------------------------------------------------
    # Explicit Workflow Lifecycle Orchestration
    # ------------------------------------------------------------------
    def create_workflow(
        self,
        workflow_type: str | WorkflowType,
        params: Optional[Dict[str, Any]] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        use_langgraph: bool = False,
    ) -> Any:
        """
        Authoritatively instantiates an explicit stateful workflow.
        Registers its initial PendingInteraction if user interaction is needed.
        """
        p = dict(params or {})
        g_id = goal_id or f"goal_{uuid.uuid4().hex[:8]}"
        wf_type_str = workflow_type.value if hasattr(workflow_type, "value") else str(workflow_type).upper()

        if wf_type_str in ("WHATSAPP", "WHATSAPP_SEND"):
            if use_langgraph or p.get("use_langgraph"):
                from workflows.whatsapp.langgraph_workflow import LangGraphWhatsAppWorkflow
                wf = LangGraphWhatsAppWorkflow(
                    goal_id=g_id,
                    session_id=session_id,
                    contact=p.get("contact"),
                    message=p.get("message"),
                    require_confirmation=bool(p.get("require_confirmation", True)),
                )
            else:
                from workflows.whatsapp.workflow import WhatsAppWorkflowStateMachine
                wf = WhatsAppWorkflowStateMachine(
                    goal_id=g_id,
                    session_id=session_id,
                    contact=p.get("contact"),
                    message=p.get("message"),
                    require_confirmation=bool(p.get("require_confirmation", True)),
                )
        elif wf_type_str in ("SPOTIFY", "SPOTIFY_PLAY", "SPOTIFY_SEARCH"):
            wf = SpotifyWorkflowStateMachine(
                goal_id=g_id,
                session_id=session_id,
                query=p.get("query"),
            )
        elif wf_type_str in ("BROWSER", "BROWSER_SEARCH", "BROWSER_OPEN"):
            wf = BrowserSearchWorkflowStateMachine(
                goal_id=g_id,
                session_id=session_id,
                query=p.get("query"),
                url=p.get("url"),
            )
        else:
            wf = BaseWorkflowStateMachine(
                goal_id=g_id,
                session_id=session_id,
                workflow_type=WorkflowType.GENERIC,
                slots=p,
            )

        # If workflow started in an interaction-required state, register pending interaction
        if wf.is_active and not wf.is_terminal and wf.prompt_question:
            pim = self._get_pending_manager()
            pim.register(wf.to_pending_interaction())

        logger.info(f"[Orchestrator] Created workflow {wf.workflow_id} (type={wf_type_str}, state={wf.current_state}).")
        return wf

    def continue_workflow(
        self,
        workflow: BaseWorkflowStateMachine,
        user_input: str
    ) -> Dict[str, Any]:
        """
        Authoritatively feeds continuation input to an active workflow state machine.
        Synchronizes the PendingInteractionManager representation.
        """
        if workflow.is_terminal:
            return {"status": "TERMINAL", "message": f"Workflow {workflow.workflow_id} is already in terminal state {workflow.current_state}."}

        res = workflow.process_input(user_input)
        pim = self._get_pending_manager()

        if workflow.is_terminal:
            if workflow.current_state == "COMPLETED":
                pim.resolve(workflow.goal_id)
            else:
                pim.cancel(workflow.goal_id)
        elif workflow.prompt_question:
            pim.register(workflow.to_pending_interaction())

        return res

    def interrupt_workflow(self, workflow: BaseWorkflowStateMachine) -> None:
        """Interrupts an active workflow."""
        workflow.interrupt()

    def cancel_workflow(self, workflow: BaseWorkflowStateMachine) -> None:
        """Cancels an active workflow and clears pending state."""
        workflow.cancel()

    def resume_workflow(self, workflow: BaseWorkflowStateMachine) -> None:
        """Resumes an interrupted or paused workflow."""
        workflow.resume()
        if workflow.prompt_question and not workflow.is_terminal:
            pim = self._get_pending_manager()
            pim.register(workflow.to_pending_interaction())

    def complete_workflow(
        self,
        workflow: BaseWorkflowStateMachine,
        result: Optional[Dict[str, Any]] = None
    ) -> None:
        """Marks a workflow as completed."""
        workflow.complete(result=result)

    def fail_workflow(
        self,
        workflow: BaseWorkflowStateMachine,
        error: str
    ) -> None:
        """Marks a workflow as failed."""
        workflow.fail(error=error)

    # ------------------------------------------------------------------
    # Verification & Outcome Evaluation
    # ------------------------------------------------------------------
    def evaluate_action_result(
        self,
        action_result: Optional[Dict[str, Any]] = None,
        retry_count: int = 0,
        max_retries: int = 2,
        task_info: Optional[Dict[str, Any]] = None
    ) -> ActionResultEvaluation:
        """
        Authoritatively evaluates an action execution and verification outcome.
        Decides whether execution succeeded, requires retry, needs user intervention, or failed permanently.
        """
        if action_result is None or not isinstance(action_result, dict):
            return ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_UNSUPPORTED,
                recovery_decision=RecoveryDecisionType.UNSUPPORTED,
                can_proceed=False,
                reason="MISSING_ACTION_RESULT"
            )

        res_data = dict(action_result)
        success = bool(res_data.get("success", False))
        verified = res_data.get("verified")
        verif_status = str(res_data.get("verification_status") or res_data.get("verification") or "").upper()
        err_type = str(res_data.get("error_type") or res_data.get("status") or "").upper()
        fail_reason = str(res_data.get("failure_reason") or res_data.get("error") or "")
        recoverable = bool(res_data.get("recoverable", True))

        def _wrap(res: ActionResultEvaluation) -> ActionResultEvaluation:
            if res.retry_allowed:
                tid = res_data.get("task_id") or (task_info.get("task_id") if task_info else None) or "failed_task"
                gid = res_data.get("goal_id") or (task_info.get("goal_id") if task_info else None) or "failed_goal"
                pl = res_data.get("plan") or (task_info.get("plan") if task_info else None) or []
                act = res_data.get("action") or (task_info.get("action") if task_info else None) or res_data
                self.record_retryable_task(
                    task_id=tid,
                    goal_id=gid,
                    plan=pl,
                    action=act,
                    metadata={"error": fail_reason, "verif_status": verif_status}
                )
            emit_event("AGENT_STATE", {
                "role": "VERIFIER",
                "status": "IDLE" if res.status == ActionVerificationStatus.ACTION_VERIFIED else "VERIFYING",
                "task": f"Result: {res.status.value}",
                "details": res.reason
            })
            return res

        # 1. User required state (missing slots, confirmation rejected, ambiguous contact)
        if (
            err_type in ("AMBIGUOUS_CONTACT", "UNKNOWN_CONTACT", "AMBIGUOUS_ACTION_ARGUMENTS", "WAITING_FOR_USER", "CONFIRMATION_REQUIRED", "USER_REQUIRED")
            or verif_status in ("AMBIGUOUS_CONTACT", "UNKNOWN_CONTACT", "CONFIRMATION_REQUIRED")
            or res_data.get("waiting_for") is not None
        ):
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_NEEDS_USER,
                recovery_decision=RecoveryDecisionType.USER_REQUIRED,
                can_proceed=False,
                reason="USER_INTERVENTION_REQUIRED",
                retry_allowed=False,
                details=res_data
            ))

        # 2. Timeout check
        if err_type in ("TIMEOUT", "ACTION_TIMED_OUT") or "timeout" in fail_reason.lower():
            if retry_count < max_retries and recoverable:
                return _wrap(ActionResultEvaluation(
                    status=ActionVerificationStatus.ACTION_NEEDS_RETRY,
                    recovery_decision=RecoveryDecisionType.TRANSIENT_FAILURE,
                    can_proceed=False,
                    reason="ACTION_TIMEOUT_RETRYABLE",
                    retry_allowed=True,
                    details=res_data
                ))
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_TIMED_OUT,
                recovery_decision=RecoveryDecisionType.PERMANENT_FAILURE,
                can_proceed=False,
                reason="ACTION_TIMEOUT_EXHAUSTED",
                retry_allowed=False,
                details=res_data
            ))

        # 3. Explicit Verification Failure Check (e.g. action executed but window/chat not verified or not ready)
        is_verif_failed = (
            verified is False
            or verif_status in ("FAILED", "DELIVERY_UNVERIFIED", "UNVERIFIED", "WINDOW_NOT_READY", "VERIFICATION_FAILURE", "WHATSAPP_NOT_RUNNING", "CHAT_NOT_VERIFIED", "SPOTIFY_NOT_READY", "SPOTIFY_OPEN_FAILED")
        )
        if success and is_verif_failed:
            if retry_count < max_retries and recoverable:
                return _wrap(ActionResultEvaluation(
                    status=ActionVerificationStatus.ACTION_NEEDS_RETRY,
                    recovery_decision=RecoveryDecisionType.VERIFICATION_FAILURE,
                    can_proceed=False,
                    reason=f"VERIFICATION_FAILED_{verif_status or 'UNVERIFIED'}",
                    retry_allowed=True,
                    details=res_data
                ))
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_FAILED,
                recovery_decision=RecoveryDecisionType.VERIFICATION_FAILURE,
                can_proceed=False,
                reason=f"VERIFICATION_FAILED_PERMANENT_{verif_status or 'UNVERIFIED'}",
                retry_allowed=False,
                details=res_data
            ))

        # 4. Verified Success Check
        is_verified_ok = (
            verified is True
            or verif_status in ("OK", "VERIFIED", "UNAVAILABLE", "")
        )
        if success and is_verified_ok:
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_VERIFIED,
                recovery_decision=RecoveryDecisionType.SUCCESS,
                can_proceed=True,
                reason="ACTION_VERIFIED_SUCCESS",
                retry_allowed=False,
                details=res_data
            ))

        # 5. Execution Failure (Low-level action failed)
        if not success:
            if recoverable and retry_count < max_retries and err_type not in ("CAPABILITY_NOT_SUPPORTED", "USER_CANCELLED", "USER_REJECTED"):
                return _wrap(ActionResultEvaluation(
                    status=ActionVerificationStatus.ACTION_NEEDS_RETRY,
                    recovery_decision=RecoveryDecisionType.TRANSIENT_FAILURE,
                    can_proceed=False,
                    reason=f"TRANSIENT_FAILURE_{err_type or 'ERROR'}",
                    retry_allowed=True,
                    details=res_data
                ))
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_FAILED,
                recovery_decision=RecoveryDecisionType.PERMANENT_FAILURE,
                can_proceed=False,
                reason=f"PERMANENT_FAILURE_{err_type or fail_reason or 'FAILED'}",
                retry_allowed=False,
                details=res_data
            ))

        return _wrap(ActionResultEvaluation(
            status=ActionVerificationStatus.ACTION_UNSUPPORTED,
            recovery_decision=RecoveryDecisionType.UNSUPPORTED,
            can_proceed=False,
            reason="UNRECOGNIZED_ACTION_RESULT_STATE",
            details=res_data
        ))


    # ------------------------------------------------------------------
    # Deterministic Task Ownership & Command Recognition
    # ------------------------------------------------------------------
    def is_new_command(self, input_text: str, fast_res: Optional[Dict[str, Any]] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Determines whether the input is an independent, newly triggered command
        using deterministic FastRouter classification and command signals.

        Returns:
            (is_command, reason, classification_data)
        """
        if not input_text or not input_text.strip():
            return False, "EMPTY_INPUT", {}

        clean = normalize_addressing(input_text).strip()
        lower = clean.lower().rstrip(".!?")

        # 1. Deterministic FastRouter classification (reuse if supplied)
        if fast_res is None:
            fast_res = fast_classify_intent(clean)
        intent_type = fast_res.get("intent_type", "unknown")

        if intent_type in (
            "open_app",
            "spotify_compound_play",
            "spotify_search",
            "spotify_play",
            "spotify_next",
            "spotify_prev",
            "spotify_pause",
            "spotify_resume",
            "browser_open",
            "system_action",
        ):
            return True, f"FAST_ROUTER_{intent_type.upper()}", fast_res

        # If it's a fresh whatsapp command with contact or message specified
        if intent_type == "whatsapp_send":
            plan = fast_res.get("plan", [])
            if plan and (plan[0].get("contact") or plan[0].get("message")):
                return True, "FAST_ROUTER_WHATSAPP_SEND", fast_res

        # Obvious CHAT query
        if intent_type == "chat_query":
            return True, "FAST_ROUTER_CHAT_QUERY", fast_res

        # 2. Command action verb prefix patterns
        cmd_prefix = re.match(r"^(?:open|launch|start|close|play|search\s+for|search|browse|run|switch\s+to|calculate)\s+\S+", lower)
        if cmd_prefix:
            return True, "COMMAND_VERB_PREFIX", fast_res

        # 3. App chaining patterns (e.g. "open X and play Y")
        if any(conn in lower for conn in (" and play ", " and search ", " and launch ", " and open ")):
            return True, "COMPOUND_COMMAND_CHAIN", fast_res

        return False, "NOT_A_COMMAND", fast_res

    def evaluate_task_ownership(
        self,
        input_text: str,
        task_context: Optional[Any] = None,
        base_date: Optional[datetime] = None
    ) -> Tuple[bool, Dict[str, Any], str]:
        """
        Authoritative Task Ownership Arbiter.
        Determines if incoming user input belongs to an active/pending task
        BEFORE any slot filling or resumption occurs.
        Delegates to TaskOwnershipResolver for structured typing and semantic matching.

        Returns:
            (belongs, filled_slots, decision_reason)
        """
        if task_context is None:
            return False, {}, "NO_ACTIVE_TASK"

        # Check expiration / terminal state
        if getattr(task_context, "is_expired", False) or getattr(task_context, "resolved", False):
            return False, {}, "TASK_EXPIRED_OR_RESOLVED"

        status = getattr(task_context, "status", "") or getattr(task_context, "current_state", "")
        if status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED", "EXPIRED"):
            return False, {}, f"TASK_{status}"

        from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
        resolver = get_task_ownership_resolver()
        res = resolver.resolve_ownership(
            input_text=input_text,
            active_candidates=[task_context],
            base_date=base_date
        )

        if res.decision == OwnershipDecision.CONTINUE_TASK:
            return True, res.filled_slots, res.reason
        elif res.decision == OwnershipDecision.CANCEL_TASK:
            return False, {}, "CANCEL"
        elif res.decision == OwnershipDecision.NEW_TASK:
            return False, {}, res.reason
        elif res.decision == OwnershipDecision.CLARIFICATION_REQUIRED:
            return False, {}, "CLARIFICATION_REQUIRED"

        return False, {}, "NO_SLOT_MATCH"

    # ------------------------------------------------------------------
    # Authoritative Ingestion & Turn Processing
    # ------------------------------------------------------------------
    def process_turn(
        self,
        text: str,
        source: str = "TEXT",
        request_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> OrchestrationDecision:
        """
        Authoritative entry point for processing every user turn.
        
        Ordering:
        1. Empty / invalid input -> NO_ACTION
        2. Speech / task interrupt keywords -> INTERRUPT_TASK / CANCEL_TASK
        3. Task ownership evaluation on active PendingInteraction & candidate tasks
        4. If owned -> CONTINUE_TASK (only then perform slot filling)
        5. If not owned -> Deterministic command classification (NEW_TASK / CONVERSATION)
        """
        clean_text = text.strip() if text else ""
        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        norm_source = (source or "TEXT").upper().strip()
        turn_meta = dict(metadata or {})

        emit_event("AGENT_STATE", {
            "role": "COORDINATOR",
            "status": "EVALUATING",
            "task": clean_text,
            "request_id": req_id,
            "source": norm_source,
        })

        # 1. Empty input check
        if not clean_text:
            emit_event("AGENT_STATE", {
                "role": "COORDINATOR",
                "status": "IDLE",
                "task": "Empty input discarded",
                "request_id": req_id,
            })
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NO_ACTION,
                execution_route=ExecutionRoute.UNSUPPORTED,
                execution_mode=ExecutionMode.CONTROL,
                delegate="None",
                command="",
                source=norm_source,
                request_id=req_id,
                reason="EMPTY_INPUT",
                metadata=turn_meta
            )

        # 2. Immediate speech interrupt check
        lower_t = clean_text.lower().rstrip(".!?")
        if lower_t in ("stop", "cancel", "never mind", "abort", "quiet", "shut up", "be quiet"):
            pim = self._get_pending_manager()
            turn_session_id = turn_meta.get("session_id", "default_session")
            active_pending = pim.get_active(session_id=turn_session_id)
            if active_pending:
                logger.info(f"[Orchestrator] Turn '{clean_text}' cancels active pending interaction for goal_id={active_pending.goal_id}.")
                pim.cancel(active_pending.goal_id, session_id=turn_session_id)
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.CANCEL_TASK,
                    execution_route=ExecutionRoute.TASK_CONTROL,
                    execution_mode=ExecutionMode.CONTROL,
                    delegate="PendingInteractionManager",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    target_goal_id=active_pending.goal_id,
                    reason=f"INTERRUPT_WORD_{lower_t}",
                    metadata=turn_meta
                )
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.INTERRUPT_TASK,
                execution_route=ExecutionRoute.TASK_CONTROL,
                execution_mode=ExecutionMode.CONTROL,
                delegate="SystemControl",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                reason=f"INTERRUPT_WORD_{lower_t}",
                metadata=turn_meta
            )

        # 3. Subordinate PendingInteraction / Task Ownership arbitration
        # The Orchestrator explicitly decides whether input belongs to the pending task BEFORE slot filling occurs.
        pim = self._get_pending_manager()
        turn_session_id = turn_meta.get("session_id", "default_session")
        active_pending = pim.get_active(session_id=turn_session_id)

        active_candidates = []
        if active_pending:
            active_candidates.append(active_pending)

        # Include any currently executing/waiting goals from ExecutiveAgent
        try:
            from core.executive_agent import get_executive_agent
            exec_agent = get_executive_agent()
            for g in exec_agent.get_active_goals():
                if g not in active_candidates and getattr(g, "goal_id", None) != getattr(active_pending, "goal_id", None):
                    active_candidates.append(g)
        except Exception:
            pass

        if active_candidates:
            from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
            resolver = get_task_ownership_resolver()
            res = resolver.resolve_ownership(
                clean_text,
                active_candidates,
                session_id=turn_meta.get("session_id", "default_session"),
                base_date=turn_meta.get("base_date")
            )

            if res.decision == OwnershipDecision.CONTINUE_TASK:
                target_gid = res.target_goal_id or (active_pending.goal_id if active_pending else None) or "goal_active"
                target_tid = res.target_task_id or (active_pending.task_id if active_pending else None) or f"task_{target_gid[:8]}"

                # If this is a continuation fragment (e.g. "and", "then"), do not trigger an independent task
                if res.reason.startswith("ACTIVE_GOAL_CONTINUATION_FRAGMENT"):
                    logger.info(
                        f"[Orchestrator] Input '{clean_text}' is a continuation fragment for active goal {target_gid}. "
                        f"Associating with active goal without creating a new independent task."
                    )
                    return OrchestrationDecision(
                        decision_type=OrchestrationDecisionType.NO_ACTION,
                        execution_route=ExecutionRoute.TASK_CONTROL,
                        execution_mode=ExecutionMode.CONTROL,
                        delegate="PendingInteractionManager",
                        command=clean_text,
                        source=norm_source,
                        request_id=req_id,
                        target_goal_id=target_gid,
                        target_task_id=target_tid,
                        reason="ACTIVE_GOAL_CONTINUATION_FRAGMENT",
                        metadata=dict(turn_meta, continuation_fragment=clean_text, active_goal_id=target_gid)
                    )

                if res.filled_slots:
                    logger.info(
                        f"[Orchestrator] Input '{clean_text}' matched active pending interaction for "
                        f"goal_id={target_gid}: filled_slots={res.filled_slots} (reason={res.reason})"
                    )
                    return OrchestrationDecision(
                        decision_type=OrchestrationDecisionType.CONTINUE_TASK,
                        execution_route=ExecutionRoute.WORKFLOW,
                        execution_mode=ExecutionMode.PLANNED,
                        delegate="ExecutiveAgent",
                        command=clean_text,
                        source=norm_source,
                        request_id=req_id,
                        target_goal_id=target_gid,
                        target_task_id=target_tid,
                        filled_slots=res.filled_slots,
                        reason=f"SLOT_MATCHED_{res.reason}",
                        metadata=turn_meta
                    )
            elif res.decision == OwnershipDecision.CANCEL_TASK:
                target_gid = res.target_goal_id or active_pending.goal_id
                logger.info(f"[Orchestrator] User explicitly cancelled pending interaction for goal_id={target_gid}.")
                pim.cancel(target_gid, session_id=turn_session_id)
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.CANCEL_TASK,
                    execution_route=ExecutionRoute.TASK_CONTROL,
                    execution_mode=ExecutionMode.CONTROL,
                    delegate="PendingInteractionManager",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    target_goal_id=target_gid,
                    reason="USER_CANCELLED_PENDING",
                    metadata=turn_meta
                )
            elif res.decision == OwnershipDecision.CLARIFICATION_REQUIRED:
                q_text = res.clarification_question or "Which task did you mean to continue?"
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.CLARIFICATION_REQUIRED,
                    execution_route=ExecutionRoute.CLARIFICATION_REQUIRED,
                    execution_mode=ExecutionMode.PLANNED,
                    delegate="PendingInteractionManager",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    classification="ACTION",
                    intent_type="clarification_needed",
                    reason="AMBIGUOUS_TASK_OWNERSHIP",
                    deterministic_response=q_text,
                    metadata=turn_meta
                )
            else:
                active_gid = getattr(active_pending, "goal_id", None) or res.target_goal_id or "active"
                # Enforce Pending Interaction Precedence (Requirement Phase 10)
                is_explicit_cmd, cmd_reason, _ = self.is_new_command(clean_text)
                if not is_explicit_cmd and active_pending:
                    re_prompt = active_pending.prompt_question or active_pending.question or "Could you please provide the requested information?"
                    logger.info(
                        f"[Orchestrator] Input '{clean_text}' does not resolve pending slot {active_pending.missing_slots} "
                        f"and is not an explicit command ({res.reason}). Keeping pending interaction {active_gid} and re-prompting."
                    )
                    return OrchestrationDecision(
                        decision_type=OrchestrationDecisionType.CLARIFICATION_REQUIRED,
                        execution_route=ExecutionRoute.CLARIFICATION_REQUIRED,
                        execution_mode=ExecutionMode.PLANNED,
                        delegate="PendingInteractionManager",
                        command=clean_text,
                        source=norm_source,
                        request_id=req_id,
                        target_goal_id=active_gid,
                        target_task_id=active_pending.task_id,
                        classification="ACTION",
                        intent_type="clarification_needed",
                        reason="INVALID_SLOT_INPUT_PRESERVE_PENDING",
                        deterministic_response=re_prompt,
                        metadata=turn_meta
                    )
                logger.info(
                    f"[Orchestrator] Input '{clean_text}' does NOT belong to active goal {active_gid} "
                    f"(reason={res.reason}). Routing independently as a NEW_TASK without absorbing slots."
                )
                if active_pending and is_explicit_cmd:
                    pim.cancel(active_pending.goal_id, session_id=turn_session_id)

        # 4. Intent Classification & Deterministic Routing (FastRouter & Harness Delegate)
        clean_addressed = normalize_addressing(clean_text).strip()
        fast_res = fast_classify_intent(clean_addressed)
        turn_meta["fast_res"] = fast_res
        classification = fast_res.get("classification", "ACTION")
        intent_type = fast_res.get("intent_type", "unknown")
        plan = fast_res.get("plan", [])

        # Check if user requested a retry of a previous failed task
        if intent_type == "retry" or clean_addressed.lower() in ("retry", "retry that", "try again", "retry action", "retry task"):
            retryable = self.get_retryable_task()
            if retryable and not retryable.get("retried", False):
                self.mark_retryable_task_retried()
                target_gid = retryable.get("goal_id", "")
                target_tid = retryable.get("task_id", "")
                retry_plan = retryable.get("plan", [])
                retry_act = retryable.get("action", {})
                logger.info(f"[Orchestrator] RETRY_REQUEST: Retrying task {target_tid} (goal {target_gid})")
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.CONTINUE_TASK,
                    execution_route=ExecutionRoute.WORKFLOW if len(retry_plan) > 1 else ExecutionRoute.APPLICATION_ACTION,
                    execution_mode=ExecutionMode.PLANNED if len(retry_plan) > 1 else ExecutionMode.DIRECT,
                    delegate="ExecutiveAgent" if len(retry_plan) > 1 else "ActionExecutor",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    target_goal_id=target_gid,
                    target_task_id=target_tid,
                    plan=retry_plan if retry_plan else ([retry_act] if retry_act else []),
                    reason="RETRY_PREVIOUS_FAILED_TASK",
                    metadata=dict(turn_meta, retry_task=retryable, is_retry=True)
                )
            else:
                logger.info("[Orchestrator] RETRY_REQUEST: No retryable task available.")
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.CONVERSATION,
                    execution_route=ExecutionRoute.CONVERSATION,
                    execution_mode=ExecutionMode.CONVERSATIONAL,
                    delegate="ConversationManager",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    classification="CHAT",
                    intent_type="retry",
                    plan=[],
                    deterministic_response="There is nothing available to retry.",
                    reason="NO_RETRYABLE_TASK",
                    metadata=turn_meta
                )

        # Check if SamHarness can deterministically handle this command (e.g. open_app)
        harness = self._get_harness()
        if harness.can_handle(clean_text, fast_res=fast_res):
            ctx = harness.context(command=clean_text, metadata=turn_meta, source=norm_source, request_id=req_id, fast_res=fast_res)
            intent_data = harness.intent(ctx, fast_res=fast_res)
            plan_data = harness.plan(intent_data)
            det_resp = plan_data.get("deterministic_response")
            logger.info(
                f"[SamHarness] Handling open_app for '{plan_data.get('display_name')}' "
                f"(deterministic_response='{det_resp}')"
            )
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                execution_route=ExecutionRoute.DETERMINISTIC_COMMAND,
                execution_mode=ExecutionMode.DIRECT,
                delegate="SamHarness",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                classification="ACTION",
                intent_type="open_app",
                plan=plan_data.get("plan", plan),
                deterministic_response=det_resp,
                reason="DETERMINISTIC_HARNESS_OPEN_APP",
                metadata=turn_meta
            )

        # Check if FastRouter matched WhatsApp send workflow
        if intent_type == "whatsapp_send":
            logger.info(f"[Orchestrator] FastRouter matched WhatsApp workflow")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                execution_route=ExecutionRoute.WORKFLOW,
                execution_mode=ExecutionMode.PLANNED,
                delegate="ExecutiveAgent",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                classification="ACTION",
                intent_type=intent_type,
                plan=plan,
                reason="FAST_ROUTER_WHATSAPP_SEND",
                metadata=turn_meta
            )

        # Check if FastRouter identified an ambiguous action requiring clarification
        if intent_type == "clarification_needed":
            q_text = fast_res.get("question") or "Who would you like to message?"
            missing_slots = fast_res.get("missing_slots", ["message"])
            known_entities = fast_res.get("known_entities", {})
            logger.info(
                f"[WHATSAPP_SLOTS]\n"
                f"recipient_slot='{known_entities.get('contact', '')}'\n"
                f"message_slot='{known_entities.get('message', '')}'\n"
                f"missing_slots={missing_slots}\n"
                f"workflow_state=WAITING_FOR_USER"
            )
            logger.info(f"[Orchestrator] Incomplete action requiring clarification: '{clean_text}' (missing_slots={missing_slots})")

            g_id = f"goal_{uuid.uuid4().hex[:8]}"
            t_id = f"task_{uuid.uuid4().hex[:8]}"
            wf_type = "whatsapp_send" if ("whatsapp" in clean_text.lower() or "message" in clean_text.lower() or known_entities.get("contact")) else "GENERIC"
            slot_name = missing_slots[0] if missing_slots else "message"
            if slot_name in ("contact", "recipient", "person", "to"):
                slot_type = "CONTACT"
            elif slot_name in ("message", "message_text", "msg", "body"):
                slot_type = "MESSAGE_TEXT"
            elif slot_name in ("track", "song", "track_query"):
                slot_type = "TRACK_QUERY"
            else:
                slot_type = "TEXT"

            exp_types = {}
            for s in missing_slots:
                if s in ("contact", "recipient", "person", "to"):
                    exp_types[s] = "CONTACT"
                elif s in ("message", "message_text", "msg", "body"):
                    exp_types[s] = "MESSAGE_TEXT"
                elif s in ("track", "song", "track_query"):
                    exp_types[s] = "TRACK_QUERY"
                else:
                    exp_types[s] = "TEXT"

            logger.info(
                f"[PENDING_INTERACTION]\n"
                f"workflow={wf_type}\n"
                f"goal_id={g_id}\n"
                f"task_id={t_id}\n"
                f"slot={slot_name}\n"
                f"slot_type={slot_type}"
            )

            # Register PendingInteraction so subsequent user utterance resumes this exact task/session context
            pim = self._get_pending_manager()
            from core.pending_interaction import PendingInteraction
            pending_obj = PendingInteraction(
                goal_id=g_id,
                task_id=t_id,
                request_id=req_id,
                question=q_text,
                prompt_question=q_text,
                missing_slots=list(missing_slots),
                missing_inputs=list(missing_slots),
                expected_input_types=exp_types,
                known_entities=dict(known_entities),
                resolved_inputs=dict(known_entities),
                workflow_type=wf_type,
                action="whatsapp_send" if wf_type == "whatsapp_send" else None,
                waiting_for=slot_name,
                next_expected_input=slot_name,
                session_id=turn_meta.get("session_id", "default_session"),
                created_at=time.time()
            )
            pim.register(pending_obj)

            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CLARIFICATION_REQUIRED,
                execution_route=ExecutionRoute.CLARIFICATION_REQUIRED,
                execution_mode=ExecutionMode.PLANNED,
                delegate="PendingInteractionManager",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                target_goal_id=g_id,
                target_task_id=t_id,
                classification="ACTION",
                intent_type=intent_type,
                reason="MISSING_REQUIRED_ACTION_PARAMETERS",
                deterministic_response=q_text,
                metadata=dict(turn_meta, missing_slots=missing_slots, known_entities=known_entities)
            )


        # Check if FastRouter matched compound application actions requiring multi-step planning
        if intent_type in ("spotify_compound_play", "browser_compound_search", "spotify_search"):
            logger.info(f"[Orchestrator] FastRouter compound planned action matched: {intent_type}")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                execution_route=ExecutionRoute.APPLICATION_ACTION,
                execution_mode=ExecutionMode.PLANNED,
                delegate="TaskScheduler",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                classification="ACTION",
                intent_type=intent_type,
                plan=plan,
                reason=f"FAST_ROUTER_{intent_type.upper()}",
                metadata=turn_meta
            )

        # Check if FastRouter matched single direct application actions
        if intent_type in ("spotify_play", "browser_open", "system_action"):
            logger.info(f"[Orchestrator] FastRouter direct single-step action matched: {intent_type}")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                execution_route=ExecutionRoute.APPLICATION_ACTION,
                execution_mode=ExecutionMode.DIRECT,
                delegate="TaskScheduler",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                classification="ACTION",
                intent_type=intent_type,
                plan=plan,
                reason=f"FAST_ROUTER_{intent_type.upper()}",
                metadata=turn_meta
            )

        # Check if conversational CHAT query or generic acknowledgement
        if classification == "CHAT" or intent_type in ("chat_query", "acknowledgement", "empty"):
            det_response = fast_res.get("response") or ("Understood." if intent_type == "acknowledgement" else None)
            logger.info(f"[Orchestrator] Conversational query matched for: '{clean_text}' (intent={intent_type})")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CONVERSATION,
                execution_route=ExecutionRoute.CONVERSATION,
                execution_mode=ExecutionMode.CONVERSATIONAL,
                delegate="ConversationManager",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                classification="CHAT",
                intent_type=intent_type,
                plan=[],
                deterministic_response=det_response,
                reason="GENERIC_ACKNOWLEDGEMENT" if intent_type == "acknowledgement" else "CONVERSATIONAL_CHAT",
                metadata=turn_meta
            )

        # Fallback to general / complex goal
        logger.info(f"[Orchestrator] Complex / general task classified for: '{clean_text}'")
        return OrchestrationDecision(
            decision_type=OrchestrationDecisionType.NEW_TASK,
            execution_route=ExecutionRoute.COMPLEX_TASK,
            execution_mode=ExecutionMode.PLANNED,
            delegate="ExecutiveAgent",
            command=clean_text,
            source=norm_source,
            request_id=req_id,
            classification="COMPLEX",
            intent_type=intent_type,
            plan=plan,
            reason="COMPLEX_TASK",
            metadata=turn_meta
        )

    def decompose_compound_command(self, command: str) -> List[Dict[str, Any]]:
        """
        Decomposes compound multi-task user utterances (e.g. 'Open Spotify and play songs, then send Rahul a WhatsApp message saying I am late')
        into structured subtask definitions with explicit dependency relationships.
        """
        clean = normalize_addressing(command).strip()
        lower = clean.lower()

        # Check for explicit sequential / parallel chaining connectors
        splitters = [
            (" and then ", True),
            (", then ", True),
            (" then ", True),
            (" followed by ", True),
            (" after that ", True),
        ]

        parts = None
        is_sequential = True
        for sep, seq in splitters:
            if sep in lower:
                idx = lower.find(sep)
                part1 = clean[:idx].strip()
                part2 = clean[idx + len(sep):].strip()
                if part1 and part2:
                    parts = [part1, part2]
                    is_sequential = seq
                    break

        # If not matched by sequential connectors, check for independent " and " if it's two distinct commands
        if not parts and " and " in lower:
            # Exclude known single-app compound idioms (e.g. 'open X and play Y', 'open X and search Y')
            if not any(lower.startswith(prefix) for prefix in ("open spotify and play", "launch spotify and play", "open chrome and search", "open browser and search")):
                idx = lower.find(" and ")
                part1 = clean[:idx].strip()
                part2 = clean[idx + 5:].strip()
                if part1 and part2:
                    parts = [part1, part2]
                    is_sequential = False

        if not parts:
            # Single task
            fast_res = fast_classify_intent(clean)
            return [{
                "command": clean,
                "intent_type": fast_res.get("intent_type", "unknown"),
                "classification": fast_res.get("classification", "ACTION"),
                "required_resources": fast_res.get("required_resources", []),
                "plan": fast_res.get("plan", []),
                "dependencies": [],
            }]

        subtasks = []
        prev_task_temp_id = None
        for i, part in enumerate(parts):
            fast_res = fast_classify_intent(part)
            deps = [prev_task_temp_id] if (is_sequential and prev_task_temp_id) else []
            temp_id = f"subtask_{i+1}"
            subtasks.append({
                "subtask_id": temp_id,
                "command": part,
                "intent_type": fast_res.get("intent_type", "unknown"),
                "classification": fast_res.get("classification", "ACTION"),
                "required_resources": fast_res.get("required_resources", []),
                "plan": fast_res.get("plan", []),
                "dependencies": deps,
            })
            prev_task_temp_id = temp_id

        return subtasks


_orchestrator_instance: Optional[Orchestrator] = None
_orchestrator_lock = threading.Lock()


def get_orchestrator() -> Orchestrator:
    """Singleton getter for the central Orchestrator."""
    global _orchestrator_instance
    if _orchestrator_instance is None:
        with _orchestrator_lock:
            if _orchestrator_instance is None:
                _orchestrator_instance = Orchestrator()
    return _orchestrator_instance


def reset_orchestrator() -> None:
    """Resets the singleton Orchestrator (for test isolation)."""
    global _orchestrator_instance
    with _orchestrator_lock:
        _orchestrator_instance = None


