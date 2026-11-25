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
    delegate: str = "TaskScheduler"  # TaskScheduler | ActionExecutor | ExecutiveAgent | ConversationManager | SystemControl | PendingInteractionManager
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
    from core.confirmation_manager import CONFIRMATION_TOKENS
    if lower_full in CONFIRMATION_TOKENS or any(w in CONFIRMATION_TOKENS for w in lower_words):
        return False
    conversational_phrases = {
        "i don't know", "never mind", "good one", "round out", "what's up",
        "how are you", "nothing", "nothing much", "yes please", "no thanks",
        "new request", "new task", "different request", "start over",
        "start a new request", "forget it", "nevermind", "abandon"
    }
    if lower_full in conversational_phrases or any(lower_full.startswith(p) for p in ("new request", "start over", "never mind")):
        return False
    # Only allow characters valid in person names
    if not re.match(r"^[A-Za-z0-9\.\'\-\s]+$", clean):
        return False
    return True


def _contract_to_task_graph(contract: Any) -> Any:
    """Converts a TaskGraphContract into an executable TaskGraph for DeterministicScheduler."""
    from core.task_graph.task_graph import TaskGraph
    from core.task_graph.task import Task

    if isinstance(contract, TaskGraph):
        return contract

    graph_id = getattr(contract, "graph_id", None) or f"graph_{uuid.uuid4().hex[:8]}"
    session_id = getattr(contract, "session_id", "default_session")
    tg = TaskGraph(graph_id=graph_id, session_id=session_id)

    tasks_list = getattr(contract, "tasks", [])
    if isinstance(tasks_list, dict):
        tasks_list = list(tasks_list.values())

    # Add all task nodes
    for node in tasks_list:
        tid = getattr(node, "task_id", str(uuid.uuid4().hex[:8]))
        goal_desc = getattr(node, "description", None) or getattr(node, "goal", "") or getattr(node, "operation", "")
        tool_name = getattr(node, "operation", None) or getattr(node, "tool_name", "")
        inputs = getattr(node, "inputs", None) or getattr(node, "tool_arguments", {})
        resources = getattr(node, "required_resources", [])
        priority = getattr(node, "priority", 30)

        t = Task(
            task_id=tid,
            session_id=getattr(node, "session_id", session_id),
            goal=goal_desc,
            tool_name=tool_name,
            tool_arguments=dict(inputs) if isinstance(inputs, dict) else {},
            required_resources=list(resources) if isinstance(resources, (list, set)) else [],
            priority=priority if hasattr(priority, "value") else 30,
        )
        tg.add_task(t)

    # Add dependencies
    for node in tasks_list:
        tid = getattr(node, "task_id", None)
        deps = getattr(node, "dependencies", [])
        for dep in deps:
            dep_id = getattr(dep, "task_id", None) or str(dep)
            if tg.contains_task(dep_id) and tg.contains_task(tid):
                try:
                    tg.add_dependency(dependent_id=tid, prerequisite_id=dep_id)
                except Exception:
                    pass

    return tg


class Orchestrator:
    """
    Central Authoritative Orchestrator.
    Single decision point for all normalized user inputs and task ownership.
    """

    def __init__(
        self,
        scheduler=None,
        harness=None,
        pending_manager=None,
        task_store=None,
        planner_agent=None,
        execution_agent=None,
        verifier_agent=None,
    ) -> None:
        self._scheduler = scheduler
        self._harness = harness
        self._pending_manager = pending_manager
        self._task_store = task_store
        self._planner_agent = planner_agent
        self._execution_agent = execution_agent
        self._verifier_agent = verifier_agent
        self._retryable_task: Optional[Dict[str, Any]] = None
        self._retry_lock = threading.Lock()
        self._recovery_lock = threading.RLock()

    def get_scheduler(self):
        """Returns authoritative DeterministicScheduler."""
        if self._scheduler is None:
            from core.scheduler.scheduler import DeterministicScheduler
            self._scheduler = DeterministicScheduler()
        return self._scheduler

    def get_task_store(self):
        """Returns authoritative TaskStateStore."""
        if self._task_store is not None:
            return self._task_store
        from core.task_state_store import get_task_state_store
        return get_task_state_store()

    def get_planner_agent(self):
        if self._planner_agent is None:
            from execution.agents.planner_agent import get_planner_agent
            self._planner_agent = get_planner_agent()
        return self._planner_agent

    def get_execution_agent(self):
        if self._execution_agent is None:
            from execution.agents.execution_agent import ExecutionAgent
            self._execution_agent = ExecutionAgent()
        return self._execution_agent

    def get_verifier_agent(self):
        if self._verifier_agent is None:
            from execution.agents.verifier_agent import get_verifier_agent
            self._verifier_agent = get_verifier_agent()
        return self._verifier_agent

    def submit_task(self, request, session_id="default_session", conversation_id="default_conversation",
                    wait_for_completion=False, timeout=None):
        """Durable idempotent admission; the scheduler callback owns parent aggregation."""
        from contracts.agents.orchestration import OrchestrationRequest, OrchestrationResponse, FinalTaskResult, FinalTaskOutcome
        from contracts.task_state import CanonicalTaskState
        if isinstance(request, str):
            req = OrchestrationRequest(goal=request, session_id=session_id, conversation_id=conversation_id)
        elif isinstance(request, dict):
            req = OrchestrationRequest.from_dict(request)
        else:
            req = OrchestrationRequest.model_validate(request)
        store = self.get_task_store()
        state = CanonicalTaskState(task_id=req.task_id, goal=req.goal, session_id=req.session_id,
                                   conversation_id=req.conversation_id, status="QUEUED", variables=req.parameters)
        if not store.create_canonical_task_once(state):
            existing = store.get_canonical_task(req.task_id)
            if not existing or existing.goal != req.goal or existing.session_id != req.session_id:
                raise ValueError("Request identity conflicts with existing task")
            return OrchestrationResponse(task_id=req.task_id, status=existing.status, accepted=True,
                                         message="Previously admitted request")
        store.persist_lifecycle_event(req.task_id, "REQUEST_ACCEPTED", req.model_dump(mode="json"))
        return self._plan_and_schedule(req, wait_for_completion, timeout)

    def _plan_and_schedule(self, req, wait_for_completion=False, timeout=None):
        from contracts.agents.orchestration import OrchestrationResponse, FinalTaskResult, FinalTaskOutcome
        from core.task_graph.task_graph import TaskGraph
        from dataclasses import replace
        store = self.get_task_store()
        current = store.get_canonical_task(req.task_id)
        if current is None:
            return OrchestrationResponse(task_id=req.task_id, status="REJECTED", accepted=False,
                                         message="Canonical task record missing")
        if current.status == "CANCELLED":
            return OrchestrationResponse(task_id=req.task_id, status="CANCELLED", accepted=False,
                                         message="Task cancelled before planning")
        if current.status != "PLANNING":
            if not store.transition_canonical_task(req.task_id, "PLANNING", from_state=current.status,
                                                   reason="Canonical planning")[0]:
                latest = store.get_canonical_task(req.task_id) or current
                return OrchestrationResponse(task_id=req.task_id, status=latest.status, accepted=False,
                                             message="Task cannot enter planning")
        try:
            original = _contract_to_task_graph(self.plan_task_graph(req.goal, session_id=req.session_id,
                                                                   request_id=req.task_id))
            # Check cancellation immediately after planning before persisting or dispatching anything
            post_plan = store.get_canonical_task(req.task_id)
            if post_plan and post_plan.status == "CANCELLED":
                store.persist_lifecycle_event(req.task_id, "PLANNING_ABORTED_CANCELLED", {
                    "reason": "Cancelled during planning",
                })
                return OrchestrationResponse(task_id=req.task_id, accepted=False, status="CANCELLED",
                                             message="Task cancelled during planning")
            original.validate()
            if not original.get_all_tasks():
                raise ValueError("Empty execution plan")
            previous = store.get_latest_task_plan(req.task_id)
            version = previous["version"] + 1 if previous else 1
            plan_id = f"plan_{req.task_id}_v{version}"
            graph = TaskGraph(graph_id=plan_id, session_id=req.session_id)
            ids = {task.task_id: f"{req.task_id}:v{version}:{task.task_id}" for task in original.get_all_tasks()}
            for task in original.get_all_tasks():
                identity = {"parent_task_id": req.task_id, "plan_id": plan_id, "plan_version": str(version),
                            "step_id": task.step_id or task.task_id,
                            "correlation_id": req.metadata.get("correlation_id", req.task_id),
                            "conversation_id": req.conversation_id}
                child = replace(task, task_id=ids[task.task_id], parent_task_id=req.task_id,
                                step_id=identity["step_id"], session_id=req.session_id,
                                dependencies=[ids[d] for d in task.dependencies], dependents=[],
                                input_context={**task.input_context, **identity})
                graph.add_task(child)
            for task in original.get_all_tasks():
                for dependency in task.dependencies:
                    graph.add_dependency(ids[task.task_id], ids[dependency])
            graph.validate()
            pre_save = store.get_canonical_task(req.task_id)
            if pre_save and pre_save.status == "CANCELLED":
                store.persist_lifecycle_event(req.task_id, "PLANNING_ABORTED_CANCELLED", {
                    "reason": "Cancelled before plan persistence",
                })
                return OrchestrationResponse(task_id=req.task_id, accepted=False, status="CANCELLED",
                                             message="Task cancelled during planning")
            if not store.save_task_plan(plan_id, req.task_id, version, graph.to_dict()):
                raise RuntimeError("Plan persistence failed")
            if not store.transition_canonical_task(req.task_id, "RUNNING", from_state="PLANNING",
                                                   reason="Validated plan scheduled")[0]:
                latest = store.get_canonical_task(req.task_id)
                latest_status = latest.status if latest else "UNKNOWN"
                return OrchestrationResponse(task_id=req.task_id, accepted=False, status=latest_status,
                                             message="Task changed during planning")
            pre_sched = store.get_canonical_task(req.task_id)
            if pre_sched and pre_sched.status == "CANCELLED":
                return OrchestrationResponse(task_id=req.task_id, accepted=False, status="CANCELLED",
                                             message="Task cancelled before scheduling")
            return self._schedule_parent(req, graph, wait_for_completion, timeout)
        except Exception as exc:
            logger.exception("Canonical planning/admission failed for %s", req.task_id)
            latest = store.get_canonical_task(req.task_id)
            if latest and latest.status == "CANCELLED":
                return OrchestrationResponse(task_id=req.task_id, accepted=False, status="CANCELLED",
                                             message="Task cancelled during planning")
            store.transition_canonical_task(req.task_id, "FAILED", reason=f"Planning/admission failed: {type(exc).__name__}")
            store.persist_lifecycle_event(req.task_id, "ADMISSION_FAILED", {"error_type": type(exc).__name__})
            return FinalTaskResult(task_id=req.task_id, session_id=req.session_id, conversation_id=req.conversation_id,
                                   goal=req.goal, outcome=FinalTaskOutcome.FAILED, summary=str(exc))

    def _schedule_parent(self, req, graph, wait_for_completion=False, timeout=None):
        from contracts.agents.orchestration import OrchestrationResponse
        scheduler = self.get_scheduler()
        done = threading.Event()
        result = []
        def finish(graph_result):
            try:
                result.append(self._finalize_parent(req, graph, graph_result))
            finally:
                done.set()
        admission = scheduler.submit_graph(graph, request_id=req.metadata.get("request_id"), on_complete=finish)
        if not admission.accepted:
            raise RuntimeError(admission.error or "Scheduler rejected plan")
        if wait_for_completion and done.wait(timeout or 60.0):
            return result[0]
        current = self.get_task_store().get_canonical_task(req.task_id)
        return OrchestrationResponse(task_id=req.task_id, status=current.status, accepted=True,
                                     plan_id=graph.graph_id, message="Durable task admitted")

    def _finalize_parent(self, req, graph, graph_result):
        from contracts.agents.orchestration import FinalTaskResult, FinalTaskOutcome
        store = self.get_task_store()
        results = graph_result.task_results
        expected = {task.task_id for task in graph.get_all_tasks()}
        if set(results) != expected:
            raise ValueError("Parent aggregation missing or unexpected step result")
        unknown = any("OUTCOME_UNKNOWN" in str(r.get("execution_status")) for r in results.values())
        verified = [tid for tid, r in results.items() if r.success and r.verified]
        failed = [tid for tid, r in results.items()
                  if not r.success or r.get("verification_status") == "FAILED"]
        if unknown:
            outcome = FinalTaskOutcome.OUTCOME_UNKNOWN
        elif graph_result.cancelled_tasks:
            outcome = FinalTaskOutcome.CANCELLED
        elif len(verified) == len(expected):
            outcome = FinalTaskOutcome.COMPLETED
        elif failed:
            outcome = FinalTaskOutcome.PARTIALLY_COMPLETED if verified else FinalTaskOutcome.FAILED
        else:
            outcome = FinalTaskOutcome.WAITING_FOR_USER
        final = FinalTaskResult(task_id=req.task_id, session_id=req.session_id, conversation_id=req.conversation_id,
                               goal=req.goal, outcome=outcome, summary=f"Task outcome: {outcome.value}",
                               completed_steps=verified, failed_steps=failed)
        current = store.get_canonical_task(req.task_id)
        if current and current.status == "CANCELLED":
            return FinalTaskResult(
                task_id=req.task_id,
                session_id=req.session_id,
                conversation_id=req.conversation_id,
                goal=req.goal,
                outcome=FinalTaskOutcome.CANCELLED,
                summary="Task was cancelled.",
                completed_steps=verified,
                failed_steps=failed,
            )
        if current and current.status == "WAITING_FOR_USER":
            if final.outcome == FinalTaskOutcome.WAITING_FOR_USER:
                return final
            store.transition_canonical_task(req.task_id, "RUNNING", from_state="WAITING_FOR_USER", reason="All waiting steps settled; finalizing")
            current = store.get_canonical_task(req.task_id)
        if current and current.status == "RUNNING":
            store.transition_canonical_task(req.task_id, "VERIFYING", from_state="RUNNING", reason="Aggregating verified steps")
        success, _, updated = store.transition_canonical_task(req.task_id, final.canonical_task_state.value,
            from_state="VERIFYING", reason=final.summary, updates={"recovery_state": {"final_result": final.to_dict()}})
        if success:
            payload = {**final.to_dict(), "correlation_id": req.metadata.get("correlation_id", req.task_id),
                       "plan_id": graph.graph_id, "task_version": updated.task_version}
            sequence = store.persist_lifecycle_event(req.task_id, "PARENT_FINALIZED", payload)
            emit_event("ORCHESTRATOR_TASK_FINALIZED", {**payload, "sequence": sequence})
        return final

    def recover_durable_queue(self):
        # Startup and explicit reconciliation may race in the same process.
        # Serialize reconstruction before consulting the scheduler registry.
        with self._recovery_lock:
            return self._recover_durable_queue()

    def _recover_durable_queue(self):
        """Reconstruct safe work from original plans and durable execution evidence."""
        from contracts.agents.orchestration import OrchestrationRequest
        from contracts.agents.execution import StepExecutionReport
        from contracts.action_result import ActionResult
        from core.task_graph.task import Task
        from core.task_graph.task_graph import TaskGraph
        from core.task_graph.states import TaskStatus
        from pydantic import ValidationError
        from security.approval_manager import ApprovalManager, get_approval_manager
        import os as _os
        store = self.get_task_store()
        scheduler = self.get_scheduler()
        am = get_approval_manager()
        if str(store.db_path) != ":memory:" and _os.path.abspath(str(am.db_path)) != _os.path.abspath(str(store.db_path)):
            am = ApprovalManager(
                db_path=str(store.db_path),
                process_instance_id=am.process_instance_id,
                audit_ledger=am.audit_ledger,
            )
        am.expire_overdue_approvals()
        now = time.time()
        recovered = []
        for parent in store.get_nonterminal_canonical_tasks():
            tid = parent.task_id
            if parent.parent_task_id:
                continue
            if parent.status in ("OUTCOME_UNKNOWN", "PAUSED"):
                continue
            events = store.get_task_events(tid, limit=100000)
            plan = store.get_latest_task_plan(tid)
            task_approvals = am.get_approvals_for_parent_or_task(tid) if hasattr(am, "get_approvals_for_parent_or_task") else []
            if parent.status == "WAITING_FOR_USER" and (not task_approvals or not plan):
                # Clarification-only or already-parked waiting tasks without durable approvals remain parked.
                continue

            admission = next((event["payload"] for event in events if event["event_type"] == "REQUEST_ACCEPTED"), None)
            try:
                if admission is None:
                    raise ValueError("Missing durable admission")
                req = OrchestrationRequest.from_dict(admission)
                if not req.goal.strip() or req.task_id != tid or req.session_id != parent.session_id:
                    raise ValueError("Invalid durable admission identity or goal")
            except (ValidationError, ValueError, TypeError):
                if parent.status == "WAITING_FOR_USER":
                    continue
                target = ("OUTCOME_UNKNOWN" if parent.status in ("RUNNING", "VERIFYING", "RECOVERING")
                          else "PAUSED" if parent.status == "WAITING_FOR_RESOURCE" else "WAITING_FOR_USER")
                ok, _, _ = store.transition_canonical_task(
                    tid, target, from_state=parent.status,
                    reason="Recovery blocked: missing or invalid durable admission",
                    updates={"waiting_reason": "Recovery requires review of the original request",
                             "pending_question": "This saved task cannot be safely resumed. Please review it or submit a new request.",
                             "resumable": False})
                if not ok:
                    raise RuntimeError(f"Could not safely park invalid recovery record {tid}")
                store.persist_lifecycle_event(tid, "RECOVERY_BLOCKED", {
                    "reason_code": "INVALID_DURABLE_ADMISSION", "status": target})
                logger.warning("[RECOVERY] Parked task %s: missing or invalid durable admission", tid)
                recovered.append({"task_id": tid, "action": "REVIEW_REQUIRED"})
                continue

            if plan and scheduler.inspect_graph(plan["plan_id"]) is not None:
                continue
            if parent.status == "WAITING_FOR_USER":
                # Clarification-only waiting tasks without durable approvals remain parked.
                if not task_approvals or not plan:
                    continue
                # If an execution attempt already entered INVOKING/OUTCOME_UNKNOWN before crash, preserve uncertainty!
                data_tmp = plan.get("plan_data") or {}
                attempts_w = list(store.get_task_execution_attempts(tid))
                for step in (data_tmp.get("tasks") or []):
                    attempts_w.extend(store.get_task_execution_attempts(step["task_id"]))
                invoking_ev = {
                    ev["payload"].get("child_task_id") for ev in events
                    if ev["event_type"] == "STEP_INVOKING" and ev["payload"].get("plan_id") == plan["plan_id"]
                }
                reports_w = {
                    ev["payload"]["child_task_id"]: ev["payload"]["report"]
                    for ev in events if ev["event_type"] == "EXECUTION_REPORT"
                    and ev["payload"].get("plan_id") == plan["plan_id"]
                }
                if (
                    bool(invoking_ev - reports_w.keys())
                    or any(a["status"] in ("INVOKING", "OUTCOME_UNKNOWN") for a in attempts_w)
                    or any(r.get("outcome") == "OUTCOME_UNKNOWN" for r in reports_w.values())
                ):
                    store.transition_canonical_task(tid, "OUTCOME_UNKNOWN", from_state="WAITING_FOR_USER",
                                                     reason="Recovery preserved uncertain invocation")
                    store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": "PRESERVED_OUTCOME_UNKNOWN"})
                    recovered.append({"task_id": tid, "action": "PRESERVED_OUTCOME_UNKNOWN"})
                    continue

                # Check if user already granted an unexpired unclaimed approval before crash OR if crash revoked PENDING
                rebound_approved = []
                for appr in task_approvals:
                    if (
                        appr.get("status") == "APPROVED"
                        and not appr.get("claimed_by_attempt_id")
                        and float(appr.get("expires_at_utc") or 0.0) > now
                    ):
                        if am.rebind_approved_approval_for_recovery(appr["approval_id"]):
                            rebound_approved.append(appr)
                has_live_pending = any(
                    a.get("status") == "PENDING"
                    and a.get("process_instance_id") == am.process_instance_id
                    and float(a.get("expires_at_utc") or 0.0) > now
                    for a in task_approvals
                )
                has_crash_revoked_pending = any(
                    a.get("status") == "REVOKED"
                    and a.get("revocation_reason") in ("PROCESS_RESTARTED", "PROCESS_CRASH_RECOVERY")
                    for a in task_approvals
                )
                has_expired_unhandled = any(a.get("status") == "EXPIRED" for a in task_approvals) and not rebound_approved and not has_live_pending
                if has_expired_unhandled and not has_crash_revoked_pending:
                    # Wait expired while offline: expire/fail cleanly without re-executing!
                    store.transition_canonical_task(
                        tid, "EXPIRED", from_state="WAITING_FOR_USER",
                        reason="Pending human approval expired before recovery",
                    )
                    store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": "EXPIRED_PENDING_APPROVAL"})
                    recovered.append({"task_id": tid, "action": "EXPIRED_PENDING_APPROVAL"})
                    continue
                if not rebound_approved and not has_crash_revoked_pending:
                    # Live pending approval or explicit wait remains safely parked
                    continue

            try:
                if not plan:
                    if parent.status not in ("CREATED", "QUEUED", "PLANNING"):
                        raise ValueError("Active parent has no durable plan")
                    if parent.status == "CREATED":
                        store.transition_canonical_task(tid, "QUEUED", from_state="CREATED", reason="Recovery admission")
                    self._plan_and_schedule(req)
                    if store.get_canonical_task(tid).status == "FAILED":
                        raise RuntimeError("Recovered planning or admission failed")
                    action = "PLANNING_RESUMED"
                else:
                    data = plan["plan_data"]
                    if not isinstance(data.get("tasks"), list) or not data["tasks"]:
                        raise ValueError("Invalid persisted plan")
                    all_reports = {
                        event["payload"]["child_task_id"]: event["payload"]["report"]
                        for event in events if event["event_type"] == "EXECUTION_REPORT"
                        and event["payload"].get("plan_id") == plan["plan_id"]
                    }
                    reports = {
                        cid: rep for cid, rep in all_reports.items()
                        if rep.get("outcome") != "WAITING_FOR_CONFIRMATION"
                    }
                    invoking = {event["payload"]["child_task_id"] for event in events
                                if event["event_type"] == "STEP_INVOKING" and event["payload"].get("plan_id") == plan["plan_id"]}
                    attempts = list(store.get_task_execution_attempts(tid))
                    for step in data["tasks"]:
                        attempts.extend(store.get_task_execution_attempts(step["task_id"]))
                    unknown = bool(invoking - all_reports.keys()) or any(
                        attempt["status"] in ("INVOKING", "OUTCOME_UNKNOWN") for attempt in attempts)
                    unknown = unknown or any(report["outcome"] == "OUTCOME_UNKNOWN" for report in all_reports.values())
                    if unknown:
                        store.transition_canonical_task(tid, "OUTCOME_UNKNOWN", reason="Recovery preserved uncertain invocation")
                        action = "PRESERVED_OUTCOME_UNKNOWN"
                    else:
                        # Map any valid recovered APPROVED approvals by child task_id
                        approved_by_child: Dict[str, Dict[str, Any]] = {}
                        for appr in task_approvals:
                            if (
                                appr.get("status") == "APPROVED"
                                and not appr.get("claimed_by_attempt_id")
                                and float(appr.get("expires_at_utc") or 0.0) > now
                                and am.rebind_approved_approval_for_recovery(appr["approval_id"])
                            ):
                                approved_by_child[appr["task_id"]] = appr

                        graph = TaskGraph(graph_id=plan["plan_id"], session_id=parent.session_id)
                        for step in data["tasks"]:
                            if step.get("parent_task_id") != tid:
                                raise ValueError("Persisted child/parent binding mismatch")
                            child = Task(task_id=step["task_id"], parent_task_id=tid,
                                step_id=step["step_id"], session_id=parent.session_id, goal=step["goal"],
                                tool_name=step["tool_name"], tool_arguments=step["tool_arguments"],
                                input_context=step["input_context"], required_resources=step["required_resources"],
                                timeout=step["timeout"], retry_policy={"max_retries": 0})
                            if child.task_id in reports:
                                report = StepExecutionReport.from_dict(reports[child.task_id])
                                if report.task_id != child.task_id or report.step_id != child.step_id:
                                    raise ValueError("Persisted execution report identity mismatch")
                                child.attempt_id = report.attempt_id
                                result = report.to_action_result()
                                if report.is_success:
                                    result = scheduler._verify_assigned_step(child, result)
                                child.result = result
                                child.transition_to(TaskStatus.COMPLETED if result.verified else TaskStatus.FAILED, force=True)
                            elif child.task_id in approved_by_child:
                                child.confirmation_state = "CONFIRMED"
                                child.execution_context["approved_approval_id"] = approved_by_child[child.task_id]["approval_id"]
                            graph.add_task(child)
                        for step in data["tasks"]:
                            for dependency in step["dependencies"]:
                                graph.add_dependency(step["task_id"], dependency)
                        graph.validate()
                        if parent.status == "QUEUED":
                            store.transition_canonical_task(tid, "PLANNING", from_state="QUEUED", reason="Recover validated plan")
                        current = store.get_canonical_task(tid)
                        if current.status in ("PLANNING", "VERIFYING", "RECOVERING", "WAITING_FOR_USER"):
                            store.transition_canonical_task(tid, "RUNNING", from_state=current.status, reason="Recover original plan")
                        self._schedule_parent(req, graph)
                        action = "PLAN_RESUMED"
                store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": action})
                recovered.append({"task_id": tid, "action": action})
            except Exception as exc:
                store.persist_lifecycle_event(tid, "RECOVERY_FAILED", {"error_type": type(exc).__name__})
                raise RuntimeError(f"Recovery failed for {tid}") from exc
        return {"recovered_count": len(recovered), "tasks": recovered}

    def _resume_parked_parent_with_approval(self, parent_task_id: str, approval_rec: Dict[str, Any]) -> bool:
        """Rebuilds an offline/parked plan from TaskStateStore and dispatches the newly approved step cleanly."""
        if not parent_task_id:
            return False
        from contracts.agents.orchestration import OrchestrationRequest
        from contracts.agents.execution import StepExecutionReport
        from core.task_graph.task import Task
        from core.task_graph.task_graph import TaskGraph
        from core.task_graph.states import TaskStatus
        from security.approval_manager import get_approval_manager

        store = self.get_task_store()
        scheduler = self.get_scheduler()
        parent = store.get_canonical_task(parent_task_id)
        if not parent or parent.status in ("CANCELLED", "COMPLETED", "FAILED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
            return False
        plan = store.get_latest_task_plan(parent_task_id)
        if not plan:
            return False
        if scheduler.inspect_graph(plan["plan_id"]) is not None:
            return scheduler.confirm_task(approval_rec["task_id"], approval_id=approval_rec["approval_id"])

        events = store.get_task_events(parent_task_id, limit=100000)
        admission = next((e["payload"] for e in events if e["event_type"] == "REQUEST_ACCEPTED"), None)
        if not admission:
            return False
        req = OrchestrationRequest.from_dict(admission)
        data = plan.get("plan_data") or {}
        reports = {
            e["payload"]["child_task_id"]: e["payload"]["report"]
            for e in events
            if e["event_type"] == "EXECUTION_REPORT"
            and e["payload"].get("plan_id") == plan["plan_id"]
            and e["payload"].get("report", {}).get("outcome") != "WAITING_FOR_CONFIRMATION"
        }
        am = get_approval_manager()
        am.rebind_approved_approval_for_recovery(approval_rec["approval_id"])

        graph = TaskGraph(graph_id=plan["plan_id"], session_id=parent.session_id)
        for step in (data.get("tasks") or []):
            child = Task(
                task_id=step["task_id"],
                parent_task_id=parent_task_id,
                step_id=step["step_id"],
                session_id=parent.session_id,
                goal=step["goal"],
                tool_name=step["tool_name"],
                tool_arguments=step["tool_arguments"],
                input_context=step["input_context"],
                required_resources=step["required_resources"],
                timeout=step["timeout"],
                retry_policy={"max_retries": 0},
            )
            if child.task_id in reports:
                report = StepExecutionReport.from_dict(reports[child.task_id])
                child.attempt_id = report.attempt_id
                res = report.to_action_result()
                if report.is_success:
                    res = scheduler._verify_assigned_step(child, res)
                child.result = res
                child.transition_to(TaskStatus.COMPLETED if res.verified else TaskStatus.FAILED, force=True)
            elif child.task_id == approval_rec["task_id"]:
                child.confirmation_state = "CONFIRMED"
                child.execution_context["approved_approval_id"] = approval_rec["approval_id"]
            graph.add_task(child)
        for step in (data.get("tasks") or []):
            for dep in step.get("dependencies", []):
                graph.add_dependency(step["task_id"], dep)
        graph.validate()
        if parent.status in ("WAITING_FOR_USER", "RECOVERING", "PAUSED"):
            store.transition_canonical_task(parent_task_id, "RUNNING", from_state=parent.status, reason="Approval granted; resuming plan")
        self._schedule_parent(req, graph)
        return True

    def resolve_approval(
        self,
        *,
        decision: str,
        approval_id: Optional[str] = None,
        confirmation_id: Optional[str] = None,
        user_id: str = "desktop_user",
        session_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        plan_version: Optional[str] = None,
        approved_arguments: Optional[Dict[str, Any]] = None,
        approval_method: str = "UI_BUTTON",
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Single canonical approval resolution control-plane API across REST, WebSocket, and conversational inputs.
        Validates session ownership, parent/step/plan identity, payload binding, idempotency, and triggers
        non-blocking resumption or rejection/revocation through DeterministicScheduler.
        """
        from security.approval_manager import (
            get_approval_manager,
            ApprovalError,
            ApprovalExpiredError,
            ApprovalBindingMismatchError,
            InvalidApprovalStateError,
            ProcessInstanceMismatchError,
        )
        from core.events import emit_event

        norm_dec = str(decision or "").strip().upper()
        if norm_dec in ("APPROVED", "CONFIRMED", "APPROVE", "YES"):
            target_decision = "APPROVED"
        elif norm_dec in ("REJECTED", "DENIED", "REJECT", "NO", "CANCEL"):
            target_decision = "REJECTED"
        else:
            return {
                "success": False,
                "status": "INVALID_DECISION",
                "error_code": "INVALID_DECISION",
                "approval_id": approval_id,
                "message": f"Unsupported approval decision '{decision}'. Expected 'APPROVED' or 'REJECTED'.",
            }

        am = get_approval_manager()
        store = self.get_task_store()
        scheduler = self.get_scheduler()

        resolved_rec = None
        if approval_id:
            resolved_rec = am.get_approval(approval_id)
        if resolved_rec is None and confirmation_id:
            if hasattr(am, "find_approval_by_confirmation_id"):
                resolved_rec = am.find_approval_by_confirmation_id(confirmation_id)
            if resolved_rec is None:
                try:
                    from core.confirmation_manager import get_confirmation_manager
                    pend = get_confirmation_manager().get_pending()
                    if pend and pend.confirmation_id == confirmation_id and getattr(pend, "approval_id", None):
                        resolved_rec = am.get_approval(pend.approval_id)
                except Exception:
                    pass

        if resolved_rec is None:
            return {
                "success": False,
                "status": "NOT_FOUND",
                "error_code": "APPROVAL_NOT_FOUND",
                "approval_id": approval_id,
                "message": "Approval record not found.",
            }

        appr_id = resolved_rec["approval_id"]
        child_task_id = resolved_rec["task_id"]
        bound_parent = resolved_rec.get("parent_task_id") or parent_task_id or ""
        bound_step = resolved_rec.get("step_id") or ""
        bound_plan_id = resolved_rec.get("plan_id") or ""
        bound_plan_version = str(resolved_rec.get("plan_version") or "")
        bound_session = resolved_rec.get("session_id") or ""

        # Session & identity binding enforcement
        if session_id and bound_session and bound_session != session_id:
            return {
                "success": False,
                "status": "REJECTED_SESSION_MISMATCH",
                "error_code": "SESSION_MISMATCH",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": f"Approval '{appr_id}' does not belong to session '{session_id}'.",
            }
        if parent_task_id and resolved_rec.get("parent_task_id") and resolved_rec["parent_task_id"] != parent_task_id:
            return {
                "success": False,
                "status": "BINDING_MISMATCH",
                "error_code": "PARENT_TASK_MISMATCH",
                "approval_id": appr_id,
                "message": "Parent task binding mismatch.",
            }
        if plan_id and bound_plan_id and bound_plan_id != plan_id:
            return {
                "success": False,
                "status": "BINDING_MISMATCH",
                "error_code": "PLAN_MISMATCH",
                "approval_id": appr_id,
                "message": "Plan binding mismatch.",
            }
        if plan_version and bound_plan_version and bound_plan_version != str(plan_version):
            return {
                "success": False,
                "status": "BINDING_MISMATCH",
                "error_code": "PLAN_VERSION_MISMATCH",
                "approval_id": appr_id,
                "message": "Plan version binding mismatch.",
            }

        cur_status = resolved_rec["status"]
        # Terminal / already-resolved idempotent states must be evaluated before parent terminal rejection
        if cur_status == "EXPIRED":
            return {
                "success": False,
                "status": "EXPIRED",
                "error_code": "APPROVAL_EXPIRED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "idempotent": True,
                "message": "Approval already expired.",
            }
        if cur_status == "REVOKED":
            return {
                "success": target_decision == "REJECTED",
                "status": "REVOKED",
                "error_code": "APPROVAL_REVOKED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "idempotent": True,
                "message": "Approval was already revoked.",
            }
        if cur_status == "REJECTED":
            if target_decision == "REJECTED":
                return {
                    "success": True,
                    "status": "REJECTED",
                    "approval_id": appr_id,
                    "task_id": child_task_id,
                    "parent_task_id": bound_parent or None,
                    "step_id": bound_step or None,
                    "idempotent": True,
                    "resumed": False,
                    "message": "Approval already rejected.",
                }
            return {
                "success": False,
                "status": "REJECTED",
                "error_code": "CONFLICTING_DECISION",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": "Approval was already rejected and cannot be approved.",
            }
        if cur_status in ("APPROVED", "CLAIMED", "CONSUMED", "FAILED_EXECUTION") and target_decision == "APPROVED":
            return {
                "success": True,
                "status": cur_status,
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "idempotent": True,
                "resumed": False,
                "message": f"Approval already in '{cur_status}' state.",
            }

        # Parent & active plan check (for unresolved PENDING or revocation of APPROVED)
        if bound_parent:
            parent_state = store.get_canonical_task(bound_parent)
            if parent_state is not None:
                if session_id and parent_state.session_id and parent_state.session_id != session_id:
                    return {
                        "success": False,
                        "status": "REJECTED_SESSION_MISMATCH",
                        "error_code": "SESSION_MISMATCH",
                        "approval_id": appr_id,
                        "message": "Parent task session mismatch.",
                    }
                if parent_state.status in ("CANCELLED", "COMPLETED", "FAILED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
                    if resolved_rec["status"] == "PENDING":
                        am.revoke_approvals_for_task(bound_parent, reason=f"Parent already {parent_state.status}")
                    return {
                        "success": False,
                        "status": parent_state.status,
                        "error_code": f"PARENT_{parent_state.status}",
                        "approval_id": appr_id,
                        "task_id": child_task_id,
                        "parent_task_id": bound_parent,
                        "step_id": bound_step or None,
                        "message": f"Cannot resolve approval: parent task is already {parent_state.status}.",
                    }
            latest_plan = store.get_latest_task_plan(bound_parent)
            if latest_plan and bound_plan_id:
                if str(latest_plan.get("plan_id")) != bound_plan_id or str(latest_plan.get("version")) != bound_plan_version:
                    return {
                        "success": False,
                        "status": "STALE_PLAN_VERSION",
                        "error_code": "STALE_PLAN_VERSION",
                        "approval_id": appr_id,
                        "task_id": child_task_id,
                        "parent_task_id": bound_parent,
                        "step_id": bound_step or None,
                        "message": "Approval refers to a superseded plan version.",
                    }

        # Expiry handling on PENDING
        if cur_status == "PENDING" and float(resolved_rec.get("expires_at_utc") or 0.0) <= time.time():
            am.expire_overdue_approvals()
            scheduler.reject_task(child_task_id, reason="Approval expired before resolution", error_type="ApprovalExpiredError")
            emit_event("APPROVAL_RESOLVED", {"approval_id": appr_id, "task_id": child_task_id, "status": "EXPIRED"})
            return {
                "success": False,
                "status": "EXPIRED",
                "error_code": "APPROVAL_EXPIRED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": "Approval expired before a decision was recorded.",
            }

        if cur_status in ("APPROVED", "CLAIMED", "CONSUMED", "FAILED_EXECUTION"):
            # User revoking BEFORE invocation (only safe while APPROVED & unclaimed & not INVOKING)
            if cur_status == "APPROVED":
                attempts = store.get_task_execution_attempts(child_task_id)
                if not any(a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN", "SUCCEEDED") for a in attempts):
                    revoked_ok = am.revoke_approval(appr_id, reason=reason or "Revoked by user before invocation")
                    if revoked_ok:
                        scheduler.reject_task(child_task_id, reason=reason or "Approval revoked before invocation")
                        emit_event("APPROVAL_RESOLVED", {
                            "approval_id": appr_id,
                            "task_id": child_task_id,
                            "parent_task_id": bound_parent or None,
                            "step_id": bound_step or None,
                            "status": "REVOKED",
                        })
                        return {
                            "success": True,
                            "status": "REVOKED",
                            "approval_id": appr_id,
                            "task_id": child_task_id,
                            "parent_task_id": bound_parent or None,
                            "step_id": bound_step or None,
                            "resumed": False,
                            "message": "Approval revoked before execution commenced.",
                        }
            return {
                "success": False,
                "status": cur_status,
                "error_code": "ALREADY_IN_FLIGHT_OR_CONSUMED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": f"Cannot reject approval in '{cur_status}' state after claim/invocation.",
            }

        # Apply authoritative PENDING -> APPROVED / REJECTED decision
        try:
            am.record_human_decision(
                approval_id=appr_id,
                decision=target_decision,
                user_id=user_id,
                approval_method=approval_method,
                approved_arguments=approved_arguments if target_decision == "APPROVED" else None,
                session_id=session_id or None,
                expected_parent_task_id=bound_parent or None,
                expected_step_id=bound_step or None,
                expected_plan_id=bound_plan_id or None,
                expected_plan_version=bound_plan_version or None,
                reason=reason or "",
            )
        except ApprovalExpiredError:
            scheduler.reject_task(child_task_id, reason="Approval expired before decision", error_type="ApprovalExpiredError")
            emit_event("APPROVAL_RESOLVED", {"approval_id": appr_id, "task_id": child_task_id, "status": "EXPIRED"})
            return {
                "success": False,
                "status": "EXPIRED",
                "error_code": "APPROVAL_EXPIRED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": "Approval expired before resolution.",
            }
        except (ApprovalBindingMismatchError, ProcessInstanceMismatchError, InvalidApprovalStateError, ApprovalError) as err:
            return {
                "success": False,
                "status": "REJECTED_BINDING_OR_STATE",
                "error_code": type(err).__name__,
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": str(err),
            }

        # Synchronize ConfirmationManager without fabricating a second approval
        try:
            from core.confirmation_manager import get_confirmation_manager
            cm = get_confirmation_manager()
            pend = cm.get_pending()
            if target_decision == "APPROVED":
                args_to_cache = resolved_rec.get("arguments") or {}
                cm.mark_confirmed(
                    goal_id=child_task_id,
                    action_name=resolved_rec["tool_name"],
                    parameters=args_to_cache,
                    approval_id=appr_id,
                )
                if pend and (getattr(pend, "approval_id", None) == appr_id or pend.goal_id == child_task_id):
                    cm.resolve_explicit("CONFIRMED", reason=reason or "User approved", approval_id=appr_id)
            else:
                if pend and (getattr(pend, "approval_id", None) == appr_id or pend.goal_id == child_task_id):
                    cm.resolve_explicit("REJECTED", reason=reason or "User rejected", approval_id=appr_id)
        except Exception as cm_err:
            logger.debug(f"[Orchestrator] ConfirmationManager sync notice: {cm_err}")

        if target_decision == "APPROVED":
            if bound_parent:
                store.persist_lifecycle_event(bound_parent, "APPROVAL_GRANTED", {
                    "approval_id": appr_id,
                    "child_task_id": child_task_id,
                    "step_id": bound_step,
                    "plan_id": bound_plan_id,
                    "plan_version": bound_plan_version,
                    "approved_by": user_id,
                    "approval_method": approval_method,
                })
            resumed = scheduler.confirm_task(child_task_id, approval_id=appr_id)
            if not resumed and bound_parent:
                updated_rec = am.get_approval(appr_id) or resolved_rec
                resumed = self._resume_parked_parent_with_approval(bound_parent, updated_rec)
            emit_event("APPROVAL_RESOLVED", {
                "approval_id": appr_id,
                "confirmation_id": resolved_rec.get("confirmation_id") or confirmation_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "status": "APPROVED",
                "resumed": resumed,
            })
            return {
                "success": True,
                "status": "APPROVED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "resumed": bool(resumed),
                "message": "Approval granted and step scheduled for resumption.",
            }
        else:
            if bound_parent:
                store.persist_lifecycle_event(bound_parent, "APPROVAL_REJECTED", {
                    "approval_id": appr_id,
                    "child_task_id": child_task_id,
                    "step_id": bound_step,
                    "plan_id": bound_plan_id,
                    "plan_version": bound_plan_version,
                    "rejected_by": user_id,
                    "approval_method": approval_method,
                    "reason": reason or "Rejected by user",
                })
            scheduler.reject_task(child_task_id, reason=reason or "Approval rejected by user")
            emit_event("APPROVAL_RESOLVED", {
                "approval_id": appr_id,
                "confirmation_id": resolved_rec.get("confirmation_id") or confirmation_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "status": "REJECTED",
                "resumed": False,
            })
            return {
                "success": True,
                "status": "REJECTED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "resumed": False,
                "message": "Approval rejected and suspended step aborted.",
            }

    def cancel_task_detailed(
        self,
        task_id: str,
        reason: str = "Cancelled by user",
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Authoritatively cancels a task across TaskStateStore, DeterministicScheduler,
        and subordinate components, preserving INVOKING / OUTCOME_UNKNOWN guards
        and distinguishing pending cooperative cancellation from completed cancellation.
        """
        from contracts.task_state import TaskStateEnum

        clean_id = str(task_id or "").strip()
        if not clean_id:
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "NOT_FOUND",
                "status": "NOT_FOUND",
                "message": "Task identifier is required.",
            }

        store = self.get_task_store()
        sched = self.get_scheduler()

        parent = store.get_canonical_task(clean_id)
        if parent is None:
            sched_task = sched.inspect_task(clean_id) if sched and hasattr(sched, "inspect_task") else None
            if sched_task is None:
                return {
                    "task_id": clean_id,
                    "success": False,
                    "cancellation_state": "NOT_FOUND",
                    "status": "NOT_FOUND",
                    "message": f"Task '{clean_id}' not found.",
                }
            # Direct scheduler step fallback when no canonical parent row exists
            ok = bool(sched.cancel_task(clean_id, reason=reason))
            return {
                "task_id": clean_id,
                "success": ok,
                "cancellation_state": "CANCELLED" if ok else "REJECTED",
                "status": sched_task.status.value if hasattr(sched_task.status, "value") else str(sched_task.status),
                "message": "Scheduler task cancellation processed.",
            }

        if session_id and parent.session_id and parent.session_id != session_id:
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "REJECTED_SESSION_MISMATCH",
                "status": parent.status,
                "message": f"Task '{clean_id}' does not belong to session '{session_id}'.",
            }

        def _collect_attempts() -> List[Dict[str, Any]]:
            all_attempts = list(store.get_task_execution_attempts(clean_id))
            seen_ids = {a.get("attempt_id") for a in all_attempts}
            plan = store.get_latest_task_plan(clean_id)
            child_ids: List[str] = []
            if plan and isinstance(plan.get("plan_data"), dict):
                for step in plan["plan_data"].get("tasks", []) or []:
                    if isinstance(step, dict) and step.get("task_id"):
                        child_ids.append(step["task_id"])
            if sched and hasattr(sched, "_tasks"):
                for t in list(getattr(sched, "_tasks", {}).values()):
                    if getattr(t, "parent_task_id", None) == clean_id and t.task_id not in child_ids:
                        child_ids.append(t.task_id)
            for cid in child_ids:
                for att in store.get_task_execution_attempts(cid):
                    aid = att.get("attempt_id")
                    if aid not in seen_ids:
                        all_attempts.append(att)
                        seen_ids.add(aid)
            return all_attempts

        attempts = _collect_attempts()
        if parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value or any(
            a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN") for a in attempts
        ):
            if sched:
                try:
                    if hasattr(sched, "cancel_parent_task"):
                        sched.cancel_parent_task(clean_id, reason=reason)
                except Exception as e:
                    logger.debug(f"[Orchestrator] Cooperative sibling cancel note for {clean_id}: {e}")
            c_state = (
                "OUTCOME_UNKNOWN"
                if parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value
                else "AWAITING_RECONCILIATION"
            )
            emit_event("TASK_CANCELLATION_REQUESTED", {
                "task_id": clean_id,
                "reason": reason,
                "status": c_state,
            })
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": c_state,
                "status": parent.status,
                "message": "Cancellation blocked: external effect may be in flight or unknown; state preserved.",
            }

        if parent.status in (
            TaskStateEnum.COMPLETED.value,
            TaskStateEnum.FAILED.value,
            TaskStateEnum.PARTIALLY_COMPLETED.value,
            TaskStateEnum.EXPIRED.value,
            "REJECTED",
        ):
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "REJECTED_ALREADY_TERMINAL",
                "status": parent.status,
                "message": f"Task already in terminal state '{parent.status}'.",
            }

        # Idempotent repeat cancellation cleanup
        if parent.status == TaskStateEnum.CANCELLED.value:
            if sched:
                try:
                    if hasattr(sched, "cancel_parent_task"):
                        sched.cancel_parent_task(clean_id, reason=reason)
                    else:
                        sched.cancel_task(clean_id, reason=reason)
                except Exception:
                    pass
            return {
                "task_id": clean_id,
                "success": True,
                "already_cancelled": True,
                "cancellation_state": "CANCELLED",
                "status": TaskStateEnum.CANCELLED.value,
                "message": "Task already cancelled.",
            }

        # 1. Propagate cooperative cancellation to DeterministicScheduler (parent + children)
        sched_info: Dict[str, Any] = {}
        if sched:
            try:
                if hasattr(sched, "cancel_parent_task"):
                    sched_info = sched.cancel_parent_task(clean_id, reason=reason)
                else:
                    sched.cancel_task(clean_id, reason=reason)
            except Exception as e:
                logger.debug(f"[Orchestrator] Scheduler cancel note for {clean_id}: {e}")

        # 2. Cancel pending interaction / pending confirmations / durable approvals cleanly
        try:
            from security.approval_manager import get_approval_manager
            get_approval_manager().revoke_approvals_for_task(clean_id, reason=reason)
        except Exception:
            pass
        pim = self._get_pending_manager()
        if pim:
            try:
                pim.cancel(clean_id, session_id=parent.session_id)
            except Exception:
                pass
        try:
            from core.confirmation_manager import get_confirmation_manager
            cm = get_confirmation_manager()
            pending_conf = cm.get_pending()
            if pending_conf and (
                pending_conf.goal_id == clean_id
                or str(pending_conf.goal_id).startswith(f"{clean_id}:")
            ):
                cm.resolve_explicit(
                    "REJECTED",
                    reason=reason,
                    approval_id=getattr(pending_conf, "approval_id", None),
                )
        except Exception:
            pass

        # 3. Finalize active dispatch claims owned by parent or its steps
        try:
            active_claims = store.get_active_claims()
            for c in active_claims:
                ctid = c.get("task_id", "")
                if ctid == clean_id or ctid.startswith(f"{clean_id}:"):
                    store.finalize_claim(c["claim_id"], status="CANCELLED")
        except Exception:
            pass

        # 4. Allow fast cooperative workers a brief yield to unwind cleanly before reporting state
        if sched and sched_info.get("in_flight_signalled"):
            has_flight = getattr(sched, "has_in_flight_for_parent", None)
            deadline = time.monotonic() + 0.25
            while time.monotonic() < deadline:
                if has_flight and not has_flight(clean_id):
                    break
                time.sleep(0.01)

        # Re-check attempts & store state in case cooperative unwind finished or hit INVOKING/OUTCOME_UNKNOWN
        latest_attempts = _collect_attempts()
        latest_parent = store.get_canonical_task(clean_id)
        if latest_parent and (
            latest_parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value
            or any(a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN") for a in latest_attempts)
        ):
            emit_event("TASK_CANCELLATION_REQUESTED", {
                "task_id": clean_id,
                "reason": reason,
                "status": "AWAITING_RECONCILIATION",
            })
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "OUTCOME_UNKNOWN" if latest_parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value else "AWAITING_RECONCILIATION",
                "status": latest_parent.status,
                "message": "External effect became in-flight or unknown during cancellation; uncertainty preserved.",
            }

        if latest_parent and latest_parent.status == TaskStateEnum.CANCELLED.value:
            emit_event("TASK_CANCELLED", {"task_id": clean_id, "reason": reason})
            return {
                "task_id": clean_id,
                "success": True,
                "cancellation_state": "CANCELLED",
                "status": TaskStateEnum.CANCELLED.value,
                "message": "Task cancelled.",
            }

        has_flight = getattr(sched, "has_in_flight_for_parent", None) if sched else None
        if has_flight and has_flight(clean_id):
            emit_event("TASK_CANCELLATION_REQUESTED", {
                "task_id": clean_id,
                "reason": reason,
                "status": "CANCELLATION_PENDING",
            })
            return {
                "task_id": clean_id,
                "success": True,
                "cancellation_state": "CANCELLATION_PENDING",
                "status": latest_parent.status if latest_parent else "RUNNING",
                "message": "Cancellation requested; cooperative unwind pending.",
            }

        # 5. Authoritative state transition in TaskStateStore
        success = False
        final_status = latest_parent.status if latest_parent else "UNKNOWN"
        try:
            res = store.transition_canonical_task(
                clean_id, target_state=TaskStateEnum.CANCELLED.value, reason=reason
            )
            success = bool(res[0] if isinstance(res, tuple) else res)
            refreshed = store.get_canonical_task(clean_id)
            if refreshed:
                final_status = refreshed.status
        except Exception as e:
            logger.debug(f"[Orchestrator] State store cancel note for {clean_id}: {e}")

        if success:
            emit_event("TASK_CANCELLED", {"task_id": clean_id, "reason": reason})
            return {
                "task_id": clean_id,
                "success": True,
                "cancellation_state": "CANCELLED",
                "status": final_status,
                "message": "Task cancelled.",
            }

        return {
            "task_id": clean_id,
            "success": False,
            "cancellation_state": "REJECTED_ALREADY_TERMINAL" if final_status in (
                TaskStateEnum.COMPLETED.value,
                TaskStateEnum.FAILED.value,
                TaskStateEnum.PARTIALLY_COMPLETED.value,
            ) else "REJECTED",
            "status": final_status,
            "message": f"Task cancellation could not transition from '{final_status}'.",
        }

    def cancel_task(
        self,
        task_id: str,
        reason: str = "Cancelled by user",
        session_id: Optional[str] = None,
    ) -> bool:
        """
        Authoritatively cancels a task across TaskStateStore, DeterministicScheduler,
        and subordinate components.
        """
        return bool(self.cancel_task_detailed(task_id, reason=reason, session_id=session_id).get("success", False))

    def modify_task(
        self,
        task_id: str,
        variable_updates: Dict[str, Any],
        reason: str = "User task modification",
    ) -> bool:
        """
        Applies task modifications, invalidates subsequent milestones, and triggers versioned replanning.
        Rejects modification on OUTCOME_UNKNOWN or live INVOKING tasks (safe supersession deferred to Phase 9E).
        """
        store = self.get_task_store()
        task = store.get_canonical_task(task_id)
        if not task or task.status == "OUTCOME_UNKNOWN":
            return False
        attempts = list(store.get_task_execution_attempts(task_id))
        sched = self.get_scheduler()
        if sched and hasattr(sched, "has_in_flight_for_parent") and sched.has_in_flight_for_parent(task_id):
            logger.warning(f"[Orchestrator] Rejecting live modification for executing task '{task_id}' (Phase 9E safe supersession required).")
            return False
        if any(a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN") for a in attempts):
            logger.warning(f"[Orchestrator] Rejecting modification for task '{task_id}' with INVOKING/OUTCOME_UNKNOWN attempt.")
            return False

        modified = store.modify_canonical_task(
            task_id=task_id,
            variable_updates=variable_updates,
            invalidate_milestones=True,
            reason=reason,
        )
        if modified:
            self.replan_task(task_id=task_id, reason=f"Modification: {reason}")
        return bool(modified)

    def replan_task(
        self,
        task_id: str,
        reason: str,
        failed_step_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Produces a new validated plan version for a task, preserving completed steps and verified artifacts.
        """
        from core.system_events.event_types import SystemEventType

        store = self.get_task_store()
        task = store.get_canonical_task(task_id)
        if not task:
            return None

        current_plan_info = store.get_latest_task_plan(task_id)
        current_version = current_plan_info["version"] if current_plan_info else 1
        new_version = current_version + 1

        emit_event(SystemEventType.ORCHESTRATOR_REPLAN_REQUESTED, {
            "task_id": task_id,
            "current_version": current_version,
            "new_version": new_version,
            "reason": reason,
        })

        # Mark previous plan as SUPERSEDED
        if current_plan_info:
            store.update_task_plan_status(current_plan_info["plan_id"], "SUPERSEDED")

        # Plan new graph
        new_graph = self.plan_task_graph(
            task.goal, session_id=task.session_id, request_id=f"replan_{task_id}_{new_version}"
        )
        new_plan_id = f"plan_{task_id}_v{new_version}"
        plan_data = new_graph.to_dict() if hasattr(new_graph, "to_dict") else {}
        store.save_task_plan(
            plan_id=new_plan_id,
            task_id=task_id,
            version=new_version,
            plan_data=plan_data,
            status="VALIDATED",
        )
        return {
            "plan_id": new_plan_id,
            "version": new_version,
            "task_id": task_id,
            "status": "VALIDATED",
        }

    def plan_task_graph(self, command, session_id="default_session", request_id=None):
        from core.planner.planner import Planner
        from core.planner.validator import PlanValidator
        from core.session.context import SessionContext, TurnContext
        registry = self.get_scheduler().tool_calling_layer.registry
        validator = PlanValidator(tool_registry=registry)
        planner = Planner(tool_registry=registry, validator=validator, planner_agent=self._planner_agent)
        proposal = planner.plan(SessionContext(session_id=session_id),
                                TurnContext(turn_id=request_id or uuid.uuid4().hex, session_id=session_id), command)
        return validator.validate(proposal)

    def execute_task_graph(
        self,
        graph_or_command: Any,
        session_id: str = "default_session",
        request_id: Optional[str] = None,
        timeout: float = 60.0,
    ) -> Dict[str, Any]:
        """
        Authoritatively plans, admits, schedules, executes, and aggregates a TaskGraph
        through canonical TaskStateStore + DeterministicScheduler + Orchestrator finalization.
        """
        from contracts.agents.orchestration import OrchestrationRequest
        from contracts.task_state import CanonicalTaskState
        from core.task_graph.validator import TaskGraphValidator
        from dataclasses import replace

        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        t0 = time.time()
        parent_id = f"task_{uuid.uuid4().hex[:12]}"

        if isinstance(graph_or_command, str):
            req = OrchestrationRequest(
                task_id=parent_id,
                goal=graph_or_command,
                session_id=session_id,
                metadata={"correlation_id": req_id, "request_id": req_id},
            )
            final_res = self.submit_task(req, wait_for_completion=True, timeout=timeout)
            status_val = getattr(getattr(final_res, "outcome", None), "value", None) or getattr(final_res, "status", "COMPLETED")
            return {
                "task_id": parent_id,
                "status": "PARTIAL" if status_val == "PARTIALLY_COMPLETED" else status_val,
                "response_text": getattr(final_res, "summary", "") or getattr(final_res, "message", ""),
                "artifacts": list(getattr(final_res, "verified_artifacts", []) or []),
                "duration_ms": round((time.time() - t0) * 1000.0, 2),
            }

        raw_graph = graph_or_command
        if not hasattr(raw_graph, "get_all_tasks"):
            TaskGraphValidator.validate(raw_graph)
        base_graph = _contract_to_task_graph(raw_graph)
        base_graph.validate()

        goal_text = getattr(raw_graph, "summary", None) or getattr(raw_graph, "goal_id", None) or base_graph.graph_id
        store = self.get_task_store()
        req = OrchestrationRequest(
            task_id=parent_id,
            goal=str(goal_text),
            session_id=session_id,
            metadata={"correlation_id": req_id, "request_id": req_id},
        )
        store.create_canonical_task_once(
            CanonicalTaskState(task_id=parent_id, goal=req.goal, session_id=session_id, status="QUEUED")
        )
        store.persist_lifecycle_event(parent_id, "REQUEST_ACCEPTED", req.model_dump(mode="json"))
        store.transition_canonical_task(parent_id, "PLANNING", from_state="QUEUED", reason="Canonical graph admission")

        from core.task_graph.task_graph import TaskGraph as CoreTaskGraph
        plan_id = f"plan_{parent_id}_v1"
        bound_graph = CoreTaskGraph(graph_id=plan_id, session_id=session_id)
        id_map = {t.task_id: f"{parent_id}:v1:{t.task_id}" for t in base_graph.get_all_tasks()}
        for t in base_graph.get_all_tasks():
            identity = {
                "parent_task_id": parent_id,
                "plan_id": plan_id,
                "plan_version": "1",
                "step_id": t.step_id or t.task_id,
                "correlation_id": req_id,
                "conversation_id": "default_conversation",
            }
            bound_task = replace(
                t,
                task_id=id_map[t.task_id],
                parent_task_id=parent_id,
                step_id=identity["step_id"],
                session_id=session_id,
                dependencies=[id_map[d] for d in t.dependencies],
                dependents=[],
                input_context={**t.input_context, **identity},
            )
            bound_graph.add_task(bound_task)
        for t in base_graph.get_all_tasks():
            for dep in t.dependencies:
                bound_graph.add_dependency(id_map[t.task_id], id_map[dep])
        bound_graph.validate()
        store.save_task_plan(plan_id, parent_id, 1, bound_graph.to_dict())
        store.transition_canonical_task(parent_id, "RUNNING", from_state="PLANNING", reason="Validated graph scheduled")

        final_res = self._schedule_parent(req, bound_graph, wait_for_completion=True, timeout=timeout)
        status_val = getattr(getattr(final_res, "outcome", None), "value", None) or getattr(final_res, "status", "COMPLETED")
        return {
            "task_id": parent_id,
            "status": "PARTIAL" if status_val == "PARTIALLY_COMPLETED" else status_val,
            "response_text": getattr(final_res, "summary", "") or getattr(final_res, "message", ""),
            "artifacts": list(getattr(final_res, "verified_artifacts", []) or []),
            "duration_ms": round((time.time() - t0) * 1000.0, 2),
        }

    def get_agents_panel_state(self) -> Dict[str, Any]:
        """
        Exposes canonical TaskStateStore, DeterministicScheduler, and AgentPool state for UI Agents Panel.
        Does NOT initialize any legacy scheduler.
        """
        from core.agent_pool import get_agent_pool

        pool = get_agent_pool()
        workers = pool.get_all_agents()
        sched = self.get_scheduler()
        active_sched_tasks = sched.get_active_tasks() if sched and hasattr(sched, "get_active_tasks") else []

        store = self.get_task_store()
        active_canonical = store.get_nonterminal_canonical_tasks()
        queued_payload = [
            {
                "task_id": ct.task_id,
                "command": ct.goal,
                "status": ct.status,
                "priority": ct.priority or "NORMAL",
                "required_resources": list(ct.required_resources or []),
            }
            for ct in active_canonical
        ]
        seen_ids = {item["task_id"] for item in queued_payload}
        for st in active_sched_tasks:
            if st.task_id not in seen_ids:
                queued_payload.append({
                    "task_id": st.task_id,
                    "command": getattr(st, "goal", "") or getattr(st, "tool_name", ""),
                    "status": st.status.value if hasattr(st.status, "value") else str(st.status),
                    "priority": st.priority.value if hasattr(st.priority, "value") else str(st.priority),
                    "required_resources": list(st.required_resources or []),
                })

        return {
            "system_roles": [
                {"role": "Coordinator", "status": "ACTIVE", "description": "Global routing, intent classification & session arbitration"},
                {"role": "Planner", "status": "ACTIVE", "description": "DAG task graph planning & schema validation"},
                {"role": "Executor", "status": "ACTIVE", "description": "Typed execution agent & AgentHarness runner"},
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
            "max_active_agents": getattr(sched, "max_workers", pool.max_active_agents),
            "active_tasks_count": len(queued_payload),
            "queued_tasks": queued_payload,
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

        # Phase 2C: Resolve canonical Layer-1 interaction decision if not supplied
        inter_dec_meta = turn_meta.get("interaction_decision")
        if not inter_dec_meta:
            try:
                from core.interaction import get_layer1_intent_router
                from core.session.manager import get_session_manager
                turn_session_id = turn_meta.get("session_id", "default_session")
                sess = get_session_manager().get_session(turn_session_id)
                l1_router = get_layer1_intent_router()
                l1_dec = l1_router.classify(
                    text=clean_text,
                    session_context=sess,
                    session_id=turn_session_id,
                    turn_id=turn_meta.get("turn_id"),
                    metadata=turn_meta,
                )
                turn_meta["interaction_decision"] = l1_dec.to_dict()
                turn_meta["interaction_type"] = l1_dec.interaction_type.value
            except Exception as e:
                logger.debug(f"[Orchestrator] Layer1IntentRouter resolution note: {e}")

        # 2. Authoritative Conversation Task Arbitration (Single Primary Authority)
        ctr_meta = turn_meta.get("conversation_task_routing")
        if not ctr_meta:
            from core.conversation_task_router import get_conversation_task_router
            turn_session_id = turn_meta.get("session_id", "default_session")
            turn_conv_id = turn_meta.get("conversation_id", "default_conversation")
            router = get_conversation_task_router(task_store=self._task_store)
            routing_decision = router.route_message(
                text=clean_text,
                session_id=turn_session_id,
                conversation_id=turn_conv_id,
                metadata=turn_meta
            )
            turn_meta["conversation_task_routing"] = routing_decision.to_dict()
            ctr_meta = turn_meta["conversation_task_routing"]

        ctr_decision = ctr_meta.get("decision") or ctr_meta.get("classification")
        target_tid = ctr_meta.get("task_id")
        slot_updates = ctr_meta.get("slot_updates", {})
        norm_intent = ctr_meta.get("normalized_intent") or "unknown"
        intent_plan = ctr_meta.get("intent_plan") or []
        fast_res = ctr_meta.get("metadata", {}).get("fast_res") or {}
        missing_slots = ctr_meta.get("missing_slots") or []
        known_entities = ctr_meta.get("entities") or {}
        pim = self._get_pending_manager()
        turn_session_id = turn_meta.get("session_id", "default_session")
        active_pending = pim.get_active(session_id=turn_session_id)

        # ------------------------------------------------------------------
        # Decision: INTERRUPT_TASK
        # ------------------------------------------------------------------
        if ctr_decision == "INTERRUPT_TASK":
            logger.info(f"[ROUTING] arbitration action=INTERRUPT_TASK target=SystemControl")
            logger.info(f"[ROUTING] destination delegate=SystemControl route=TASK_CONTROL")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.INTERRUPT_TASK,
                execution_route=ExecutionRoute.TASK_CONTROL,
                execution_mode=ExecutionMode.CONTROL,
                delegate="SystemControl",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                reason=ctr_meta.get("reason", "INTERRUPT_COMMAND"),
                metadata=turn_meta
            )

        # ------------------------------------------------------------------
        # Decision: CANCEL_TASK
        # ------------------------------------------------------------------
        if ctr_decision == "CANCEL_TASK":
            logger.info(f"[ROUTING] arbitration action=CANCEL_TASK target={target_tid or (active_pending.goal_id if active_pending else 'none')}")
            logger.info(f"[ROUTING] destination delegate={'PendingInteractionManager' if active_pending else 'SystemControl'} route=TASK_CONTROL")
            if active_pending:
                pim.cancel(active_pending.goal_id, session_id=turn_session_id)
            if target_tid:
                try:
                    from core.task_state_store import get_task_state_store
                    active_store = turn_meta.get("task_store") or self._task_store or get_task_state_store()
                    active_store.transition_canonical_task(
                        target_tid, target_state="CANCELLED", reason=ctr_meta.get("reason", "User cancelled")
                    )
                except Exception:
                    pass
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CANCEL_TASK,
                execution_route=ExecutionRoute.TASK_CONTROL,
                execution_mode=ExecutionMode.CONTROL,
                delegate="PendingInteractionManager" if active_pending else "SystemControl",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                target_task_id=target_tid,
                target_goal_id=active_pending.goal_id if active_pending else None,
                reason=ctr_meta.get("reason", "CANCEL_COMMAND"),
                metadata=turn_meta
            )

        # ------------------------------------------------------------------
        # Decision: PAUSE_TASK
        # ------------------------------------------------------------------
        if ctr_decision == "PAUSE_TASK":
            logger.info(f"[ROUTING] arbitration action=PAUSE_TASK target={target_tid}")
            logger.info(f"[ROUTING] destination delegate=SystemControl route=TASK_CONTROL")
            if target_tid:
                try:
                    from core.task_state_store import get_task_state_store
                    active_store = turn_meta.get("task_store") or self._task_store or get_task_state_store()
                    active_store.transition_canonical_task(
                        target_tid, target_state="PAUSED", reason=ctr_meta.get("reason", "User paused")
                    )
                except Exception:
                    pass
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.INTERRUPT_TASK,
                execution_route=ExecutionRoute.TASK_CONTROL,
                execution_mode=ExecutionMode.CONTROL,
                delegate="SystemControl",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                target_task_id=target_tid,
                reason=ctr_meta.get("reason", "PAUSE_COMMAND"),
                metadata=turn_meta
            )

        # ------------------------------------------------------------------
        # Decision: CLARIFICATION_REQUIRED
        # ------------------------------------------------------------------
        if ctr_decision == "CLARIFICATION_REQUIRED":
            q_text = ctr_meta.get("clarification_prompt") or "Could you please clarify what you would like me to do?"
            target_gid = None
            target_tid_clarify = None

            if missing_slots:
                g_id = f"goal_{uuid.uuid4().hex[:8]}"
                t_id = f"task_{uuid.uuid4().hex[:8]}"
                target_gid = g_id
                target_tid_clarify = t_id
                wf_type = "whatsapp_send" if ("whatsapp" in clean_text.lower() or "message" in clean_text.lower() or known_entities.get("contact")) else "GENERIC"
                slot_name = missing_slots[0]
                exp_types = {s: ("CONTACT" if s in ("contact", "recipient", "person", "to") else "MESSAGE_TEXT" if s in ("message", "message_text", "msg") else "TEXT") for s in missing_slots}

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
                    session_id=turn_session_id,
                    created_at=time.time()
                )
                pim.register(pending_obj)

            logger.info(f"[ROUTING] arbitration action=CLARIFICATION_REQUIRED target=PendingInteractionManager")
            logger.info(f"[ROUTING] destination delegate=PendingInteractionManager route=CLARIFICATION_REQUIRED")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CLARIFICATION_REQUIRED,
                execution_route=ExecutionRoute.CLARIFICATION_REQUIRED,
                execution_mode=ExecutionMode.PLANNED,
                delegate="PendingInteractionManager",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                target_goal_id=target_gid,
                target_task_id=target_tid_clarify,
                classification="ACTION",
                intent_type=norm_intent if norm_intent != "unknown" else "clarification_needed",
                reason=ctr_meta.get("reason", "AMBIGUOUS_TASK_OWNERSHIP"),
                deterministic_response=q_text,
                metadata=dict(turn_meta, missing_slots=missing_slots, known_entities=known_entities)
            )

        # ------------------------------------------------------------------
        # Decision: CONVERSATION
        # ------------------------------------------------------------------
        if ctr_decision == "CONVERSATION":
            logger.info(f"[ROUTING] arbitration action=CONVERSATION target=ConversationManager")
            logger.info(f"[ROUTING] destination delegate=ConversationManager route=CONVERSATION")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CONVERSATION,
                execution_route=ExecutionRoute.CONVERSATION,
                execution_mode=ExecutionMode.CONVERSATIONAL,
                delegate="ConversationManager",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                classification="CHAT",
                intent_type="conversation",
                reason=ctr_meta.get("reason", "NORMAL_CONVERSATION"),
                metadata=turn_meta
            )

        # ------------------------------------------------------------------
        # Decision: Task Continuations (MODIFY_TASK, ANSWER_PENDING_INPUT, CONTINUE_TASK, RESUME_TASK)
        # ------------------------------------------------------------------
        if ctr_decision in ("MODIFY_TASK", "ANSWER_PENDING_INPUT", "CONTINUE_TASK", "RESUME_TASK"):
            logger.info(f"[ROUTING] arbitration action=CONTINUE_TASK target={target_tid or (active_pending.goal_id if active_pending else 'none')}")
            logger.info(f"[ROUTING] destination delegate=ExecutiveAgent route=WORKFLOW")
            # Update canonical task store atomically if target task exists
            if target_tid:
                try:
                    from core.task_state_store import get_task_state_store
                    active_store = turn_meta.get("task_store") or self._task_store or get_task_state_store()
                    if ctr_decision == "MODIFY_TASK":
                        active_store.modify_canonical_task(
                            task_id=target_tid,
                            variable_updates=slot_updates,
                            invalidate_milestones=True,
                            reason=ctr_meta.get("reason", "User task modification")
                        )
                    elif ctr_decision in ("ANSWER_PENDING_INPUT", "RESUME_TASK"):
                        active_store.resume_canonical_task_from_user(
                            task_id=target_tid,
                            user_input=slot_updates or clean_text
                        )
                except Exception as e:
                    logger.debug(f"[Orchestrator] TaskStateStore update notice: {e}")

            target_gid = active_pending.goal_id if active_pending else (f"goal_{target_tid[:8]}" if target_tid else None)
            filled_slots = dict(slot_updates) if isinstance(slot_updates, dict) else {}

            from core.confirmation_manager import CONFIRMATION_TOKENS, CONFIRMATION_POSITIVE_TOKENS

            is_pending_confirmation = (
                active_pending is not None and (
                    getattr(active_pending, "question_type", "") == "CONFIRMATION"
                    or getattr(active_pending, "waiting_for", "") in ("confirmation", "user_confirmation")
                    or "confirmation" in getattr(active_pending, "missing_slots", [])
                )
            )

            if is_pending_confirmation:
                from core.confirmation_manager import ConfirmationManager
                is_conf_appr = (
                    clean_text.lower() in CONFIRMATION_POSITIVE_TOKENS
                    or ConfirmationManager.is_confirmation_phrase(clean_text) == "CONFIRMED"
                    or filled_slots.get("confirmed")
                    or filled_slots.get("confirmation")
                )
                # For pending confirmation, only update confirmation approval state
                if is_conf_appr:
                    filled_slots["confirmed"] = True
                    filled_slots["confirmation"] = True
                # Dedicated confirmation state must never be substituted by generic answer slot
                filled_slots.pop("answer", None)
                # Purge any business parameter slots that were accidentally populated by confirmation tokens
                for slot_k in ("contact", "recipient", "contact_name", "selection", "answer"):
                    if slot_k in filled_slots and (str(filled_slots[slot_k]).lower().strip() in CONFIRMATION_TOKENS or not filled_slots[slot_k]):
                        filled_slots.pop(slot_k, None)
            elif active_pending and active_pending.missing_slots:
                first_missing = active_pending.missing_slots[0]
                if first_missing not in filled_slots:
                    val = filled_slots.get("selection") or filled_slots.get("answer") or clean_text
                    # A confirmation token must never fill a business parameter slot (contact, message, etc.)
                    if str(val).lower().strip() not in CONFIRMATION_TOKENS:
                        filled_slots[first_missing] = val

            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CONTINUE_TASK,
                execution_route=ExecutionRoute.WORKFLOW,
                execution_mode=ExecutionMode.PLANNED,
                delegate="ExecutiveAgent",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                target_task_id=target_tid,
                target_goal_id=target_gid,
                filled_slots=filled_slots,
                reason=f"ARBITRATION_{ctr_decision}",
                metadata=turn_meta
            )

        # ------------------------------------------------------------------
        # Decision: NEW_TASK
        # ------------------------------------------------------------------
        if ctr_decision == "NEW_TASK":
            # Arbitrate pending interaction precedence: user started a new task -> cancel pending
            if active_pending:
                logger.info(
                    f"[Orchestrator] Input '{clean_text}' starts NEW_TASK ({norm_intent}). "
                    f"Cancelling pending interaction for goal_id={active_pending.goal_id}."
                )
                pim.cancel(active_pending.goal_id, session_id=turn_session_id)

            # 1. Retry request
            if norm_intent == "retry" or clean_text.lower() in ("retry", "retry that", "try again", "retry action", "retry task"):
                retryable = self.get_retryable_task()
                if retryable and not retryable.get("retried", False):
                    self.mark_retryable_task_retried()
                    target_gid = retryable.get("goal_id", "")
                    target_tid_retry = retryable.get("task_id", "")
                    retry_plan = retryable.get("plan", [])
                    retry_act = retryable.get("action", {})
                    orig_command = retryable.get("command") or clean_text
                    logger.info(f"[Orchestrator] RETRY_REQUEST: Retrying task {target_tid_retry} (goal {target_gid}, orig_cmd='{orig_command}')")
                    logger.info(f"[ROUTING] arbitration action=RETRY_TASK target={target_tid_retry}")
                    logger.info(f"[ROUTING] destination delegate={'ExecutiveAgent' if len(retry_plan) > 1 else 'ActionExecutor'} route={'WORKFLOW' if len(retry_plan) > 1 else 'APPLICATION_ACTION'}")
                    return OrchestrationDecision(
                        decision_type=OrchestrationDecisionType.CONTINUE_TASK,
                        execution_route=ExecutionRoute.WORKFLOW if len(retry_plan) > 1 else ExecutionRoute.APPLICATION_ACTION,
                        execution_mode=ExecutionMode.PLANNED if len(retry_plan) > 1 else ExecutionMode.DIRECT,
                        delegate="ExecutiveAgent" if len(retry_plan) > 1 else "ActionExecutor",
                        command=orig_command,
                        source=norm_source,
                        request_id=req_id,
                        target_goal_id=target_gid,
                        target_task_id=target_tid_retry,
                        plan=retry_plan if retry_plan else ([retry_act] if retry_act else []),
                        reason="RETRY_PREVIOUS_FAILED_TASK",
                        metadata=dict(turn_meta, retry_task=retryable, is_retry=True)
                    )
                else:
                    logger.info("[Orchestrator] RETRY_REQUEST: No retryable task available.")
                    logger.info(f"[ROUTING] arbitration action=NO_RETRYABLE_TASK target=ConversationManager")
                    logger.info(f"[ROUTING] destination delegate=ConversationManager route=CONVERSATION")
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

            # 2. Deterministic AgentHarness (e.g. open_app)
            harness = self._get_harness()
            if norm_intent == "open_app" or harness.can_handle(clean_text, fast_res=fast_res):
                ctx = harness.context(command=clean_text, metadata=turn_meta, source=norm_source, request_id=req_id, fast_res=fast_res)
                intent_data = harness.intent(ctx, fast_res=fast_res)
                plan_data = harness.plan(intent_data)
                det_resp = plan_data.get("deterministic_response")
                logger.info(
                    f"[CanonicalExecution] Routing open_app for '{plan_data.get('display_name')}' to TaskScheduler "
                    f"(deterministic_response='{det_resp}')"
                )
                logger.info(f"[ROUTING] arbitration action=DETERMINISTIC_HARNESS_OPEN_APP target=TaskScheduler")
                logger.info(f"[ROUTING] destination delegate=TaskScheduler route=DETERMINISTIC_COMMAND")
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.NEW_TASK,
                    execution_route=ExecutionRoute.DETERMINISTIC_COMMAND,
                    execution_mode=ExecutionMode.DIRECT,
                    delegate="TaskScheduler",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    classification="ACTION",
                    intent_type="open_app",
                    plan=plan_data.get("plan", intent_plan),
                    deterministic_response=det_resp,
                    reason="DETERMINISTIC_HARNESS_OPEN_APP",
                    metadata=turn_meta
                )

            # 3. WhatsApp actions
            if norm_intent in ("whatsapp_send", "whatsapp_read", "whatsapp_reply"):
                logger.info(f"[Orchestrator] Canonical router matched WhatsApp workflow ({norm_intent})")
                logger.info(f"[ROUTING] arbitration action=WHATSAPP_WORKFLOW target=ExecutiveAgent")
                logger.info(f"[ROUTING] destination delegate=ExecutiveAgent route=WORKFLOW")
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.NEW_TASK,
                    execution_route=ExecutionRoute.WORKFLOW,
                    execution_mode=ExecutionMode.PLANNED,
                    delegate="ExecutiveAgent",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    classification="ACTION",
                    intent_type=norm_intent,
                    plan=intent_plan,
                    reason=f"CANONICAL_ROUTER_{norm_intent.upper()}",
                    metadata=turn_meta
                )

            # 4. Compound application actions requiring multi-step planning
            if norm_intent in ("spotify_compound_play", "spotify_generic_play", "browser_compound_search", "spotify_search"):
                logger.info(f"[Orchestrator] Canonical router compound planned action matched: {norm_intent}")
                logger.info(f"[ROUTING] arbitration action=COMPOUND_ACTION target=TaskScheduler")
                logger.info(f"[ROUTING] destination delegate=TaskScheduler route=APPLICATION_ACTION")
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.NEW_TASK,
                    execution_route=ExecutionRoute.APPLICATION_ACTION,
                    execution_mode=ExecutionMode.PLANNED,
                    delegate="TaskScheduler",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    classification="ACTION",
                    intent_type=norm_intent,
                    plan=intent_plan,
                    reason=f"CANONICAL_ROUTER_{norm_intent.upper()}",
                    metadata=turn_meta
                )

            # 5. Direct single application actions
            if norm_intent in ("spotify_play", "browser_open", "system_action"):
                logger.info(f"[Orchestrator] Canonical router direct action matched: {norm_intent}")
                logger.info(f"[ROUTING] arbitration action=DIRECT_ACTION target=TaskScheduler")
                logger.info(f"[ROUTING] destination delegate=TaskScheduler route=APPLICATION_ACTION")
                return OrchestrationDecision(
                    decision_type=OrchestrationDecisionType.NEW_TASK,
                    execution_route=ExecutionRoute.APPLICATION_ACTION,
                    execution_mode=ExecutionMode.DIRECT,
                    delegate="TaskScheduler",
                    command=clean_text,
                    source=norm_source,
                    request_id=req_id,
                    classification="ACTION",
                    intent_type=norm_intent,
                    plan=intent_plan,
                    reason=f"CANONICAL_ROUTER_{norm_intent.upper()}",
                    metadata=turn_meta
                )

            # 6. General / Complex Goal (ExecutiveAgent / task graph planning)
            logger.info(f"[Orchestrator] Canonical router complex/general task for: '{clean_text}'")
            logger.info(f"[ROUTING] arbitration action=COMPLEX_TASK target=ExecutiveAgent")
            logger.info(f"[ROUTING] destination delegate=ExecutiveAgent route=WORKFLOW")
            return OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                execution_route=ExecutionRoute.WORKFLOW,
                execution_mode=ExecutionMode.PLANNED,
                delegate="ExecutiveAgent",
                command=clean_text,
                source=norm_source,
                request_id=req_id,
                classification="ACTION",
                intent_type=norm_intent if norm_intent != "unknown" else "complex_task",
                plan=intent_plan,
                reason="CANONICAL_ROUTER_COMPLEX_TASK",
                metadata=turn_meta
            )

        # ------------------------------------------------------------------
        # Decision: NO_ACTION / Fallback
        # ------------------------------------------------------------------
        logger.warning(f"[Orchestrator] Turn fell through canonical arbitration: '{clean_text}' (ctr_meta={ctr_meta})")
        logger.info(f"[ROUTING] arbitration action=FALLTHROUGH_CONVERSATION target=ConversationManager")
        logger.info(f"[ROUTING] destination delegate=ConversationManager route=CONVERSATION")
        return OrchestrationDecision(
            decision_type=OrchestrationDecisionType.CONVERSATION,
            execution_route=ExecutionRoute.CONVERSATION,
            execution_mode=ExecutionMode.CONVERSATIONAL,
            delegate="ConversationManager",
            command=clean_text,
            source=norm_source,
            request_id=req_id,
            classification="CHAT",
            intent_type="conversation",
            reason="FALLTHROUGH_CONVERSATION",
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


