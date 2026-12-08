"""
Authoritative Central Orchestrator for Sam V2.
orchestration/orchestrator.py

Decomposed Phase 9R-C4 orchestration coordinator:
- Owns canonical task admission (submit_task -> _plan_and_schedule -> _schedule_parent)
  and single-call graph planning/execution (plan_task_graph, execute_task_graph).
- Delegates cohesive lifecycle responsibilities to specialized coordinators:
  * ApprovalResumptionCoordinator (orchestration.lifecycle.approval_resumption)
  * TaskCancellationCoordinator (orchestration.lifecycle.cancellation_coordinator)
  * OutcomeEvaluationService (orchestration.lifecycle.outcome_evaluator)
  * TaskContextController (orchestration.lifecycle.context_controller)
  * DurableQueueRecoveryService (orchestration.recovery.durable_recovery)
- Uses canonical planning (orchestration.planning), scheduling (orchestration.scheduling),
  task graphs (orchestration.task_graph), and typed decision models (orchestration.decision_models).
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.task_context import TaskContext
from workflows.base.state_machine import BaseWorkflowStateMachine
from logs.logger import logger
from orchestration.decision_models import (
    ActionResultEvaluation,
    ActionVerificationStatus,
    ExecutionMode,
    ExecutionRoute,
    OrchestrationDecision,
    OrchestrationDecisionType,
    RecoveryDecisionType,
    is_valid_contact_name,
)
from orchestration.lifecycle.approval_resumption import ApprovalResumptionCoordinator
from orchestration.lifecycle.cancellation_coordinator import TaskCancellationCoordinator
from orchestration.lifecycle.context_controller import TaskContextController
from orchestration.lifecycle.modification_coordinator import PlanModificationCoordinator
from orchestration.lifecycle.outcome_evaluator import OutcomeEvaluationService
from orchestration.planning.graph_builder import (
    bind_graph_step_identities,
    contract_to_task_graph,
)
from orchestration.recovery.durable_recovery import DurableQueueRecoveryService

# Compatibility alias for tests and transitional callers
_contract_to_task_graph = contract_to_task_graph


class Orchestrator:
    """
    Central Authoritative Orchestrator.
    Single decision point for task admission, lifecycle coordination, and delegation.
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
        approval_manager=None,
    ) -> None:
        self._scheduler = scheduler
        self._harness = harness
        self._pending_manager = pending_manager
        self._task_store = task_store
        self._planner_agent = planner_agent
        self._execution_agent = execution_agent
        self._verifier_agent = verifier_agent
        self._approval_manager = approval_manager
        self._recovery_lock = threading.RLock()
        self._shutdown = False
        self.runtime_generation: Optional[int] = None
        self._runtime_active_check: Optional[Callable[[], bool]] = None

        # Cohesive subordinate coordinators (bound via lambdas so post-init monkeypatches on self take effect)
        self._outcome_evaluator = OutcomeEvaluationService(
            get_task_store=self.get_task_store,
            is_runtime_stale_fn=self.is_runtime_stale,
        )
        self._approval_resumption = ApprovalResumptionCoordinator(
            get_task_store=self.get_task_store,
            get_scheduler=self.get_scheduler,
            get_approval_manager=self.get_approval_manager,
            schedule_parent_fn=lambda *a, **kw: self._schedule_parent(*a, **kw),
        )
        self._cancellation_coordinator = TaskCancellationCoordinator(
            get_task_store=self.get_task_store,
            get_scheduler=self.get_scheduler,
            get_approval_manager=self.get_approval_manager,
            get_pending_manager=self._get_pending_manager,
            plan_task_graph_fn=lambda *a, **kw: self.plan_task_graph(*a, **kw),
        )
        self._context_controller = TaskContextController(
            get_pending_manager=self._get_pending_manager,
        )
        self._modification_coordinator = PlanModificationCoordinator(
            get_task_store=self.get_task_store,
            get_scheduler=self.get_scheduler,
            get_approval_manager=self.get_approval_manager,
            get_pending_manager=self._get_pending_manager,
            get_planner_agent_fn=self.get_planner_agent,
            schedule_parent_fn=lambda *a, **kw: self._schedule_parent(*a, **kw),
            plan_task_graph_fn=lambda *a, **kw: self.plan_task_graph(*a, **kw),
            is_runtime_stale_fn=self.is_runtime_stale,
        )
        self._recovery_service = DurableQueueRecoveryService(
            get_task_store=self.get_task_store,
            get_scheduler=self.get_scheduler,
            get_approval_manager=self.get_approval_manager,
            plan_and_schedule_fn=lambda *a, **kw: self._plan_and_schedule(*a, **kw),
            schedule_parent_fn=lambda *a, **kw: self._schedule_parent(*a, **kw),
        )

    def bind_runtime_generation(
        self,
        generation: int,
        *,
        active_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        """Bind owning AppRuntime generation so stale callbacks/workers cannot mutate newer runtimes."""
        self.runtime_generation = int(generation)
        self._runtime_active_check = active_check

    def is_runtime_stale(self) -> bool:
        """Return True when this orchestrator is shut down or its owning AppRuntime was superseded."""
        if self._shutdown:
            return True
        if self._runtime_active_check is not None:
            try:
                return not bool(self._runtime_active_check())
            except Exception:
                return True
        return False

    def shutdown(self, wait: bool = False) -> None:
        """Stops orchestrator admission, outcome finalization, and bounded settlement workers."""
        self._shutdown = True
        try:
            self._outcome_evaluator.mark_shutdown()
        except Exception:
            pass
        try:
            self._modification_coordinator.shutdown(wait=wait)
        except Exception:
            pass

    @property
    def is_shutdown(self) -> bool:
        return bool(self._shutdown)
    # Compatibility accessors for legacy attribute readers
    @property
    def _retryable_task(self) -> Optional[Dict[str, Any]]:
        return self._outcome_evaluator._retryable_task

    @_retryable_task.setter
    def _retryable_task(self, value: Optional[Dict[str, Any]]) -> None:
        self._outcome_evaluator._retryable_task = value

    # ------------------------------------------------------------------
    # Component Resolution
    # ------------------------------------------------------------------

    def get_approval_manager(self):
        """Returns authoritative ApprovalManager (injected or canonical singleton)."""
        if self._approval_manager is not None:
            return self._approval_manager
        from security.approval_manager import get_approval_manager
        return get_approval_manager()

    def get_scheduler(self):
        """Returns authoritative DeterministicScheduler."""
        if self._scheduler is None:
            from orchestration.scheduling.scheduler import DeterministicScheduler
            self._scheduler = DeterministicScheduler()
        return self._scheduler

    def get_task_store(self):
        """Returns authoritative TaskStateStore."""
        if self._task_store is not None:
            return self._task_store
        from persistence.task_state_store import get_task_state_store
        return get_task_state_store()

    def get_planner_agent(self):
        if self._planner_agent is None:
            from agents.planner_agent import get_planner_agent
            self._planner_agent = get_planner_agent()
        return self._planner_agent

    def get_execution_agent(self):
        if self._execution_agent is None:
            from agents.execution_agent import ExecutionAgent
            self._execution_agent = ExecutionAgent()
        return self._execution_agent

    def get_verifier_agent(self):
        if self._verifier_agent is None:
            from agents.verifier_agent import get_verifier_agent
            self._verifier_agent = get_verifier_agent()
        return self._verifier_agent

    def _get_pending_manager(self):
        if self._pending_manager is None:
            from interaction.pending.pending_interaction import get_pending_interaction_manager
            self._pending_manager = get_pending_interaction_manager()
        return self._pending_manager

    # ------------------------------------------------------------------
    # Canonical Task Admission, Planning & Scheduling
    # ------------------------------------------------------------------

    def submit_task(
        self,
        request,
        session_id: str = "default_session",
        conversation_id: str = "default_conversation",
        wait_for_completion: bool = False,
        timeout: Optional[float] = None,
    ):
        """Durable idempotent admission; the scheduler callback owns parent aggregation."""
        from contracts.agents.orchestration import OrchestrationRequest, OrchestrationResponse
        from contracts.task_state import CanonicalTaskState

        if isinstance(request, str):
            req = OrchestrationRequest(goal=request, session_id=session_id, conversation_id=conversation_id)
        elif isinstance(request, dict):
            req = OrchestrationRequest.from_dict(request)
        else:
            req = OrchestrationRequest.model_validate(request)

        if self._shutdown:
            return OrchestrationResponse(
                task_id=req.task_id,
                status="REJECTED",
                accepted=False,
                message="Orchestrator is shut down; refusing new task admission.",
            )

        store = self.get_task_store()
        self._outcome_evaluator.record_task_stage(req.task_id, "submitted_mono")
        state = CanonicalTaskState(
            task_id=req.task_id,
            goal=req.goal,
            session_id=req.session_id,
            conversation_id=req.conversation_id,
            status="QUEUED",
            variables=req.parameters,
        )
        if not store.create_canonical_task_once(state):
            existing = store.get_canonical_task(req.task_id)
            if not existing or existing.goal != req.goal or existing.session_id != req.session_id:
                raise ValueError("Request identity conflicts with existing task")
            return OrchestrationResponse(
                task_id=req.task_id,
                status=existing.status,
                accepted=True,
                message="Previously admitted request",
            )
        store.persist_lifecycle_event(req.task_id, "REQUEST_ACCEPTED", req.model_dump(mode="json"))
        return self._plan_and_schedule(req, wait_for_completion, timeout)

    def _plan_and_schedule(self, req, wait_for_completion: bool = False, timeout: Optional[float] = None):
        from contracts.agents.orchestration import FinalTaskOutcome, FinalTaskResult, OrchestrationResponse

        store = self.get_task_store()
        current = store.get_canonical_task(req.task_id)
        if current is None:
            return OrchestrationResponse(
                task_id=req.task_id, status="REJECTED", accepted=False, message="Canonical task record missing"
            )
        if current.status == "CANCELLED":
            return OrchestrationResponse(
                task_id=req.task_id, status="CANCELLED", accepted=False, message="Task cancelled before planning"
            )
        if current.status != "PLANNING":
            if not store.transition_canonical_task(
                req.task_id, "PLANNING", from_state=current.status, reason="Canonical planning"
            )[0]:
                latest = store.get_canonical_task(req.task_id) or current
                return OrchestrationResponse(
                    task_id=req.task_id, status=latest.status, accepted=False, message="Task cannot enter planning"
                )
        try:
            self._outcome_evaluator.record_task_stage(req.task_id, "planning_started_mono")
            original = _contract_to_task_graph(
                self.plan_task_graph(req.goal, session_id=req.session_id, request_id=req.task_id)
            )
            self._outcome_evaluator.record_task_stage(req.task_id, "planning_completed_mono")
            post_plan = store.get_canonical_task(req.task_id)
            if post_plan and post_plan.status == "CANCELLED":
                store.persist_lifecycle_event(
                    req.task_id, "PLANNING_ABORTED_CANCELLED", {"reason": "Cancelled during planning"}
                )
                return OrchestrationResponse(
                    task_id=req.task_id, accepted=False, status="CANCELLED", message="Task cancelled during planning"
                )
            original.validate()
            if not original.get_all_tasks():
                raise ValueError("Empty execution plan")
            previous = store.get_latest_task_plan(req.task_id)
            version = previous["version"] + 1 if previous else 1
            plan_id = f"plan_{req.task_id}_v{version}"
            graph = bind_graph_step_identities(
                original,
                parent_task_id=req.task_id,
                plan_id=plan_id,
                plan_version=version,
                session_id=req.session_id,
                correlation_id=req.metadata.get("correlation_id", req.task_id),
                conversation_id=req.conversation_id,
            )
            graph.validate()
            pre_save = store.get_canonical_task(req.task_id)
            if pre_save and pre_save.status == "CANCELLED":
                store.persist_lifecycle_event(
                    req.task_id, "PLANNING_ABORTED_CANCELLED", {"reason": "Cancelled before plan persistence"}
                )
                return OrchestrationResponse(
                    task_id=req.task_id, accepted=False, status="CANCELLED", message="Task cancelled during planning"
                )
            if not store.save_task_plan(plan_id, req.task_id, version, graph.to_dict()):
                raise RuntimeError("Plan persistence failed")
            if not store.transition_canonical_task(
                req.task_id, "RUNNING", from_state="PLANNING", reason="Validated plan scheduled"
            )[0]:
                latest = store.get_canonical_task(req.task_id)
                latest_status = latest.status if latest else "UNKNOWN"
                return OrchestrationResponse(
                    task_id=req.task_id, accepted=False, status=latest_status, message="Task changed during planning"
                )
            pre_sched = store.get_canonical_task(req.task_id)
            if pre_sched and pre_sched.status == "CANCELLED":
                return OrchestrationResponse(
                    task_id=req.task_id, accepted=False, status="CANCELLED", message="Task cancelled before scheduling"
                )
            return self._schedule_parent(req, graph, wait_for_completion, timeout)
        except Exception as exc:
            from orchestration.planning.planner import OfflinePlanningError

            latest = store.get_canonical_task(req.task_id)
            if latest and latest.status == "CANCELLED":
                return OrchestrationResponse(
                    task_id=req.task_id, accepted=False, status="CANCELLED", message="Task cancelled during planning"
                )
            if isinstance(exc, OfflinePlanningError) and getattr(exc, "error_code", "") == "OFFLINE_CLARIFICATION_REQUIRED":
                clar_q = exc.clarification_question or str(exc)
                store.transition_canonical_task(
                    req.task_id,
                    "WAITING_FOR_USER",
                    reason="Clarification required for offline planning",
                    updates={
                        "pending_question": clar_q,
                        "waiting_reason": "Clarification required before planning",
                        "resumable": True,
                    },
                )
                store.persist_lifecycle_event(req.task_id, "CLARIFICATION_REQUIRED", {"question": clar_q})
                return OrchestrationResponse(
                    task_id=req.task_id,
                    accepted=False,
                    status="WAITING_FOR_USER",
                    message=clar_q,
                )
            logger.exception("Canonical planning/admission failed for %s", req.task_id)
            store.transition_canonical_task(
                req.task_id, "FAILED", reason=f"Planning/admission failed: {type(exc).__name__}"
            )
            store.persist_lifecycle_event(req.task_id, "ADMISSION_FAILED", {"error_type": type(exc).__name__})
            return FinalTaskResult(
                task_id=req.task_id,
                session_id=req.session_id,
                conversation_id=req.conversation_id,
                goal=req.goal,
                outcome=FinalTaskOutcome.FAILED,
                summary=str(exc),
            )

    def _schedule_parent(self, req, graph, wait_for_completion: bool = False, timeout: Optional[float] = None):
        from contracts.agents.orchestration import OrchestrationResponse

        if self.is_runtime_stale():
            return OrchestrationResponse(
                task_id=req.task_id,
                status="CANCELLED",
                accepted=False,
                plan_id=getattr(graph, "graph_id", None),
                message="Skipped scheduling for shutdown or stale runtime generation.",
            )

        scheduler = self.get_scheduler()
        self._outcome_evaluator.record_task_stage(req.task_id, "scheduled_mono")
        done = threading.Event()
        result: List[Any] = []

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
        return OrchestrationResponse(
            task_id=req.task_id,
            status=current.status if current else "RUNNING",
            accepted=True,
            plan_id=graph.graph_id,
            message="Durable task admitted",
        )

    def _finalize_parent(self, req, graph, graph_result):
        return self._outcome_evaluator.finalize_parent(req, graph, graph_result)

    def plan_task_graph(self, command: str, session_id: str = "default_session", request_id: Optional[str] = None):
        from interaction.sessions.context import SessionContext, TurnContext
        from orchestration.planning.planner import Planner
        from orchestration.planning.validator import PlanValidator

        registry = self.get_scheduler().tool_calling_layer.registry
        validator = PlanValidator(tool_registry=registry)
        planner = Planner(tool_registry=registry, validator=validator, planner_agent=self._planner_agent)
        proposal = planner.plan(
            SessionContext(session_id=session_id),
            TurnContext(turn_id=request_id or uuid.uuid4().hex, session_id=session_id),
            command,
        )
        return validator.validate(proposal)

    def execute_task_graph(
        self,
        graph_or_command: Any,
        session_id: str = "default_session",
        request_id: Optional[str] = None,
        timeout: float = 60.0,
    ) -> Dict[str, Any]:
        """Authoritatively plans, admits, schedules, executes, and aggregates a TaskGraph."""
        from contracts.agents.orchestration import OrchestrationRequest
        from contracts.task_state import CanonicalTaskState
        from orchestration.task_graph.validator import TaskGraphValidator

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
            status_val = getattr(getattr(final_res, "outcome", None), "value", None) or getattr(
                final_res, "status", "COMPLETED"
            )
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

        plan_id = f"plan_{parent_id}_v1"
        bound_graph = bind_graph_step_identities(
            base_graph,
            parent_task_id=parent_id,
            plan_id=plan_id,
            plan_version=1,
            session_id=session_id,
            correlation_id=req_id,
            conversation_id="default_conversation",
        )
        bound_graph.validate()
        store.save_task_plan(plan_id, parent_id, 1, bound_graph.to_dict())
        store.transition_canonical_task(
            parent_id, "RUNNING", from_state="PLANNING", reason="Validated graph scheduled"
        )

        final_res = self._schedule_parent(req, bound_graph, wait_for_completion=True, timeout=timeout)
        status_val = getattr(getattr(final_res, "outcome", None), "value", None) or getattr(
            final_res, "status", "COMPLETED"
        )
        return {
            "task_id": parent_id,
            "status": "PARTIAL" if status_val == "PARTIALLY_COMPLETED" else status_val,
            "response_text": getattr(final_res, "summary", "") or getattr(final_res, "message", ""),
            "artifacts": list(getattr(final_res, "verified_artifacts", []) or []),
            "tasks_completed": list(getattr(final_res, "completed_steps", []) or []),
            "duration_ms": round((time.time() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Recovery, Approval Resumption, Cancellation & Versioned Planning
    # ------------------------------------------------------------------

    def recover_durable_queue(self) -> Dict[str, Any]:
        """Rebuilds queued/approved/interrupted canonical tasks from persistent TaskStateStore."""
        with self._recovery_lock:
            return self._recover_durable_queue()

    def _recover_durable_queue(self) -> Dict[str, Any]:
        return self._recovery_service.recover()

    def _resume_parked_parent_with_approval(self, parent_task_id: str, approval_rec: Dict[str, Any]) -> bool:
        return self._approval_resumption.resume_parked_parent_with_approval(parent_task_id, approval_rec)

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
        return self._approval_resumption.resolve_approval(
            decision=decision,
            approval_id=approval_id,
            confirmation_id=confirmation_id,
            user_id=user_id,
            session_id=session_id,
            parent_task_id=parent_task_id,
            plan_id=plan_id,
            plan_version=plan_version,
            approved_arguments=approved_arguments,
            approval_method=approval_method,
            reason=reason,
        )

    def cancel_task_detailed(
        self,
        task_id: str,
        reason: str = "Cancelled by user",
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._cancellation_coordinator.cancel_task_detailed(
            task_id=task_id,
            reason=reason,
            session_id=session_id,
        )

    def cancel_task(self, task_id: str, reason: str = "Cancelled by user") -> bool:
        res = self.cancel_task_detailed(task_id=task_id, reason=reason)
        if not res.get("success") and res.get("cancellation_state") == "NOT_FOUND":
            raise KeyError(f"Task '{task_id}' not found")
        return bool(res.get("success"))

    def modify_task_detailed(
        self,
        request=None,
        *,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
        turn_id: str = "",
        updated_goal: str = "",
        variable_updates: Optional[Dict[str, Any]] = None,
        constraints: Optional[Dict[str, Any]] = None,
        reason: str = "User task modification",
        trusted_source: str = "internal",
        correlation_id: str = "",
        wait_for_settlement_seconds: float = 0.2,
    ):
        return self._modification_coordinator.modify_task_detailed(
            request,
            task_id=task_id,
            session_id=session_id,
            turn_id=turn_id,
            updated_goal=updated_goal,
            variable_updates=variable_updates,
            constraints=constraints,
            reason=reason,
            trusted_source=trusted_source,
            correlation_id=correlation_id,
            wait_for_settlement_seconds=wait_for_settlement_seconds,
        )

    def modify_task(
        self,
        task_id: str,
        variable_updates: Dict[str, Any],
        reason: str = "User task modification",
        session_id: Optional[str] = None,
    ) -> bool:
        return self._modification_coordinator.modify_task(
            task_id=task_id,
            variable_updates=variable_updates,
            reason=reason,
            session_id=session_id,
        )

    def replan_task(
        self,
        task_id: str,
        reason: str,
        failed_step_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        return self._modification_coordinator.replan_task(
            task_id=task_id,
            reason=reason,
            failed_step_id=failed_step_id,
            session_id=session_id,
        )

    def continue_task(
        self,
        task_id: str,
        *,
        session_id: Optional[str] = None,
        turn_id: str = "",
        prompt: str = "",
        wait_for_completion: bool = False,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        return self._modification_coordinator.continue_task(
            task_id=task_id,
            session_id=session_id,
            turn_id=turn_id,
            prompt=prompt,
            wait_for_completion=wait_for_completion,
            timeout=timeout,
        )

    def resolve_modification_clarification(
        self,
        *,
        task_id: str,
        session_id: str,
        clarification_answer: str,
        turn_id: str = "",
        correlation_id: Optional[str] = None,
    ):
        return self._modification_coordinator.resolve_modification_clarification(
            task_id=task_id,
            session_id=session_id,
            clarification_answer=clarification_answer,
            turn_id=turn_id,
            correlation_id=correlation_id,
        )

    # ------------------------------------------------------------------
    # Panel & Retry State Projection
    # ------------------------------------------------------------------

    def get_agents_panel_state(self) -> Dict[str, Any]:
        """Exposes canonical read-only agent role and DeterministicScheduler worker projection."""
        from events.projections.agents import project_agents_panel_state

        return project_agents_panel_state(
            scheduler=self.get_scheduler(),
            task_store=self.get_task_store(),
        )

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
        self._outcome_evaluator.record_retryable_task(
            task_id=task_id,
            goal_id=goal_id,
            action=action,
            command=command,
            details=details,
            plan=plan,
            metadata=metadata,
        )

    def get_retryable_task(self) -> Optional[Dict[str, Any]]:
        return self._outcome_evaluator.get_retryable_task()

    def mark_retryable_task_retried(self) -> None:
        self._outcome_evaluator.mark_retryable_task_retried()

    def clear_retryable_task(self) -> None:
        self._outcome_evaluator.clear_retryable_task()

    def evaluate_action_result(
        self,
        action_result: Optional[Dict[str, Any]] = None,
        retry_count: int = 0,
        max_retries: int = 2,
        task_info: Optional[Dict[str, Any]] = None,
    ) -> ActionResultEvaluation:
        return self._outcome_evaluator.evaluate_action_result(
            action_result=action_result,
            retry_count=retry_count,
            max_retries=max_retries,
            task_info=task_info,
        )

    # ------------------------------------------------------------------
    # Active Task Context, Workflow Continuation & Ownership Arbitration
    # ------------------------------------------------------------------

    def get_active_task_context(self, session_id: Optional[str] = None) -> Optional[TaskContext]:
        return self._context_controller.get_active_task_context(session_id=session_id)

    def inspect_active_task(
        self,
        task_context: Optional[TaskContext] = None,
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._context_controller.inspect_active_task(task_context=task_context, session_id=session_id)

    def should_supersede(
        self,
        new_input: str,
        task_context: Optional[TaskContext] = None,
        fast_res: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        return self._context_controller.should_supersede(new_input, task_context=task_context, fast_res=fast_res)

    def serialize_task_context(self, task_context: TaskContext) -> Dict[str, Any]:
        return task_context.to_dict()

    def deserialize_task_context(self, data: Dict[str, Any]) -> TaskContext:
        return TaskContext.from_dict(data)

    def restore_task_context(self, task_context: TaskContext) -> None:
        self._context_controller.restore_task_context(task_context)

    def continue_workflow(self, workflow: BaseWorkflowStateMachine, user_input: str) -> Dict[str, Any]:
        return self._context_controller.continue_workflow(workflow, user_input)

    def interrupt_workflow(self, workflow: BaseWorkflowStateMachine) -> None:
        workflow.interrupt()

    def cancel_workflow(self, workflow: BaseWorkflowStateMachine) -> None:
        workflow.cancel()

    def resume_workflow(self, workflow: BaseWorkflowStateMachine) -> None:
        self._context_controller.resume_workflow(workflow)

    def complete_workflow(self, workflow: BaseWorkflowStateMachine, result: Optional[Dict[str, Any]] = None) -> None:
        workflow.complete(result=result)

    def fail_workflow(self, workflow: BaseWorkflowStateMachine, error: str) -> None:
        workflow.fail(error=error)

    def _classify_command_signal(self, clean: str) -> Dict[str, Any]:
        return self._context_controller.classify_command_signal(clean)

    def is_new_command(self, input_text: str, fast_res: Optional[Dict[str, Any]] = None) -> Tuple[bool, str, Dict[str, Any]]:
        return self._context_controller.is_new_command(input_text, fast_res=fast_res)

    def evaluate_task_ownership(
        self,
        input_text: str,
        task_context: Optional[Any] = None,
        base_date: Optional[Any] = None,
    ) -> Tuple[bool, Dict[str, Any], str]:
        return self._context_controller.evaluate_task_ownership(input_text, task_context=task_context, base_date=base_date)

    def decompose_compound_command(self, command: str) -> List[Dict[str, Any]]:
        return self._context_controller.decompose_compound_command(command)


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


def set_orchestrator(orchestrator: Optional[Orchestrator]) -> None:
    """Binds or clears the singleton Orchestrator (used by bootstrap composition & tests)."""
    global _orchestrator_instance
    with _orchestrator_lock:
        _orchestrator_instance = orchestrator


def reset_orchestrator() -> None:
    """Resets the singleton Orchestrator (for test isolation)."""
    global _orchestrator_instance
    with _orchestrator_lock:
        _orchestrator_instance = None


__all__ = [
    "Orchestrator",
    "OrchestrationDecision",
    "OrchestrationDecisionType",
    "ExecutionRoute",
    "ExecutionMode",
    "ActionVerificationStatus",
    "RecoveryDecisionType",
    "ActionResultEvaluation",
    "is_valid_contact_name",
    "contract_to_task_graph",
    "_contract_to_task_graph",
    "get_orchestrator",
    "set_orchestrator",
    "reset_orchestrator",
]
