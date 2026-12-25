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

        try:
            from security.safety_controller import get_safety_controller
            _safety_auth = get_safety_controller().authorize_dispatch(task_id=req.task_id)
            if _safety_auth.is_emergency_stop:
                return OrchestrationResponse(
                    task_id=req.task_id,
                    status="REJECTED",
                    accepted=False,
                    message=f"Refusing new task admission: {_safety_auth.reason}",
                )
        except ImportError:
            pass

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
            req_constraints: List[str] = []
            raw_c = req.metadata.get("constraints") or req.parameters.get("constraints")
            if isinstance(raw_c, list):
                req_constraints.extend(str(c) for c in raw_c if str(c).strip())
            if req.metadata.get("privacy_restricted") or req.metadata.get("privacy_sensitive"):
                if "privacy_restricted" not in req_constraints:
                    req_constraints.append("privacy_restricted")
            import inspect as _inspect
            merged_vars = dict(req.parameters or {})
            for k_ctx in (
                "resolved_url",
                "resolved_title",
                "resolved_task_id",
                "contextual_browser_followup",
                "reuse_open_page",
                "source_constraint",
                "required_domains",
                "original_request",
            ):
                if k_ctx not in merged_vars and req.metadata.get(k_ctx):
                    merged_vars[k_ctx] = req.metadata.get(k_ctx)
            plan_kwargs: Dict[str, Any] = {
                "session_id": req.session_id,
                "request_id": req.task_id,
                "constraints": req_constraints or None,
                "variables": merged_vars,
                "reasoning_context": req.metadata.get("reasoning_context"),
            }
            try:
                sig = _inspect.signature(self.plan_task_graph)
                has_varkw = any(p.kind == _inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                if not has_varkw:
                    plan_kwargs = {k: v for k, v in plan_kwargs.items() if k in sig.parameters}
            except Exception:
                pass
            original = _contract_to_task_graph(self.plan_task_graph(req.goal, **plan_kwargs))
            self._outcome_evaluator.record_task_stage(req.task_id, "planning_completed_mono")
            post_plan = store.get_canonical_task(req.task_id)
            if post_plan and post_plan.status == "CANCELLED":
                store.persist_lifecycle_event(
                    req.task_id, "PLANNING_ABORTED_CANCELLED", {"reason": "Cancelled during planning"}
                )
                return OrchestrationResponse(
                    task_id=req.task_id, accepted=False, status="CANCELLED", message="Task cancelled during planning"
                )
            try:
                from security.safety_controller import get_safety_controller
                if get_safety_controller().is_emergency_stopped:
                    store.transition_canonical_task(
                        req.task_id, "CANCELLED", reason="Emergency stop active; discarding post-stop plan"
                    )
                    store.persist_lifecycle_event(
                        req.task_id, "PLANNING_ABORTED_SAFETY_STOP", {"reason": "Emergency stop latched"}
                    )
                    return OrchestrationResponse(
                        task_id=req.task_id,
                        accepted=False,
                        status="CANCELLED",
                        message="Emergency stop active; late planner output discarded",
                    )
            except ImportError:
                pass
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
        try:
            from security.safety_controller import get_safety_controller
            if get_safety_controller().is_emergency_stopped:
                return OrchestrationResponse(
                    task_id=req.task_id,
                    status="CANCELLED",
                    accepted=False,
                    plan_id=getattr(graph, "graph_id", None),
                    message="Skipped scheduling because emergency stop is latched.",
                )
        except ImportError:
            pass

        scheduler = self.get_scheduler()
        self._outcome_evaluator.record_task_stage(req.task_id, "scheduled_mono")
        done = threading.Event()
        result: List[Any] = []

        def finish(graph_result, active_graph=graph):
            try:
                should_replan = self._should_auto_replan(req, active_graph, graph_result)
            except Exception as err:
                logger.warning("[Orchestrator] Auto-replan gate check error for %s: %s", req.task_id, err)
                should_replan = False
            if should_replan:
                def _bg_replan() -> None:
                    submitted = False
                    try:
                        from security.safety_controller import get_safety_controller
                        _es_active = get_safety_controller().is_emergency_stopped
                    except ImportError:
                        _es_active = False
                    try:
                        new_graph = None if _es_active else self._build_corrective_replan(req, active_graph, graph_result)
                        if new_graph is not None and not self.is_runtime_stale() and not _es_active:
                            adm = scheduler.submit_graph(
                                new_graph,
                                request_id=f"{req.metadata.get('request_id', req.task_id)}_replan_{req.metadata.get('_replan_attempt', 1)}",
                                on_complete=lambda gr, g=new_graph: finish(gr, active_graph=g),
                            )
                            submitted = bool(getattr(adm, "accepted", False))
                    except Exception as bg_err:
                        logger.warning("[Orchestrator] Background corrective replan error for %s: %s", req.task_id, bg_err)
                    if not submitted:
                        try:
                            result.append(self._finalize_parent(req, active_graph, graph_result))
                        except Exception as fin_err:
                            from contracts.agents.orchestration import FinalTaskOutcome, FinalTaskResult
                            logger.exception("[Orchestrator] Finalization failed after replan for %s", req.task_id)
                            result.append(FinalTaskResult(
                                task_id=req.task_id,
                                session_id=req.session_id,
                                conversation_id=req.conversation_id,
                                goal=req.goal,
                                outcome=FinalTaskOutcome.FAILED,
                                summary=str(fin_err),
                            ))
                        finally:
                            done.set()

                import threading as _threading
                _threading.Thread(target=_bg_replan, name=f"sam-replan-{req.task_id}", daemon=True).start()
                return
            try:
                result.append(self._finalize_parent(req, active_graph, graph_result))
            except Exception as fin_err:
                from contracts.agents.orchestration import FinalTaskOutcome, FinalTaskResult
                logger.exception("[Orchestrator] Parent finalization failed for %s", req.task_id)
                result.append(FinalTaskResult(
                    task_id=req.task_id,
                    session_id=req.session_id,
                    conversation_id=req.conversation_id,
                    goal=req.goal,
                    outcome=FinalTaskOutcome.FAILED,
                    summary=str(fin_err),
                ))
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

    def _should_auto_replan(self, req, graph, graph_result) -> bool:
        """
        Bounded closed-loop replan gate (max_replans <= 2, default 1).
        Only triggers when `auto_replan` is requested, NO OUTCOME_UNKNOWN or
        pending confirmation exists, and at least one recovery-eligible step failed.
        """
        if not bool(req.metadata.get("auto_replan", False)) or self.is_runtime_stale():
            return False
        store = self.get_task_store()
        mem_attempt = int(req.metadata.get("_replan_attempt", 0) or 0)
        persisted_attempt = store.count_task_events(req.task_id, "CLOSED_LOOP_REPLAN_ACTIVATED")
        attempt = max(mem_attempt, persisted_attempt)
        max_replans = max(0, min(int(req.metadata.get("max_replans", 1) or 1), 2))
        if attempt >= max_replans:
            return False
        if hasattr(store, "list_modification_requests"):
            for m in (store.list_modification_requests(req.task_id) or []):
                if str(m.get("status") or "").upper() in ("PENDING", "FENCING", "REPLANNING", "VALIDATING"):
                    return False

        from orchestration.task_graph.states import TaskStatus
        from contracts.action_result import ExecutionStatus

        parent = store.get_canonical_task(req.task_id)
        if parent is None or parent.status in (
            "CANCELLED", "OUTCOME_UNKNOWN", "WAITING_FOR_USER", "WAITING_FOR_APPROVAL", "PAUSED"
        ):
            return False

        tasks = list(graph.get_all_tasks())
        for t in tasks:
            res = getattr(t, "result", None)
            es = getattr(res, "execution_status", None) if res is not None else None
            vs = getattr(res, "verification_status", None) if res is not None else None
            if (
                t.status in (TaskStatus.OUTCOME_UNKNOWN, TaskStatus.WAITING_FOR_CONFIRMATION)
                or es == ExecutionStatus.OUTCOME_UNKNOWN
                or str(es or "").upper() == "OUTCOME_UNKNOWN"
                or str(vs or "").upper() == "OUTCOME_UNKNOWN"
            ):
                return False

        failed_tasks = [t for t in tasks if t.status == TaskStatus.FAILED or not bool(getattr(t, "verified", False))]
        if not failed_tasks:
            return False
        for ft in failed_tasks:
            if ft.execution_context.get("recovery_eligible") is False:
                return False
            res = getattr(ft, "result", None)
            err_txt = str(getattr(res, "error", "") or "").lower()
            if "security violation" in err_txt or "approval rejected" in err_txt:
                return False
        return True

    def _build_corrective_replan(self, req, graph, graph_result):
        """Constructs and persists a bounded corrective replacement plan preserving verified steps."""
        from interaction.sessions.context import SessionContext, TurnContext
        from orchestration.planning.planner import Planner
        from orchestration.planning.validator import PlanValidator
        from orchestration.task_graph.states import TaskStatus
        from contracts.action_result import ActionResult

        store = self.get_task_store()
        scheduler = self.get_scheduler()
        registry = scheduler.tool_calling_layer.registry
        validator = PlanValidator(tool_registry=registry)
        planner = Planner(tool_registry=registry, validator=validator, planner_agent=self.get_planner_agent())

        tasks = list(graph.get_all_tasks())
        verified_tasks = {
            t.step_id: t
            for t in tasks
            if (
                getattr(t, "status", None) == TaskStatus.COMPLETED
                and (
                    bool(getattr(t, "verified", False))
                    or bool(getattr(getattr(t, "result", None), "verified", False))
                )
            )
        }
        verified_by_goal = {str(t.goal or "").strip().lower(): t for t in verified_tasks.values()}
        failed_tasks = [t for t in tasks if t.step_id not in verified_tasks]
        if not failed_tasks:
            return None

        first_fail = failed_tasks[0]
        fail_reason = str(
            getattr(getattr(first_fail, "result", None), "error", None)
            or getattr(getattr(first_fail, "result", None), "message", None)
            or "Verification or execution failed"
        )
        prior_plan = store.get_task_plan_by_id(graph.graph_id) or store.get_latest_task_plan(req.task_id)
        prior_data = (prior_plan or {}).get("plan_data") or graph.to_dict()
        replan_num = int(req.metadata.get("_replan_attempt", 0) or 0) + 1
        req.metadata["_replan_attempt"] = replan_num

        try:
            proposal = planner.replan(
                SessionContext(session_id=req.session_id),
                TurnContext(
                    turn_id=f"{req.task_id}_replan_{replan_num}",
                    session_id=req.session_id,
                    user_input=req.goal,
                ),
                failed_task_id=first_fail.step_id,
                error=fail_reason,
                reasoning_context={
                    "parent_task_id": req.task_id,
                    "previous_plan": prior_data,
                    "completed_steps": list(verified_tasks.keys()),
                    "constraints": [
                        *(req.metadata.get("constraints") or []),
                        f"avoid_failed_step:{first_fail.step_id}",
                    ],
                    "observations": [
                        f"Verified completed steps: {list(verified_tasks.keys())}",
                        f"Failure: {fail_reason}",
                    ],
                    "privacy_restricted": bool(
                        req.metadata.get("privacy_restricted") or req.metadata.get("privacy_sensitive")
                    ),
                },
            )
            if proposal is None:
                return None
            replacement_base = _contract_to_task_graph(validator.validate(proposal))
        except Exception as err:
            logger.warning("[Orchestrator] Closed-loop corrective replan failed for %s: %s", req.task_id, err)
            store.persist_lifecycle_event(req.task_id, "CLOSED_LOOP_REPLAN_FAILED", {"error": str(err)})
            return None

        if not replacement_base.get_all_tasks():
            return None

        latest = store.get_latest_task_plan(req.task_id)
        version = (latest["version"] + 1) if latest else 2
        plan_id = f"plan_{req.task_id}_v{version}"
        bound_graph = bind_graph_step_identities(
            replacement_base,
            parent_task_id=req.task_id,
            plan_id=plan_id,
            plan_version=version,
            session_id=req.session_id,
            correlation_id=req.metadata.get("correlation_id", req.task_id),
            conversation_id=req.conversation_id,
        )
        for child in bound_graph.get_all_tasks():
            prior_ok = verified_tasks.get(child.step_id) or verified_by_goal.get(str(child.goal or "").strip().lower())
            if prior_ok is not None:
                child.verified = True
                child.result = prior_ok.result or ActionResult(
                    success=True,
                    action=child.tool_name or child.goal,
                    data={},
                    verified=True,
                    verification_status="VERIFIED",
                    task_id=child.task_id,
                    tool_name=child.tool_name,
                )
                child.input_context["preserved_verified"] = True
                child.transition_to(TaskStatus.COMPLETED, force=True)

        bound_graph.validate()
        active_plan = store.get_active_task_plan(req.task_id) if hasattr(store, "get_active_task_plan") else None
        exp_pid = str(active_plan["plan_id"]) if active_plan else None
        exp_ver = int(active_plan["version"]) if active_plan else None
        max_replans = max(0, min(int(req.metadata.get("max_replans", 1) or 1), 2))
        ev_payload = {
            "plan_id": plan_id,
            "version": version,
            "replan_attempt": replan_num,
            "failed_step_id": first_fail.step_id,
            "preserved_steps": list(verified_tasks.keys()),
        }
        activated, act_err = store.try_activate_corrective_replan(
            task_id=req.task_id,
            plan_id=plan_id,
            version=version,
            plan_data=bound_graph.to_dict(),
            max_replans=max_replans,
            expected_active_plan_id=exp_pid,
            expected_active_version=exp_ver,
            event_payload=ev_payload,
        )
        if not activated:
            logger.warning("[Orchestrator] Corrective replan rejected atomically for %s: %s", req.task_id, act_err)
            return None
        return bound_graph

    def reconcile_outcome_unknown(
        self,
        task_id: str,
        *,
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Follow-up read-only reconciliation for a parent task in OUTCOME_UNKNOWN.
        Invokes VerifierAgent.verify() without re-executing external side effects,
        persists VERIFICATION_REPORT evidence, and transitions canonical state cleanly.
        """
        from contracts.agents.execution import StepExecutionReport, ExecutionOutcome
        from contracts.agents.verification import VerificationRequest, VerificationOutcome
        from contracts.agents.orchestration import FinalTaskOutcome, FinalTaskResult

        store = self.get_task_store()
        parent = store.get_canonical_task(task_id)
        if not parent:
            return {"task_id": task_id, "status": "NOT_FOUND", "reconciled": False, "message": "Task not found."}
        if session_id and parent.session_id and session_id != parent.session_id:
            return {"task_id": task_id, "status": "REJECTED", "reconciled": False, "message": "Session mismatch."}
        if parent.status != "OUTCOME_UNKNOWN":
            return {
                "task_id": task_id,
                "status": parent.status,
                "reconciled": parent.status == "COMPLETED",
                "message": f"Task is in {parent.status} state.",
            }

        plan = (
            (store.get_active_task_plan(task_id) if hasattr(store, "get_active_task_plan") else None)
            or store.get_latest_task_plan(task_id)
        )
        if not plan or not isinstance((plan.get("plan_data") or {}).get("tasks"), list):
            return {"task_id": task_id, "status": "OUTCOME_UNKNOWN", "reconciled": False, "message": "No plan found."}

        events = store.get_task_events(task_id, limit=100000)
        all_reports = {
            e["payload"]["child_task_id"]: e["payload"]["report"]
            for e in events
            if e["event_type"] == "EXECUTION_REPORT" and e["payload"].get("plan_id") == plan["plan_id"]
        }
        verifications = {
            e["payload"].get("child_task_id"): e["payload"].get("report")
            for e in events
            if e["event_type"] == "VERIFICATION_REPORT" and e["payload"].get("plan_id") == plan["plan_id"]
        }
        verifier = self.get_verifier_agent()
        step_outcomes: Dict[str, str] = {}
        reconciled_any = False

        for step in plan["plan_data"]["tasks"]:
            cid = step["task_id"]
            existing_ver = verifications.get(cid)
            if isinstance(existing_ver, dict) and existing_ver.get("outcome") == "VERIFIED":
                step_outcomes[cid] = "VERIFIED"
                continue
            raw_rep = all_reports.get(cid)
            if raw_rep:
                exec_rep = StepExecutionReport.from_dict(raw_rep)
            else:
                exec_rep = StepExecutionReport(
                    task_id=cid,
                    step_id=step["step_id"],
                    attempt_id=f"reconcile_{cid}",
                    tool_name=step.get("tool_name") or "",
                    outcome=ExecutionOutcome.OUTCOME_UNKNOWN,
                    error_message="Interrupted or uncertain execution requiring read-only reconciliation",
                )
            ver_req = VerificationRequest(
                task_id=cid,
                step_id=step["step_id"],
                attempt_id=exec_rep.attempt_id,
                plan_id=plan["plan_id"],
                tool_name=step.get("tool_name") or exec_rep.tool_name,
                original_objective=step.get("goal") or parent.goal,
                expected_postconditions=list((step.get("input_context") or {}).get("expected_postconditions") or []),
                execution_report=exec_rep,
                metadata={"parameters": dict(step.get("tool_arguments") or {}), "reconciliation": True},
            )
            v_rep = verifier.verify(ver_req)
            step_outcomes[cid] = v_rep.outcome.value
            store.persist_lifecycle_event(
                task_id,
                "VERIFICATION_REPORT",
                {"plan_id": plan["plan_id"], "child_task_id": cid, "report": v_rep.model_dump(mode="json")},
            )
            if v_rep.outcome in (VerificationOutcome.VERIFIED, VerificationOutcome.FAILED):
                reconciled_any = True

        verified_ids = [cid for cid, out in step_outcomes.items() if out == "VERIFIED"]
        failed_ids = [cid for cid, out in step_outcomes.items() if out == "FAILED"]
        unknown_ids = [cid for cid, out in step_outcomes.items() if out in ("OUTCOME_UNKNOWN", "INCONCLUSIVE")]

        if unknown_ids:
            new_outcome = FinalTaskOutcome.OUTCOME_UNKNOWN
            target_state = "OUTCOME_UNKNOWN"
        elif verified_ids and not failed_ids:
            new_outcome = FinalTaskOutcome.COMPLETED
            target_state = "COMPLETED"
        elif verified_ids and failed_ids:
            new_outcome = FinalTaskOutcome.PARTIALLY_COMPLETED
            target_state = "PARTIALLY_COMPLETED"
        else:
            new_outcome = FinalTaskOutcome.FAILED
            target_state = "FAILED"

        if target_state != "OUTCOME_UNKNOWN":
            store.transition_canonical_task(task_id, "VERIFYING", from_state="OUTCOME_UNKNOWN", reason="Read-only reconciliation")
            final_res = FinalTaskResult(
                task_id=task_id,
                session_id=parent.session_id,
                conversation_id=parent.conversation_id,
                goal=parent.goal,
                outcome=new_outcome,
                summary=f"Read-only reconciliation resolved status to {target_state}.",
                completed_steps=verified_ids,
                failed_steps=failed_ids,
            )
            store.transition_canonical_task(
                task_id,
                target_state,
                from_state="VERIFYING",
                reason=final_res.summary,
                updates={"recovery_state": {"final_result": final_res.to_dict()}},
            )
        return {
            "task_id": task_id,
            "status": target_state,
            "reconciled": bool(reconciled_any and not unknown_ids),
            "step_outcomes": step_outcomes,
        }

    def plan_task_graph(
        self,
        command: str,
        session_id: str = "default_session",
        request_id: Optional[str] = None,
        *,
        constraints: Optional[List[str]] = None,
        variables: Optional[Dict[str, Any]] = None,
        reasoning_context: Optional[Any] = None,
    ):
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
            constraints=constraints,
            variables=variables,
            reasoning_context=reasoning_context,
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
