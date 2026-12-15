"""
Canonical Live Plan Modification, Supersession & Continuation Coordinator (Phase 9E).
orchestration/lifecycle/modification_coordinator.py

Owns durable plan versioning, atomic fencing/supersession, in-flight attempt
settlement, completed-effect reconciliation, obsolete approval invalidation,
replacement plan validation/binding, and semantic task continuation.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from contracts.action_result import ActionResult
from contracts.agents.orchestration import (
    ModificationStatus,
    ReconciledStepRecord,
    StepDisposition,
    TaskModificationRequest,
    TaskModificationResult,
)
from orchestration.planning.graph_builder import (
    bind_graph_step_identities,
    contract_to_task_graph,
)
from orchestration.task_graph.states import TaskStatus
from orchestration.task_graph.task_graph import TaskGraph

logger = logging.getLogger(__name__)

_NON_MODIFIABLE_TERMINAL_STATES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "EXPIRED"})


def _emit_lifecycle_event(
    event_name: str,
    task_id: str,
    session_id: str,
    payload: Dict[str, Any],
    *,
    correlation_id: Optional[str] = None,
) -> None:
    """Best-effort SystemEvent emission onto canonical events runtime state."""
    try:
        from core.system_events import SystemEvent, SystemEventType, emit_event

        event_type = getattr(SystemEventType, event_name, None)
        if event_type is None:
            return
        emit_event(
            SystemEvent(
                event_type=event_type,
                source="modification_coordinator",
                session_id=session_id,
                task_id=task_id,
                correlation_id=correlation_id or task_id,
                payload=dict(payload or {}),
            )
        )
    except Exception:
        pass


def _extract_value_replacements(text: str) -> List[Tuple[str, str]]:
    """Extracts conservative `(new, old)` phrase pairs from `'X instead of Y'` text."""
    pairs: List[Tuple[str, str]] = []
    for match in re.finditer(
        r"\b([A-Za-z0-9_.\- ]{2,40}?)\s+instead\s+of\s+([A-Za-z0-9_.\- ]{2,40}?)(?:[.,;]|$)",
        text or "",
        re.IGNORECASE,
    ):
        new_val = match.group(1).strip().lower()
        old_val = match.group(2).strip().lower()
        if new_val and old_val and new_val != old_val:
            pairs.append((new_val, old_val))
    return pairs


class PlanModificationCoordinator:
    """
    Coordinates live task modification, supersession, bounded attempt
    settlement, and semantic continuation across TaskStateStore,
    DeterministicScheduler, ApprovalManager, and Planner.
    """

    MAX_SETTLEMENT_WORKERS = 2
    MAX_PENDING_SETTLEMENTS = 8
    MAX_SETTLEMENT_WAIT_SECONDS = 30.0

    def __init__(
        self,
        *,
        get_task_store: Callable[[], Any],
        get_scheduler: Callable[[], Any],
        get_approval_manager: Callable[[], Any],
        get_pending_manager: Callable[[], Any],
        get_planner_agent_fn: Optional[Callable[[], Any]] = None,
        schedule_parent_fn: Optional[Callable[..., Any]] = None,
        plan_task_graph_fn: Optional[Callable[..., Any]] = None,
        settlement_timeout_override: Optional[float] = None,
        is_runtime_stale_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._get_task_store = get_task_store
        self._get_scheduler = get_scheduler
        self._get_approval_manager = get_approval_manager
        self._get_pending_manager = get_pending_manager
        self._get_planner_agent_fn = get_planner_agent_fn
        self._schedule_parent_fn = schedule_parent_fn
        self._plan_task_graph_fn = plan_task_graph_fn
        self._is_runtime_stale_fn = is_runtime_stale_fn
        self._lock = threading.RLock()
        self._settlement_executor = ThreadPoolExecutor(
            max_workers=self.MAX_SETTLEMENT_WORKERS,
            thread_name_prefix="sam-mod-settle",
        )
        self._settlement_slots = threading.BoundedSemaphore(self.MAX_PENDING_SETTLEMENTS)
        self._active_settlements: Dict[str, threading.Event] = {}
        self._shutdown = False
        self._shutdown_event = threading.Event()
        self._settlement_max_wait = (
            float(settlement_timeout_override)
            if settlement_timeout_override is not None
            else self.MAX_SETTLEMENT_WAIT_SECONDS
        )

    @property
    def is_shutdown(self) -> bool:
        with self._lock:
            return bool(self._shutdown)

    def _is_runtime_stale_or_shutdown(self) -> bool:
        """Return True if coordinator is shut down or belongs to an older AppRuntime generation."""
        if self.is_shutdown or self._shutdown_event.is_set():
            return True
        if self._is_runtime_stale_fn is not None:
            try:
                return bool(self._is_runtime_stale_fn())
            except Exception:
                return True
        return False

    @staticmethod
    def _clear_scheduler_parent_fence(scheduler: Any, parent_task_id: str) -> None:
        if scheduler is not None and hasattr(scheduler, "clear_parent_fence"):
            try:
                scheduler.clear_parent_fence(parent_task_id)
            except Exception:
                pass

    def shutdown(self, wait: bool = False) -> None:
        """Stops bounded settlement workers immediately and prevents late activations."""
        with self._lock:
            self._shutdown = True
            self._shutdown_event.set()
            active_events = list(self._active_settlements.values())
        for ev in active_events:
            ev.set()
        try:
            self._settlement_executor.shutdown(wait=wait, cancel_futures=True)
        except Exception:
            pass

    def get_settlement_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active_settlements": len(self._active_settlements),
                "max_pending_settlements": self.MAX_PENDING_SETTLEMENTS,
                "max_settlement_workers": self.MAX_SETTLEMENT_WORKERS,
                "is_shutdown": self._shutdown,
            }

    # ------------------------------------------------------------------
    # Public Entry Points
    # ------------------------------------------------------------------

    def modify_task_detailed(
        self,
        request: Optional[TaskModificationRequest] = None,
        *,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        updated_goal: Optional[str] = None,
        variable_updates: Optional[Dict[str, Any]] = None,
        constraints: Optional[List[str]] = None,
        reason: str = "User task modification",
        trusted_source: str = "TEXT",
        correlation_id: Optional[str] = None,
        wait_for_settlement_seconds: float = 0.2,
    ) -> TaskModificationResult:
        """
        Safely modifies a live, waiting, paused, or idle non-terminal task.

        Enforces:
        - Session ownership & terminal / OUTCOME_UNKNOWN rejection
        - Atomic compare-and-set admission & fencing of prior plan
        - Revocation of obsolete pending/granted approvals
        - Bounded settlement wait (returning WAITING_FOR_SETTLEMENT cleanly
          when in-flight work must finish first before planning/activating v_next)
        - Reconciled preservation of verified completed steps
        - Deterministic validation & atomic activation of v_next
        """
        if request is None:
            if not task_id:
                raise ValueError("task_id or request is required")
            constraint_list = list(constraints) if isinstance(constraints, list) else (
                [str(constraints)] if constraints else []
            )
            mod_req = TaskModificationRequest(
                parent_task_id=task_id,
                session_id=session_id or "",
                turn_id=turn_id,
                updated_goal=updated_goal,
                updated_parameters=dict(variable_updates or {}),
                updated_constraints=constraint_list,
                reason=reason,
                trusted_source=trusted_source,
                correlation_id=correlation_id or task_id,
                settlement_timeout_seconds=max(0.0, float(wait_for_settlement_seconds)),
            )
        else:
            mod_req = request

        target_tid = mod_req.parent_task_id
        if self._is_runtime_stale_or_shutdown():
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=mod_req.session_id or "default_session",
                status=ModificationStatus.REJECTED,
                error_code="RUNTIME_SHUTDOWN",
                message="Runtime is shutting down or superseded; modification rejected.",
            )
        store = self._get_task_store()
        scheduler = self._get_scheduler()
        task = store.get_canonical_task(target_tid)
        if not task:
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=mod_req.session_id or "default_session",
                status=ModificationStatus.REJECTED,
                error_code="TASK_NOT_FOUND",
                message="Task not found.",
            )

        effective_session_id = mod_req.session_id or task.session_id
        if mod_req.session_id and task.session_id and mod_req.session_id != task.session_id:
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.REJECTED,
                error_code="REJECTED_SESSION_MISMATCH",
                message="Modification rejected: caller session does not own task.",
            )

        if task.status in _NON_MODIFIABLE_TERMINAL_STATES:
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.REJECTED,
                error_code="TASK_TERMINAL",
                message=f"Task in terminal status '{task.status}' cannot be modified.",
            )

        attempts = self._collect_all_attempts(target_tid)
        if task.status == "OUTCOME_UNKNOWN" or any(
            str(a.get("status", "")).upper() == "OUTCOME_UNKNOWN" for a in attempts
        ):
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.BLOCKED_BY_UNCERTAINTY,
                blocked_by_uncertainty=True,
                error_code="OUTCOME_UNKNOWN",
                message="Task has an unconfirmed external outcome and cannot be modified safely.",
            )

        prior_plan = (
            store.get_active_task_plan(target_tid)
            or store.get_latest_task_plan(target_tid)
        )
        prior_plan_id = prior_plan["plan_id"] if prior_plan else task.active_plan_id
        prior_version = int(
            (prior_plan["version"] if prior_plan else task.active_plan_version) or 0
        )

        # Compute effective goal & merged variable delta cleanly
        merged_vars = dict(task.variables or {})
        merged_vars.update(dict(mod_req.updated_parameters or {}))
        effective_goal = (mod_req.updated_goal or "").strip() or self._derive_updated_goal(
            task.goal,
            mod_req.updated_parameters,
            mod_req.reason,
        )

        # Idempotent replay & conflicting reuse integrity check (WP5)
        existing_mod = store.get_modification_request(mod_req.modification_request_id)
        if existing_mod:
            prev_req = existing_mod.get("request_json") if isinstance(existing_mod.get("request_json"), dict) else {}
            prev_tid = str(existing_mod.get("task_id") or "")
            prev_sid = str(existing_mod.get("session_id") or "")
            in_digest = store._compute_modification_digest(
                parent_task_id=target_tid,
                session_id=effective_session_id,
                payload={
                    "updated_goal": effective_goal,
                    "updated_parameters": dict(mod_req.updated_parameters or {}),
                    "updated_constraints": list(mod_req.updated_constraints or []),
                    "reason": mod_req.reason,
                },
            )
            stored_digest = str(prev_req.get("_request_digest") or "")
            if not stored_digest and prev_req:
                stored_digest = store._compute_modification_digest(
                    parent_task_id=prev_tid,
                    session_id=prev_sid,
                    payload=prev_req,
                )
            if (
                prev_tid != target_tid
                or (effective_session_id and prev_sid and prev_sid != effective_session_id)
                or (stored_digest and stored_digest != in_digest)
            ):
                return TaskModificationResult(
                    modification_request_id=mod_req.modification_request_id,
                    parent_task_id=target_tid,
                    session_id=effective_session_id,
                    status=ModificationStatus.REJECTED,
                    prior_plan_id=prior_plan_id,
                    prior_plan_version=prior_version,
                    error_code="IDEMPOTENCY_KEY_CONFLICT",
                    message=(
                        f"Modification request ID '{mod_req.modification_request_id}' "
                        "reused with conflicting payload, task, or session."
                    ),
                )
            prev_res = existing_mod.get("result_payload") or existing_mod.get("result_json")
            if isinstance(prev_res, dict) and prev_res.get("modification_request_id") == mod_req.modification_request_id:
                prev = dict(prev_res)
                prev["idempotent_replay"] = True
                return TaskModificationResult.model_validate(prev)
            cur_status_str = str(existing_mod.get("status") or "ACCEPTED").upper()
            mapped_status = (
                ModificationStatus.WAITING_FOR_SETTLEMENT
                if cur_status_str == "WAITING_FOR_SETTLEMENT"
                else ModificationStatus.ACCEPTED
            )
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=mapped_status,
                accepted=True,
                idempotent_replay=True,
                prior_plan_id=prior_plan_id,
                prior_plan_version=prior_version,
                waiting_for_settlement=(mapped_status == ModificationStatus.WAITING_FOR_SETTLEMENT),
                message="Duplicate modification request returned existing in-progress state.",
            )

        admit_payload = mod_req.to_dict()
        admit_payload["session_id"] = effective_session_id
        admit_payload["updated_goal"] = effective_goal
        admit_payload["prior_status"] = task.status

        expected_plan_id = (
            mod_req.expected_plan_id if mod_req.expected_plan_id is not None else prior_plan_id
        )
        expected_plan_version = (
            mod_req.expected_plan_version if mod_req.expected_plan_version is not None else prior_version
        )
        expected_context_version = (
            mod_req.expected_context_version if mod_req.expected_context_version is not None else task.context_version
        )

        # Reserve settlement capacity BEFORE durable admission when an active step is already
        # running and non-blocking async settlement will be needed, so capacity exhaustion never
        # leaves an unmodified running parent stranded in a fenced state.
        pre_acquired_slot = False
        if self._has_active_in_flight(target_tid) and not mod_req.wait_for_settlement:
            if not self._settlement_slots.acquire(blocking=False):
                return TaskModificationResult(
                    modification_request_id=mod_req.modification_request_id,
                    parent_task_id=target_tid,
                    session_id=effective_session_id,
                    status=ModificationStatus.REJECTED,
                    accepted=False,
                    prior_plan_id=prior_plan_id,
                    prior_plan_version=prior_version,
                    waiting_for_settlement=False,
                    error_code="SETTLEMENT_CAPACITY_EXCEEDED",
                    message=(
                        f"Maximum concurrent settlement capacity ({self.MAX_PENDING_SETTLEMENTS}) "
                        "reached before durable admission; active plan left intact."
                    ),
                )
            pre_acquired_slot = True

        handoff_to_worker = False
        try:
            admission = store.admit_modification_and_fence_tx(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                expected_plan_id=expected_plan_id,
                expected_plan_version=expected_plan_version,
                expected_context_version=expected_context_version,
                request_payload=admit_payload,
            )
            if not admission.get("admitted"):
                if admission.get("idempotent_replay") and isinstance(admission.get("stored_result"), dict) and admission["stored_result"].get("modification_request_id"):
                    prev = dict(admission["stored_result"])
                    prev["idempotent_replay"] = True
                    return TaskModificationResult.model_validate(prev)
                if admission.get("conflict") or admission.get("error_code") == "IDEMPOTENCY_KEY_CONFLICT":
                    return TaskModificationResult(
                        modification_request_id=mod_req.modification_request_id,
                        parent_task_id=target_tid,
                        session_id=effective_session_id,
                        status=ModificationStatus.REJECTED,
                        prior_plan_id=prior_plan_id,
                        prior_plan_version=prior_version,
                        error_code="IDEMPOTENCY_KEY_CONFLICT",
                        message=str(admission.get("message") or "Modification request ID reused with conflicting payload."),
                    )
                _emit_lifecycle_event(
                    "ORCHESTRATOR_MODIFICATION_REJECTED",
                    target_tid,
                    effective_session_id,
                    {
                        "modification_request_id": mod_req.modification_request_id,
                        "error": admission.get("error") or admission.get("error_code"),
                    },
                    correlation_id=mod_req.correlation_id or target_tid,
                )
                return TaskModificationResult(
                    modification_request_id=mod_req.modification_request_id,
                    parent_task_id=target_tid,
                    session_id=effective_session_id,
                    status=ModificationStatus.VERSION_CONFLICT,
                    prior_plan_id=prior_plan_id,
                    prior_plan_version=prior_version,
                    error_code=str(admission.get("error_code") or "CONCURRENT_MODIFICATION_CONFLICT"),
                    message=str(admission.get("message") or "Concurrent modification or version conflict."),
                )

            _emit_lifecycle_event(
                "ORCHESTRATOR_MODIFICATION_ADMITTED",
                target_tid,
                effective_session_id,
                {
                    "modification_request_id": mod_req.modification_request_id,
                    "prior_plan_id": prior_plan_id,
                    "prior_plan_version": prior_version,
                },
                correlation_id=mod_req.correlation_id or target_tid,
            )
            _emit_lifecycle_event(
                "ORCHESTRATOR_PLAN_FENCED",
                target_tid,
                effective_session_id,
                {
                    "modification_request_id": mod_req.modification_request_id,
                    "fenced_plan_id": prior_plan_id,
                    "fenced_plan_version": prior_version,
                },
                correlation_id=mod_req.correlation_id or target_tid,
            )

            # Immediately fence scheduler & cancel not-yet-invoked steps on prior graph
            fenced_step_ids: List[str] = []
            if scheduler is not None:
                try:
                    fence_info = scheduler.fence_parent_plan(
                        target_tid,
                        plan_id=prior_plan_id,
                        reason=mod_req.reason,
                    )
                    if isinstance(fence_info, dict):
                        fenced_step_ids = list(fence_info.get("cancelled_steps") or [])
                except Exception as fence_exc:
                    logger.debug(f"[ModificationCoordinator] Scheduler fence error: {fence_exc}")

            # Immediately revoke obsolete pending/granted approvals for prior plan
            revoked_ids = self._revoke_prior_plan_approvals(
                task_id=target_tid,
                prior_plan_id=prior_plan_id,
                prior_version=prior_version,
                session_id=effective_session_id,
                reason=f"Plan superseded by modification {mod_req.modification_request_id}",
                correlation_id=mod_req.correlation_id or target_tid,
            )
            self._clear_pending_interactions_for_task(target_tid, effective_session_id)

            # Event-driven bounded settlement wait if any attempt for prior plan is still running
            settle_timeout = float(mod_req.settlement_timeout_seconds) if mod_req.wait_for_settlement else 0.0
            if self._has_active_in_flight(target_tid) and settle_timeout > 0.0 and not self.is_shutdown:
                init_wake = threading.Event()
                if scheduler is not None and hasattr(scheduler, "register_settlement_waiter"):
                    scheduler.register_settlement_waiter(target_tid, init_wake)
                try:
                    deadline = time.monotonic() + settle_timeout
                    while not self.is_shutdown and self._has_active_in_flight(target_tid):
                        rem = deadline - time.monotonic()
                        if rem <= 0.0:
                            break
                        init_wake.wait(timeout=min(0.1, rem))
                        init_wake.clear()
                finally:
                    if scheduler is not None and hasattr(scheduler, "unregister_settlement_waiter"):
                        scheduler.unregister_settlement_waiter(target_tid, init_wake)

            if self._has_active_in_flight(target_tid):
                if not pre_acquired_slot and not self._settlement_slots.acquire(blocking=False):
                    if scheduler is not None and hasattr(scheduler, "clear_parent_fence"):
                        try:
                            scheduler.clear_parent_fence(target_tid)
                        except Exception:
                            pass
                    cap_res = TaskModificationResult(
                        modification_request_id=mod_req.modification_request_id,
                        parent_task_id=target_tid,
                        session_id=effective_session_id,
                        status=ModificationStatus.REJECTED,
                        accepted=False,
                        prior_plan_id=prior_plan_id,
                        prior_plan_version=prior_version,
                        waiting_for_settlement=False,
                        invalidated_approval_ids=list(revoked_ids),
                        fenced_step_ids=fenced_step_ids,
                        error_code="SETTLEMENT_CAPACITY_EXCEEDED",
                        message=(
                            f"Maximum concurrent settlement capacity ({self.MAX_PENDING_SETTLEMENTS}) "
                            "reached; modification rejected safely with recoverable waiting state."
                        ),
                    )
                    store.record_modification_outcome_tx(
                        modification_request_id=mod_req.modification_request_id,
                        parent_task_id=target_tid,
                        status="REJECTED",
                        next_parent_status="WAITING_FOR_USER",
                        clear_fence=True,
                        waiting_reason="Settlement capacity saturated",
                        resumable=True,
                        result_payload=cap_res.to_dict(),
                        event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
                    )
                    return cap_res

                settling_result = TaskModificationResult(
                    modification_request_id=mod_req.modification_request_id,
                    parent_task_id=target_tid,
                    session_id=effective_session_id,
                    status=ModificationStatus.WAITING_FOR_SETTLEMENT,
                    accepted=True,
                    prior_plan_id=prior_plan_id,
                    prior_plan_version=prior_version,
                    waiting_for_settlement=True,
                    invalidated_approval_ids=list(revoked_ids),
                    fenced_step_ids=fenced_step_ids,
                    message="Waiting for active in-flight attempt to settle before activating replacement plan.",
                )
                store.record_modification_outcome_tx(
                    modification_request_id=mod_req.modification_request_id,
                    parent_task_id=target_tid,
                    status="WAITING_FOR_SETTLEMENT",
                    next_parent_status=None,
                    clear_fence=False,
                    result_payload=settling_result.to_dict(),
                    event_type="ORCHESTRATOR_MODIFICATION_SETTLING",
                )
                _emit_lifecycle_event(
                    "ORCHESTRATOR_MODIFICATION_SETTLING",
                    target_tid,
                    effective_session_id,
                    settling_result.to_dict(),
                    correlation_id=mod_req.correlation_id or target_tid,
                )
                handoff_to_worker = True
                pre_acquired_slot = False
                self._spawn_settlement_worker(
                    mod_req=mod_req,
                    effective_session_id=effective_session_id,
                    effective_goal=effective_goal,
                    merged_vars=merged_vars,
                    prior_status=task.status,
                    prior_plan=prior_plan,
                    prior_plan_id=prior_plan_id,
                    prior_version=prior_version,
                    revoked_ids=revoked_ids,
                    fenced_step_ids=fenced_step_ids,
                    slot_pre_acquired=True,
                )
                return settling_result

            return self._finalize_modification_after_settlement(
                mod_req=mod_req,
                effective_session_id=effective_session_id,
                effective_goal=effective_goal,
                merged_vars=merged_vars,
                prior_status=task.status,
                prior_plan=prior_plan,
                prior_plan_id=prior_plan_id,
                prior_version=prior_version,
                revoked_ids=revoked_ids,
                fenced_step_ids=fenced_step_ids,
            )
        finally:
            if pre_acquired_slot and not handoff_to_worker:
                try:
                    self._settlement_slots.release()
                except ValueError:
                    pass

    def modify_task(
        self,
        task_id: str,
        variable_updates: Dict[str, Any],
        reason: str = "User task modification",
        session_id: Optional[str] = None,
    ) -> bool:
        """Boolean compatibility wrapper around modify_task_detailed()."""
        res = self.modify_task_detailed(
            task_id=task_id,
            session_id=session_id,
            variable_updates=variable_updates,
            reason=reason,
        )
        return bool(res.accepted)

    def replan_task(
        self,
        task_id: str,
        reason: str,
        failed_step_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Safely replans a live or paused task atomically using the same
        versioning, fencing, approval revocation, and replacement pipeline.
        """
        store = self._get_task_store()
        task = store.get_canonical_task(task_id)
        if not task or task.status in _NON_MODIFIABLE_TERMINAL_STATES or task.status == "OUTCOME_UNKNOWN":
            return None

        updates = dict(task.variables or {})
        if failed_step_id:
            updates["failed_step_id"] = failed_step_id

        res = self.modify_task_detailed(
            task_id=task_id,
            session_id=session_id or task.session_id,
            updated_goal=task.goal,
            variable_updates=updates,
            constraints=[f"avoid_failed_step:{failed_step_id}"] if failed_step_id else [],
            reason=reason,
            trusted_source="replan",
        )
        if not res.accepted or not res.active_plan_id:
            return None
        plan = store.get_task_plan_by_id(res.active_plan_id) or store.get_latest_task_plan(task_id)
        if not plan:
            return None
        return {
            "task_id": task_id,
            "plan_id": res.active_plan_id,
            "version": res.active_plan_version or plan.get("version"),
            "status": plan.get("status", "VALIDATED"),
            "modification_status": res.status.value,
        }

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
        """
        Resumes or continues an existing non-terminal task deterministically.
        Never restarts completed verified steps and never bypasses pending approval
        or OUTCOME_UNKNOWN safety gates.
        """
        store = self._get_task_store()
        scheduler = self._get_scheduler()
        task = store.get_canonical_task(task_id)
        if not task:
            return {
                "accepted": False,
                "task_id": task_id,
                "status": "NOT_FOUND",
                "code": "NO_ACTIVE_TASK",
                "message": "There is no active task to continue.",
            }

        if session_id and task.session_id and session_id != task.session_id:
            return {
                "accepted": False,
                "task_id": task_id,
                "status": "REJECTED",
                "code": "REJECTED_SESSION_MISMATCH",
                "message": "Task belongs to another session.",
            }

        if task.status in _NON_MODIFIABLE_TERMINAL_STATES:
            return {
                "accepted": False,
                "task_id": task_id,
                "status": task.status,
                "code": "TASK_TERMINAL",
                "message": f"Task '{task.goal}' has already reached {task.status.lower()} state.",
            }

        attempts = self._collect_all_attempts(task_id)
        if task.status == "OUTCOME_UNKNOWN" or any(
            str(a.get("status", "")).upper() == "OUTCOME_UNKNOWN" for a in attempts
        ):
            return {
                "accepted": False,
                "task_id": task_id,
                "status": "OUTCOME_UNKNOWN",
                "code": "OUTCOME_UNKNOWN_BLOCKED",
                "message": "Cannot continue automatically because the previous external action has an uncertain outcome.",
            }

        if task.modification_pending:
            return {
                "accepted": False,
                "task_id": task_id,
                "status": task.status,
                "code": "MODIFICATION_SETTLING",
                "message": "A plan update is settling; continuing once replacement plan activates.",
            }

        if task.status == "WAITING_FOR_APPROVAL":
            am = self._get_approval_manager()
            approvals = (
                am.get_approvals_for_parent_or_task(task_id)
                if hasattr(am, "get_approvals_for_parent_or_task")
                else am.list_pending_approvals(parent_task_id=task_id)
            )
            granted = [a for a in approvals if a.get("status") == "APPROVED"]
            pending = [a for a in approvals if a.get("status") == "PENDING"]
            if pending:
                return {
                    "accepted": False,
                    "task_id": task_id,
                    "status": "WAITING_FOR_APPROVAL",
                    "code": "APPROVAL_STILL_REQUIRED",
                    "message": "Approval is still required before continuing this task.",
                }
            if not granted:
                return {
                    "accepted": False,
                    "task_id": task_id,
                    "status": "WAITING_FOR_APPROVAL",
                    "code": "NO_ACTIVE_APPROVAL",
                    "message": "Waiting for approval confirmation before continuing.",
                }

        active_plan = store.get_active_task_plan(task_id)
        if task.status == "WAITING_FOR_USER":
            if active_plan and not task.pending_question:
                pass
            else:
                return {
                    "accepted": False,
                    "task_id": task_id,
                    "status": "WAITING_FOR_USER",
                    "code": "CLARIFICATION_REQUIRED",
                    "message": task.pending_question or "Clarification is still required before continuing.",
                }

        if not active_plan:
            return {
                "accepted": False,
                "task_id": task_id,
                "status": task.status,
                "code": "NO_ACTIVE_PLAN",
                "message": "No active plan exists to continue.",
            }

        active_plan_id = active_plan["plan_id"]
        if scheduler is not None:
            graph = scheduler.inspect_graph(active_plan_id) if hasattr(scheduler, "inspect_graph") else None
            if graph is not None:
                if task.status == "PAUSED" and hasattr(scheduler, "resume_parent_task"):
                    scheduler.resume_parent_task(task_id)
                store.transition_canonical_task(
                    task_id,
                    "RUNNING",
                    from_state=task.status if task.status in ("PAUSED", "WAITING_FOR_USER", "WAITING_FOR_APPROVAL") else None,
                    reason="Semantic continuation requested",
                )
                return {
                    "accepted": True,
                    "task_id": task_id,
                    "plan_id": active_plan_id,
                    "status": "RUNNING",
                    "code": "RESUMED_ACTIVE_GRAPH",
                    "message": f"Continuing '{task.goal}'.",
                }

        reconstructed = self._reconstruct_active_graph(task, active_plan, attempts)
        if reconstructed is not None and self._schedule_parent_fn is not None:
            if scheduler is not None:
                try:
                    scheduler.clear_parent_fence(task_id)
                except Exception:
                    pass
            store.transition_canonical_task(
                task_id,
                "RUNNING",
                reason="Resuming active validated plan",
            )
            sched_res = self._schedule_parent_for_task(
                task=store.get_canonical_task(task_id) or task,
                bound_graph=reconstructed,
                turn_id=turn_id,
                wait_for_completion=wait_for_completion,
                timeout=timeout,
            )
            return {
                "accepted": True,
                "task_id": task_id,
                "plan_id": active_plan_id,
                "status": "RUNNING",
                "code": "SCHEDULED_ACTIVE_PLAN",
                "message": f"Continuing '{task.goal}'.",
                "schedule_result": sched_res,
            }

        return {
            "accepted": True,
            "task_id": task_id,
            "plan_id": active_plan_id,
            "status": task.status,
            "code": "ALREADY_ACTIVE",
            "message": f"Continuing '{task.goal}'.",
        }

    def resolve_modification_clarification(
        self,
        *,
        task_id: str,
        session_id: str,
        clarification_answer: str,
        turn_id: str = "",
        correlation_id: Optional[str] = None,
    ) -> TaskModificationResult:
        """
        Resumes a task awaiting modification clarification (`pending_modification_id` set,
        obsolete prior plan kept fenced) using the user's clarification answer.
        """
        store = self._get_task_store()
        task = store.get_canonical_task(task_id)
        if not task:
            return TaskModificationResult(
                modification_request_id="",
                parent_task_id=task_id,
                session_id=session_id or "default_session",
                status=ModificationStatus.REJECTED,
                error_code="TASK_NOT_FOUND",
                message="Task not found for modification clarification.",
            )
        if session_id and task.session_id and session_id != task.session_id:
            return TaskModificationResult(
                modification_request_id="",
                parent_task_id=task_id,
                session_id=session_id,
                status=ModificationStatus.REJECTED,
                error_code="REJECTED_SESSION_MISMATCH",
                message="Clarification rejected: caller session does not own task.",
            )

        pending_mod_id = str(getattr(task, "pending_modification_id", "") or "")
        orig_mod = store.get_modification_request(pending_mod_id) if pending_mod_id else None
        orig_req = (orig_mod.get("request_json") if isinstance(orig_mod, dict) else {}) or {}
        orig_params = dict(orig_req.get("updated_parameters") or {})
        orig_reason = str(orig_req.get("reason") or "")
        orig_goal = str(orig_req.get("updated_goal") or task.goal or "")
        clean_ans = (clarification_answer or "").strip().rstrip(".!?")

        merged_params = dict(task.variables or {})
        merged_params.update(orig_params)
        if clean_ans:
            merged_params.pop("missing_parameter", None)
            if re.search(r"\borigin\b|\bfrom\b", orig_reason, re.IGNORECASE):
                merged_params["origin"] = clean_ans
            elif re.search(r"\brecipient\b|\bcontact\b", orig_reason, re.IGNORECASE):
                merged_params["recipient"] = clean_ans
            elif re.search(r"\bquery\b|\btopic\b", orig_reason, re.IGNORECASE):
                merged_params["query"] = clean_ans
            elif re.search(r"\bdestination\b|\bcity\b|\bto\b", orig_reason + " " + orig_goal, re.IGNORECASE) or "destination" in merged_params or "bus" in orig_goal.lower():
                merged_params["destination"] = clean_ans
            else:
                merged_params["target_override"] = clean_ans

        # Synthesize explicit replacement goal carrying the resolved clarification cleanly
        base_goal = re.sub(r"\s*\(updated:\s*missing_parameter=[^)]+\)", "", orig_goal).strip() or (task.goal or "")
        if clean_ans:
            if re.search(r"\bto\s+[A-Za-z0-9_.\- ]+$", base_goal, re.IGNORECASE):
                new_goal = re.sub(r"\bto\s+[A-Za-z0-9_.\- ]+$", f"to {clean_ans}", base_goal, flags=re.IGNORECASE)
            elif "destination" in merged_params:
                old_dest = str((task.variables or {}).get("destination") or "").strip()
                if old_dest and old_dest.lower() in base_goal.lower():
                    new_goal = re.sub(re.escape(old_dest), clean_ans, base_goal, count=1, flags=re.IGNORECASE)
                else:
                    new_goal = f"{base_goal} to {clean_ans}"
            else:
                new_goal = f"{base_goal}: {clean_ans}"
        else:
            new_goal = base_goal

        latest_plan = store.get_active_task_plan(task_id) or store.get_latest_task_plan(task_id)
        prior_pid = latest_plan["plan_id"] if latest_plan else task.active_plan_id
        prior_ver = int((latest_plan["version"] if latest_plan else task.active_plan_version) or 0)
        clar_req = TaskModificationRequest(
            parent_task_id=task_id,
            session_id=task.session_id or session_id,
            turn_id=turn_id,
            updated_goal=new_goal,
            updated_parameters=merged_params,
            updated_constraints=list(orig_req.get("updated_constraints") or []),
            reason=f"{orig_reason} -> {clean_ans}".strip(" ->"),
            trusted_source="CLARIFICATION_ANSWER",
            expected_plan_id=prior_pid,
            expected_plan_version=prior_ver,
            correlation_id=correlation_id or task_id,
        )
        return self.modify_task_detailed(clar_req)

    # ------------------------------------------------------------------
    # Internal Helpers: Settlement, Reconciliation, Replacement & Scheduling
    # ------------------------------------------------------------------

    def _spawn_settlement_worker(
        self,
        *,
        mod_req: TaskModificationRequest,
        effective_session_id: str,
        effective_goal: str,
        merged_vars: Dict[str, Any],
        prior_status: str,
        prior_plan: Optional[Dict[str, Any]],
        prior_plan_id: Optional[str],
        prior_version: int,
        revoked_ids: List[str],
        fenced_step_ids: List[str],
        slot_pre_acquired: bool = False,
    ) -> None:
        target_tid = mod_req.parent_task_id
        if not slot_pre_acquired:
            if not self._settlement_slots.acquire(blocking=False):
                return

        wake_event = threading.Event()
        with self._lock:
            if self._shutdown or mod_req.modification_request_id in self._active_settlements:
                self._settlement_slots.release()
                return
            self._active_settlements[mod_req.modification_request_id] = wake_event

        scheduler = self._get_scheduler()
        if scheduler is not None and hasattr(scheduler, "register_settlement_waiter"):
            scheduler.register_settlement_waiter(target_tid, wake_event)

        def _runner() -> None:
            try:
                max_wait = time.monotonic() + self._settlement_max_wait
                while not self._is_runtime_stale_or_shutdown() and self._has_active_in_flight(target_tid):
                    rem = max_wait - time.monotonic()
                    if rem <= 0.0:
                        break
                    latest_task = self._get_task_store().get_canonical_task(target_tid)
                    if latest_task and latest_task.status in _NON_MODIFIABLE_TERMINAL_STATES:
                        return
                    wake_event.wait(timeout=min(0.25, rem))
                    wake_event.clear()

                if self._is_runtime_stale_or_shutdown():
                    # Preserve durable WAITING_FOR_SETTLEMENT state cleanly across shutdown/restart or generation switch
                    return

                if self._has_active_in_flight(target_tid):
                    fail_res = TaskModificationResult(
                        modification_request_id=mod_req.modification_request_id,
                        parent_task_id=target_tid,
                        session_id=effective_session_id,
                        status=ModificationStatus.BLOCKED_BY_UNCERTAINTY,
                        prior_plan_id=prior_plan_id,
                        prior_plan_version=prior_version,
                        blocked_by_uncertainty=True,
                        invalidated_approval_ids=list(revoked_ids),
                        fenced_step_ids=list(fenced_step_ids),
                        error_code="SETTLEMENT_TIMEOUT",
                        message="Active attempt failed to settle within bounded modification window.",
                    )
                    self._clear_scheduler_parent_fence(scheduler, target_tid)
                    self._get_task_store().record_modification_outcome_tx(
                        modification_request_id=mod_req.modification_request_id,
                        parent_task_id=target_tid,
                        status="BLOCKED_BY_UNCERTAINTY",
                        next_parent_status="OUTCOME_UNKNOWN",
                        clear_fence=True,
                        resumable=False,
                        result_payload=fail_res.to_dict(),
                        event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
                    )
                    return

                self._finalize_modification_after_settlement(
                    mod_req=mod_req,
                    effective_session_id=effective_session_id,
                    effective_goal=effective_goal,
                    merged_vars=merged_vars,
                    prior_status=prior_status,
                    prior_plan=prior_plan,
                    prior_plan_id=prior_plan_id,
                    prior_version=prior_version,
                    revoked_ids=revoked_ids,
                    fenced_step_ids=fenced_step_ids,
                )
            except Exception as exc:
                logger.exception(f"[ModificationCoordinator] Settlement worker failed for {target_tid}: {exc}")
            finally:
                if scheduler is not None and hasattr(scheduler, "unregister_settlement_waiter"):
                    try:
                        scheduler.unregister_settlement_waiter(target_tid, wake_event)
                    except Exception:
                        pass
                with self._lock:
                    self._active_settlements.pop(mod_req.modification_request_id, None)
                self._settlement_slots.release()

        try:
            self._settlement_executor.submit(_runner)
        except Exception:
            if scheduler is not None and hasattr(scheduler, "unregister_settlement_waiter"):
                scheduler.unregister_settlement_waiter(target_tid, wake_event)
            with self._lock:
                self._active_settlements.pop(mod_req.modification_request_id, None)
            self._settlement_slots.release()

    def _finalize_modification_after_settlement(
        self,
        *,
        mod_req: TaskModificationRequest,
        effective_session_id: str,
        effective_goal: str,
        merged_vars: Dict[str, Any],
        prior_status: str,
        prior_plan: Optional[Dict[str, Any]],
        prior_plan_id: Optional[str],
        prior_version: int,
        revoked_ids: List[str],
        fenced_step_ids: List[str],
    ) -> TaskModificationResult:
        target_tid = mod_req.parent_task_id
        if self._is_runtime_stale_or_shutdown():
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=mod_req.session_id or "default_session",
                status=ModificationStatus.REJECTED,
                error_code="RUNTIME_SHUTDOWN",
                message="Runtime is shutting down or superseded; modification rejected.",
            )
        store = self._get_task_store()
        scheduler = self._get_scheduler()

        latest_task = store.get_canonical_task(target_tid)
        cancel_events = [
            ev for ev in (store.get_task_events(target_tid, limit=100) or [])
            if ev.get("event_type") in ("TASK_CANCELLATION_REQUESTED", "STATE_TRANSITION_CANCELLED")
        ]
        if (latest_task and latest_task.status in _NON_MODIFIABLE_TERMINAL_STATES) or cancel_events:
            next_st = "CANCELLED" if cancel_events and (not latest_task or latest_task.status not in _NON_MODIFIABLE_TERMINAL_STATES) else None
            rej = TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.REJECTED,
                prior_plan_id=prior_plan_id,
                prior_plan_version=prior_version,
                invalidated_approval_ids=list(revoked_ids),
                fenced_step_ids=list(fenced_step_ids),
                error_code="TASK_CANCELLED_DURING_SETTLEMENT" if cancel_events else "TASK_TERMINAL_DURING_SETTLEMENT",
                message=f"Task entered terminal/cancelling state during settlement.",
            )
            self._clear_scheduler_parent_fence(scheduler, target_tid)
            store.record_modification_outcome_tx(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                status="REJECTED",
                next_parent_status=next_st,
                clear_fence=True,
                resumable=False if next_st else True,
                result_payload=rej.to_dict(),
                event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
            )
            return rej

        # Re-read all attempts after settlement so uncertain side effects block unsafe replanning
        attempts = self._collect_all_attempts(target_tid)
        uncertain_records = self._collect_uncertain_attempts(attempts, prior_plan)
        if (latest_task and latest_task.status == "OUTCOME_UNKNOWN") or uncertain_records:
            unc_step_ids = [str(u.get("step_id") or u.get("child_task_id") or "") for u in uncertain_records if u.get("step_id") or u.get("child_task_id")]
            unc_res = TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.BLOCKED_BY_UNCERTAINTY,
                prior_plan_id=prior_plan_id,
                prior_plan_version=prior_version,
                blocked_by_uncertainty=True,
                invalidated_approval_ids=list(revoked_ids),
                fenced_step_ids=list(fenced_step_ids),
                uncertain_step_ids=unc_step_ids,
                error_code="SETTLED_OUTCOME_UNKNOWN",
                message="Settling attempt entered OUTCOME_UNKNOWN; modification blocked safely.",
            )
            self._clear_scheduler_parent_fence(scheduler, target_tid)
            store.record_modification_outcome_tx(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                status="BLOCKED_BY_UNCERTAINTY",
                next_parent_status="OUTCOME_UNKNOWN",
                clear_fence=True,
                resumable=False,
                result_payload=unc_res.to_dict(),
                event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
            )
            _emit_lifecycle_event(
                "ORCHESTRATOR_MODIFICATION_REJECTED",
                target_tid,
                effective_session_id,
                unc_res.to_dict(),
                correlation_id=mod_req.correlation_id or target_tid,
            )
            return unc_res

        reconciled = self._reconcile_steps(
            prior_plan=prior_plan,
            attempts=attempts,
            updated_goal=effective_goal,
            updated_parameters=dict(mod_req.updated_parameters or {}),
            modification_text=mod_req.reason or mod_req.updated_goal or "",
        )
        preserved_ids = [r.step_id for r in reconciled if r.disposition == StepDisposition.PRESERVE]
        superseded_ids = [
            r.step_id for r in reconciled
            if r.disposition in (
                StepDisposition.SUPERSEDE,
                StepDisposition.CANCEL_BEFORE_INVOCATION,
                StepDisposition.REVALIDATE,
            )
        ]

        reconciled_dicts = [r.to_dict() for r in reconciled]
        remaining_work = [
            {"step_id": r.step_id, "tool_name": r.tool_name, "reason": r.reason}
            for r in reconciled
            if r.disposition != StepDisposition.PRESERVE
        ]
        observations = [
            {"step_id": r.step_id, "external_effects": r.external_effects}
            for r in reconciled if r.verified and r.external_effects
        ]

        next_version = prior_version + 1
        next_plan_id = f"plan_{target_tid}_v{next_version}"

        # Cancel obsolete graph steps in scheduler before activating replacement
        if scheduler is not None and prior_plan_id:
            try:
                scheduler.cancel_graph(prior_plan_id, reason=f"Superseded by {next_plan_id}")
            except Exception as cancel_exc:
                logger.debug(f"[ModificationCoordinator] Prior graph cancel note: {cancel_exc}")

        try:
            from interaction.sessions.context import SessionContext, TurnContext
            from orchestration.planning.planner import (
                OfflinePlanningError,
                _detect_offline_missing_parameter_clarification,
            )

            # Explicit incomplete-modification clarification check before replacement synthesis (WP5)
            missing_param = str((mod_req.updated_parameters or {}).get("missing_parameter") or "").strip()
            clar_prompt = (
                f"What {missing_param} would you like me to change it to?"
                if missing_param
                else (
                    None
                    if (
                        str(getattr(mod_req, "trusted_source", "") or "").upper() == "CLARIFICATION_ANSWER"
                        or (bool(target_tid) and bool(prior_plan) and bool(mod_req.updated_parameters))
                    )
                    else _detect_offline_missing_parameter_clarification(mod_req.reason or "")
                )
            )
            if clar_prompt:
                raise OfflinePlanningError(
                    clar_prompt,
                    error_code="OFFLINE_CLARIFICATION_REQUIRED",
                    clarification_question=clar_prompt,
                )

            planner = self._resolve_planner()
            session_ctx = SessionContext(session_id=effective_session_id)
            turn_ctx = TurnContext(
                turn_id=mod_req.turn_id or f"turn_mod_{mod_req.modification_request_id[:8]}",
                session_id=effective_session_id,
            )

            proposal = planner.plan_replacement(
                session_ctx,
                turn_ctx,
                task_id=target_tid,
                updated_goal=effective_goal,
                updated_parameters=dict(mod_req.updated_parameters or {}),
                previous_plan=prior_plan,
                reconciled_steps=reconciled_dicts,
                uncertain_steps=[],
                observations=observations,
                remaining_work=remaining_work,
                constraints={"constraints": list(mod_req.updated_constraints or [])} if mod_req.updated_constraints else None,
            )

            base_graph = contract_to_task_graph(proposal)
            bound_graph = bind_graph_step_identities(
                base_graph,
                parent_task_id=target_tid,
                plan_id=next_plan_id,
                plan_version=next_version,
                session_id=effective_session_id,
                correlation_id=mod_req.correlation_id or target_tid,
                conversation_id=latest_task.conversation_id if latest_task else "default_conversation",
            )
            self._apply_preserved_step_states(bound_graph, reconciled)
            bound_graph.validate()

        except OfflinePlanningError as off_exc:
            if getattr(off_exc, "error_code", "") == "OFFLINE_CLARIFICATION_REQUIRED":
                clar_q = off_exc.clarification_question or str(off_exc)
                clar_res = TaskModificationResult(
                    modification_request_id=mod_req.modification_request_id,
                    parent_task_id=target_tid,
                    session_id=effective_session_id,
                    status=ModificationStatus.CLARIFICATION_REQUIRED,
                    prior_plan_id=prior_plan_id,
                    prior_plan_version=prior_version,
                    clarification_question=clar_q,
                    preserved_step_ids=preserved_ids,
                    superseded_step_ids=superseded_ids,
                    invalidated_approval_ids=list(revoked_ids),
                    fenced_step_ids=list(fenced_step_ids),
                    reconciled_steps=reconciled,
                    error_code="CLARIFICATION_REQUIRED",
                    message=clar_q,
                )
                self._clear_scheduler_parent_fence(scheduler, target_tid)
                store.record_modification_outcome_tx(
                    modification_request_id=mod_req.modification_request_id,
                    parent_task_id=target_tid,
                    status="CLARIFICATION_REQUIRED",
                    next_parent_status="WAITING_FOR_USER",
                    clear_fence=True,
                    preserve_pending_modification_id=True,
                    pending_question=clar_q,
                    waiting_reason="Modification requires clarification",
                    resumable=True,
                    result_payload=clar_res.to_dict(),
                    event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
                )
                return clar_res

            fail_res = TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.REPLACEMENT_PLANNING_FAILED,
                prior_plan_id=prior_plan_id,
                prior_plan_version=prior_version,
                preserved_step_ids=preserved_ids,
                superseded_step_ids=superseded_ids,
                invalidated_approval_ids=list(revoked_ids),
                fenced_step_ids=list(fenced_step_ids),
                reconciled_steps=reconciled,
                error_code=getattr(off_exc, "error_code", "OFFLINE_PLANNING_UNAVAILABLE"),
                message=str(off_exc),
            )
            self._clear_scheduler_parent_fence(scheduler, target_tid)
            store.record_modification_outcome_tx(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                status="REPLACEMENT_PLANNING_FAILED",
                next_parent_status="FAILED",
                clear_fence=True,
                resumable=False,
                result_payload=fail_res.to_dict(),
                event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
            )
            _emit_lifecycle_event(
                "ORCHESTRATOR_MODIFICATION_REJECTED",
                target_tid,
                effective_session_id,
                fail_res.to_dict(),
                correlation_id=mod_req.correlation_id or target_tid,
            )
            return fail_res

        except Exception as plan_exc:
            logger.warning(f"[ModificationCoordinator] Replacement planning/validation failed for {target_tid}: {plan_exc}")
            # Never restore or reactivate the invalidated obsolete plan!
            fail_res = TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.REPLACEMENT_PLANNING_FAILED,
                prior_plan_id=prior_plan_id,
                prior_plan_version=prior_version,
                preserved_step_ids=preserved_ids,
                superseded_step_ids=superseded_ids,
                invalidated_approval_ids=list(revoked_ids),
                fenced_step_ids=list(fenced_step_ids),
                reconciled_steps=reconciled,
                error_code="REPLACEMENT_PLANNING_FAILED",
                message=str(plan_exc),
            )
            self._clear_scheduler_parent_fence(scheduler, target_tid)
            store.record_modification_outcome_tx(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                status="REPLACEMENT_PLANNING_FAILED",
                next_parent_status="FAILED",
                clear_fence=True,
                resumable=False,
                result_payload=fail_res.to_dict(),
                event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
            )
            _emit_lifecycle_event(
                "ORCHESTRATOR_MODIFICATION_REJECTED",
                target_tid,
                effective_session_id,
                fail_res.to_dict(),
                correlation_id=mod_req.correlation_id or target_tid,
            )
            return fail_res

        next_parent_status = "PAUSED" if prior_status == "PAUSED" else "RUNNING"
        reconciled_summary = {
            "preserved_step_ids": preserved_ids,
            "superseded_step_ids": superseded_ids,
            "revoked_approval_ids": revoked_ids,
        }
        applied_res = TaskModificationResult(
            modification_request_id=mod_req.modification_request_id,
            parent_task_id=target_tid,
            session_id=effective_session_id,
            status=ModificationStatus.REPLACEMENT_ACTIVATED,
            accepted=True,
            prior_plan_id=prior_plan_id,
            prior_plan_version=prior_version,
            active_plan_id=next_plan_id,
            active_plan_version=next_version,
            context_version=int(latest_task.context_version if latest_task else 1) + 1,
            task_version=int(latest_task.task_version if latest_task else 1) + 1,
            preserved_step_ids=preserved_ids,
            superseded_step_ids=superseded_ids,
            invalidated_approval_ids=list(revoked_ids),
            fenced_step_ids=list(fenced_step_ids),
            reconciled_steps=reconciled,
            message=mod_req.reason or "Replacement plan activated",
        )

        if self._is_runtime_stale_or_shutdown():
            return TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.REJECTED,
                prior_plan_id=prior_plan_id,
                prior_plan_version=prior_version,
                invalidated_approval_ids=list(revoked_ids),
                fenced_step_ids=list(fenced_step_ids),
                error_code="RUNTIME_SHUTDOWN",
                message="Runtime shut down or superseded before replacement plan activation.",
            )

        ok_act, act_reason, _ = store.activate_replacement_plan_tx(
            modification_request_id=mod_req.modification_request_id,
            parent_task_id=target_tid,
            prior_plan_id=prior_plan_id,
            candidate_plan_id=next_plan_id,
            candidate_version=next_version,
            candidate_plan_data=bound_graph.to_dict(),
            updated_goal=effective_goal,
            updated_variables=merged_vars,
            updated_constraints=list(mod_req.updated_constraints or []),
            next_parent_status=next_parent_status,
            reconciled_summary=reconciled_summary,
            result_payload=applied_res.to_dict(),
            reason=mod_req.reason or "Replacement plan activated",
        )
        if not ok_act:
            conflict_res = TaskModificationResult(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                session_id=effective_session_id,
                status=ModificationStatus.VERSION_CONFLICT,
                prior_plan_id=prior_plan_id,
                prior_plan_version=prior_version,
                invalidated_approval_ids=list(revoked_ids),
                fenced_step_ids=list(fenced_step_ids),
                error_code=str(act_reason or "ACTIVATION_CONFLICT"),
                message=f"Atomic activation conflicted with newer state: {act_reason}.",
            )
            self._clear_scheduler_parent_fence(scheduler, target_tid)
            store.record_modification_outcome_tx(
                modification_request_id=mod_req.modification_request_id,
                parent_task_id=target_tid,
                status="VERSION_CONFLICT",
                next_parent_status=None,
                clear_fence=True,
                result_payload=conflict_res.to_dict(),
                event_type="ORCHESTRATOR_MODIFICATION_REJECTED",
            )
            return conflict_res

        if prior_plan_id:
            _emit_lifecycle_event(
                "ORCHESTRATOR_PLAN_SUPERSEDED",
                target_tid,
                effective_session_id,
                {
                    "modification_request_id": mod_req.modification_request_id,
                    "superseded_plan_id": prior_plan_id,
                    "superseded_by_plan_id": next_plan_id,
                },
                correlation_id=mod_req.correlation_id or target_tid,
            )
        _emit_lifecycle_event(
            "ORCHESTRATOR_PLAN_ACTIVATED",
            target_tid,
            effective_session_id,
            {
                "modification_request_id": mod_req.modification_request_id,
                "plan_id": next_plan_id,
                "version": next_version,
                "preserved_step_ids": preserved_ids,
                "superseded_step_ids": superseded_ids,
            },
            correlation_id=mod_req.correlation_id or target_tid,
        )

        # Always clear in-memory parent fence upon replacement activation (including PAUSED tasks),
        # while prior obsolete graph IDs remain fenced in _fenced_graph_ids / DB.
        if scheduler is not None and hasattr(scheduler, "clear_parent_fence"):
            try:
                scheduler.clear_parent_fence(target_tid)
            except Exception:
                pass
        # Schedule immediately unless task was explicitly PAUSED (resume via continue_task)
        if next_parent_status != "PAUSED":
            updated_task = store.get_canonical_task(target_tid) or latest_task
            if self._schedule_parent_fn is not None and updated_task is not None:
                self._schedule_parent_for_task(
                    task=updated_task,
                    bound_graph=bound_graph,
                    turn_id=mod_req.turn_id or "",
                    wait_for_completion=False,
                    timeout=None,
                )

        return applied_res

    # ------------------------------------------------------------------
    # Reconciliation, Approvals & Graph Utilities
    # ------------------------------------------------------------------

    def _resolve_planner(self) -> Any:
        from orchestration.planning.planner import Planner
        from orchestration.planning.validator import PlanValidator

        agent = self._get_planner_agent_fn() if self._get_planner_agent_fn is not None else None
        scheduler = self._get_scheduler()
        registry = None
        if scheduler is not None and getattr(scheduler, "tool_calling_layer", None) is not None:
            registry = getattr(scheduler.tool_calling_layer, "registry", None)
        validator = PlanValidator(tool_registry=registry) if registry is not None else PlanValidator()
        return Planner(tool_registry=registry, validator=validator, planner_agent=agent) if agent is not None else Planner(tool_registry=registry, validator=validator)

    def _collect_all_attempts(self, task_id: str) -> List[Dict[str, Any]]:
        store = self._get_task_store()
        if hasattr(store, "get_parent_and_child_execution_attempts"):
            return list(store.get_parent_and_child_execution_attempts(task_id))
        return list(store.get_task_execution_attempts(task_id))

    def _has_active_in_flight(self, task_id: str) -> bool:
        scheduler = self._get_scheduler()
        if scheduler is not None:
            if hasattr(scheduler, "has_in_flight_for_parent"):
                try:
                    if scheduler.has_in_flight_for_parent(task_id):
                        return True
                except Exception:
                    pass
            tcl = getattr(scheduler, "tool_calling_layer", None)
            if tcl is not None and hasattr(tcl, "has_in_flight_for_parent"):
                try:
                    if tcl.has_in_flight_for_parent(task_id):
                        return True
                except Exception:
                    pass
        attempts = self._collect_all_attempts(task_id)
        return any(str(a.get("status", "")).upper() == "INVOKING" for a in attempts)

    @staticmethod
    def _collect_uncertain_attempts(
        attempts: List[Dict[str, Any]],
        prior_plan: Optional[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        return [
            a for a in attempts
            if str(a.get("status", "")).upper() == "OUTCOME_UNKNOWN"
        ]

    def _revoke_prior_plan_approvals(
        self,
        *,
        task_id: str,
        prior_plan_id: Optional[str],
        prior_version: int,
        session_id: str,
        reason: str,
        correlation_id: str,
    ) -> List[str]:
        approval_mgr = self._get_approval_manager()
        if approval_mgr is None:
            return []
        try:
            revoked = approval_mgr.revoke_approvals_for_plan(
                parent_task_id=task_id,
                plan_id=prior_plan_id,
                obsolete_plan_version=prior_version if prior_version > 0 else None,
                reason=reason,
            )
            if revoked:
                _emit_lifecycle_event(
                    "ORCHESTRATOR_APPROVAL_INVALIDATED",
                    task_id,
                    session_id,
                    {
                        "plan_id": prior_plan_id,
                        "plan_version": prior_version,
                        "revoked_approval_ids": list(revoked),
                        "reason": reason,
                    },
                    correlation_id=correlation_id,
                )
            return list(revoked or [])
        except Exception as exc:
            logger.debug(f"[ModificationCoordinator] Approval revocation error: {exc}")
            return []

    def _clear_pending_interactions_for_task(self, task_id: str, session_id: str) -> None:
        if self._get_pending_manager is None:
            return
        try:
            pending_mgr = self._get_pending_manager()
            if pending_mgr is None:
                return
            if hasattr(pending_mgr, "get_pending_for_session"):
                pending = pending_mgr.get_pending_for_session(session_id)
                if pending and str(getattr(pending, "parent_task_id", "") or "") == task_id:
                    pending_mgr.clear_pending(pending.interaction_id, reason="superseded_by_modification")
        except Exception:
            pass

    @staticmethod
    def _derive_updated_goal(
        current_goal: str,
        updated_parameters: Dict[str, Any],
        reason: str,
    ) -> str:
        text = str(reason or "").strip()
        if not updated_parameters and not text:
            return current_goal

        result = current_goal
        for new_v, old_v in _extract_value_replacements(text):
            if old_v in result.lower():
                result = re.sub(re.escape(old_v), new_v, result, count=1, flags=re.IGNORECASE)

        if result == current_goal and updated_parameters:
            suffix = ", ".join(f"{k}={v}" for k, v in sorted(updated_parameters.items()))
            return f"{current_goal} (updated: {suffix})"
        return result

    def _reconcile_steps(
        self,
        *,
        prior_plan: Optional[Dict[str, Any]],
        attempts: List[Dict[str, Any]],
        updated_goal: str,
        updated_parameters: Dict[str, Any],
        modification_text: str,
    ) -> List[ReconciledStepRecord]:
        if not isinstance(prior_plan, dict):
            return []
        plan_data = prior_plan.get("plan_data") or {}
        raw_tasks = plan_data.get("tasks") or []
        if not isinstance(raw_tasks, list):
            return []

        scheduler = self._get_scheduler()
        store = self._get_task_store()
        prior_plan_id = prior_plan.get("plan_id")
        parent_tid = str(prior_plan.get("task_id") or "")
        graph = (
            scheduler.inspect_graph(prior_plan_id)
            if (scheduler and prior_plan_id and hasattr(scheduler, "inspect_graph"))
            else None
        )

        # Trusted durable verification evidence ONLY (EXECUTION_REPORT, VERIFICATION_REPORT, verified_artifacts)
        verified_by_child_durable: Dict[str, Dict[str, Any]] = {}
        parent_canonical = store.get_canonical_task(parent_tid) if (store and parent_tid) else None
        for art in (getattr(parent_canonical, "verified_artifacts", None) or []):
            if isinstance(art, dict) and isinstance(art.get("metadata"), dict) and art["metadata"].get("verified") is True:
                art_tid = str(art.get("task_id") or "")
                if art_tid:
                    verified_by_child_durable[art_tid] = dict(art)

        if store and parent_tid and hasattr(store, "get_task_events"):
            for ev in (store.get_task_events(parent_tid, limit=5000) or []):
                ev_type = ev.get("event_type")
                ev_payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                if prior_plan_id and ev_payload.get("plan_id") and str(ev_payload.get("plan_id")) != str(prior_plan_id):
                    continue
                cid = str(ev_payload.get("child_task_id") or ev_payload.get("task_id") or "")
                if not cid:
                    continue
                if ev_type == "VERIFICATION_REPORT":
                    rep = ev_payload.get("report") or {}
                    if isinstance(rep, dict) and (rep.get("verified") is True or str(rep.get("verification_status", "")).upper() == "VERIFIED"):
                        verified_by_child_durable[cid] = dict(rep)
                elif ev_type == "EXECUTION_REPORT":
                    rep = ev_payload.get("report") or {}
                    if isinstance(rep, dict) and (rep.get("verified") is True or str(rep.get("verification_status", "")).upper() == "VERIFIED"):
                        verified_by_child_durable[cid] = dict(rep)
                elif ev_type == "STEP_RESULT":
                    res_d = ev_payload.get("result") or {}
                    if isinstance(res_d, dict) and res_d.get("verified") is True and str(res_d.get("verification_status", "")).upper() == "VERIFIED":
                        verified_by_child_durable[cid] = dict(res_d)

        # Index attempts by child_task_id and extracted step_id across execution_attempts schema
        attempt_by_child: Dict[str, Dict[str, Any]] = {}
        attempt_by_step: Dict[str, Dict[str, Any]] = {}
        for att in attempts:
            cid = str(att.get("task_id") or att.get("child_task_id") or "")
            if prior_plan_id and cid:
                # Filter out attempts from other plan versions if plan_id marker is present in child ID
                m_ver = re.search(r":v(\d+):", cid)
                prior_ver = prior_plan.get("version")
                if m_ver and prior_ver is not None and int(m_ver.group(1)) != int(prior_ver):
                    continue
            sid = str(att.get("step_id") or (cid.rsplit(":", 1)[-1] if ":" in cid else ""))
            if cid:
                attempt_by_child[cid] = att
            if sid:
                attempt_by_step[sid] = att

        value_replacements = _extract_value_replacements(modification_text)
        changed_param_keys = {str(k).lower(): v for k, v in (updated_parameters or {}).items()}
        records: List[ReconciledStepRecord] = []
        id_to_step: Dict[str, str] = {}
        for rs in raw_tasks:
            if isinstance(rs, dict):
                rtid = str(rs.get("task_id") or "")
                rsid = str(rs.get("step_id") or rtid)
                if rtid:
                    id_to_step[rtid] = rsid
                if rsid:
                    id_to_step[rsid] = rsid

        disposition_by_step: Dict[str, StepDisposition] = {}

        for raw_step in raw_tasks:
            if not isinstance(raw_step, dict):
                continue
            child_id = str(raw_step.get("task_id") or "")
            step_id = str(raw_step.get("step_id") or child_id)
            tool_name = str(raw_step.get("tool_name") or "")
            step_goal = str(raw_step.get("goal") or tool_name)
            args = dict(raw_step.get("tool_arguments") or {})
            ctx = dict(raw_step.get("input_context") or {})

            node = None
            if graph is not None and child_id:
                try:
                    node = graph.get_task(child_id)
                except Exception:
                    node = None

            att = attempt_by_child.get(child_id) or attempt_by_step.get(step_id)
            att_status = str(att.get("status", "")).upper() if att else ""

            node_completed = node is not None and node.status == TaskStatus.COMPLETED
            node_res = getattr(node, "result", None) if node is not None else None
            if isinstance(node_res, dict):
                node_res_verified = bool(node_res.get("verified")) and str(
                    node_res.get("verification_status", "")
                ).upper() in ("VERIFIED", "")
                node_effects = copy.deepcopy(node_res.get("data") or {})
            elif node_res is not None:
                node_res_verified = bool(getattr(node_res, "verified", False)) and str(
                    getattr(node_res, "verification_status", "") or ""
                ).upper() in ("VERIFIED", "")
                raw_data = getattr(node_res, "data", None)
                node_effects = copy.deepcopy(raw_data) if isinstance(raw_data, dict) else {}
            else:
                node_res_verified = False
                node_effects = {}

            node_verified = bool(node_completed and (getattr(node, "verified", False) or node_res_verified))
            durable_ver = verified_by_child_durable.get(child_id) or verified_by_child_durable.get(step_id)
            prior_preserved_source = str(ctx.get("preserved_from_step_id") or "")
            prior_preserved_valid = bool(
                str(raw_step.get("status", "")).upper() == "COMPLETED"
                and prior_preserved_source
                and store
                and (
                    verified_by_child_durable.get(prior_preserved_source)
                    or any(
                        str(k).endswith(f":{prior_preserved_source}") and k in verified_by_child_durable
                        for k in verified_by_child_durable
                    )
                )
            )

            # Execution SUCCEEDED in execution_attempts alone is NOT proof of independent verification (WP2).
            is_completed = bool(
                node_completed
                or durable_ver is not None
                or prior_preserved_valid
                or att_status in ("SUCCEEDED", "COMPLETED")
            )
            is_verified = bool(
                node_verified
                or (durable_ver is not None)
                or prior_preserved_valid
            )

            effects: Dict[str, Any] = {}
            if node_effects:
                effects = node_effects
            elif durable_ver and isinstance(durable_ver.get("data"), dict):
                effects = copy.deepcopy(durable_ver.get("data") or {})
            elif att and att.get("result_summary"):
                effects = {"summary": att.get("result_summary")}

            disposition = StepDisposition.CANCEL_BEFORE_INVOCATION
            rationale = "Step had not completed before modification."

            dep_sids = [id_to_step.get(str(d), str(d)) for d in (raw_step.get("dependencies") or [])]
            upstream_invalidated = any(
                dep_sid in disposition_by_step and disposition_by_step[dep_sid] != StepDisposition.PRESERVE
                for dep_sid in dep_sids
            )
            has_stale_obs = bool(
                str(args.get("element_ref") or "").lower().startswith("stale")
                or str(args.get("observation_ref") or ctx.get("observation_ref") or "").lower().startswith("stale")
            )

            if is_completed and is_verified:
                if upstream_invalidated:
                    disposition = StepDisposition.SUPERSEDE
                    rationale = "Upstream dependency changed/invalidated; completed downstream observation cannot be preserved."
                elif has_stale_obs:
                    disposition = StepDisposition.SUPERSEDE
                    rationale = "Completed observation relies on stale element/observation reference."
                else:
                    invalidated = self._step_invalidated_by_delta(
                        step_goal=step_goal,
                        tool_args=args,
                        changed_param_keys=changed_param_keys,
                        value_replacements=value_replacements,
                        updated_goal=updated_goal,
                        multi_step=len(raw_tasks) > 1,
                    )
                    if invalidated:
                        disposition = StepDisposition.SUPERSEDE
                        rationale = "Completed step targeted a modified parameter and must be re-executed with updated parameters."
                    else:
                        disposition = StepDisposition.PRESERVE
                        rationale = "Verified completed step remains valid under updated plan."
            elif is_completed and not is_verified:
                disposition = StepDisposition.REVALIDATE
                rationale = "Step completed execution without trusted independent verification evidence."
            elif att and str(att.get("status", "")).upper() in ("FAILED", "REJECTED", "CANCELLED"):
                disposition = StepDisposition.SUPERSEDE
                rationale = f"Prior attempt ended with {att.get('status')}."

            disposition_by_step[step_id] = disposition
            records.append(
                ReconciledStepRecord(
                    step_id=step_id,
                    child_task_id=child_id,
                    tool_name=tool_name,
                    parameters=args,
                    disposition=disposition,
                    verified=is_verified,
                    external_effects=effects,
                    reason=rationale,
                )
            )
        return records

    @staticmethod
    def _step_invalidated_by_delta(
        *,
        step_goal: str,
        tool_args: Dict[str, Any],
        changed_param_keys: Dict[str, Any],
        value_replacements: List[Tuple[str, str]],
        updated_goal: str = "",
        multi_step: bool = False,
    ) -> bool:
        arg_text = " ".join(f"{k}={v}" for k, v in tool_args.items()).lower()
        goal_lower = step_goal.lower()
        upd_goal_lower = (updated_goal or "").lower()

        # 1. Explicit "X instead of Y" replacement matching this step's arguments/goal
        for new_v, old_v in value_replacements:
            if (old_v in arg_text or old_v in goal_lower) and new_v not in arg_text and new_v not in goal_lower:
                return True

        # 2. Parameter-key updates: in multi-step DAGs (e.g. leg1 BLR->HYD, leg2 HYD->CHN),
        #    only invalidate a completed step if its old parameter value is no longer retained
        #    in the updated goal; otherwise the key update applies to a non-completed step.
        for key, new_val in changed_param_keys.items():
            if key in {str(k).lower() for k in tool_args.keys()}:
                old_val = next((v for k, v in tool_args.items() if str(k).lower() == key), None)
                old_str = str(old_val or "").strip().lower()
                new_str = str(new_val or "").strip().lower()
                if old_str != new_str:
                    if multi_step and old_str and old_str in upd_goal_lower:
                        continue
                    return True
        return False

    @staticmethod
    def _apply_preserved_step_states(
        bound_graph: TaskGraph,
        reconciled: List[ReconciledStepRecord],
    ) -> None:
        by_step = {
            r.step_id: r
            for r in reconciled
            if r.disposition == StepDisposition.PRESERVE and r.verified
        }
        if not by_step:
            return
        for node in bound_graph.get_all_tasks():
            pres_src = str((node.input_context or {}).get("preserved_from_step_id") or "")
            rec = by_step.get(pres_src) or by_step.get(str(node.step_id or ""))
            if rec is None or not rec.verified:
                continue
            if node.tool_name and rec.tool_name and node.tool_name != rec.tool_name:
                continue
            if dict(node.tool_arguments or {}) != dict(rec.parameters or {}):
                continue
            node.status = TaskStatus.COMPLETED
            node.verified = True
            node.input_context["preserved_verified"] = True
            node.input_context["preserved_from_step_id"] = rec.step_id
            node.result = ActionResult(
                success=True,
                action=node.tool_name or node.goal,
                data=dict(rec.external_effects or {}),
                message=f"Preserved verified outcome from {rec.step_id}",
                verified=True,
                verification_status="VERIFIED",
                task_id=node.task_id,
                tool_name=node.tool_name,
            )

    def _reconstruct_active_graph(
        self,
        task: Any,
        active_plan: Dict[str, Any],
        attempts: List[Dict[str, Any]],
    ) -> Optional[TaskGraph]:
        from orchestration.task_graph.task import Task

        plan_data = active_plan.get("plan_data")
        raw_steps = plan_data.get("tasks") if isinstance(plan_data, dict) else None
        if not isinstance(raw_steps, list):
            return None
        try:
            graph = TaskGraph(
                graph_id=str(active_plan.get("plan_id") or plan_data.get("graph_id") or f"plan_{task.task_id}"),
                session_id=str(task.session_id or plan_data.get("session_id") or "default_session"),
            )
            completed_child_ids = {
                str(a.get("task_id") or "")
                for a in attempts
                if str(a.get("status", "")).upper() in ("SUCCEEDED", "COMPLETED")
            }
            for step in raw_steps:
                if not isinstance(step, dict):
                    continue
                child = Task(
                    task_id=str(step["task_id"]),
                    parent_task_id=str(step.get("parent_task_id") or task.task_id),
                    step_id=str(step.get("step_id") or step["task_id"]),
                    session_id=str(step.get("session_id") or task.session_id),
                    goal=str(step.get("goal") or ""),
                    tool_name=str(step.get("tool_name") or ""),
                    tool_arguments=dict(step.get("tool_arguments") or {}),
                    input_context=dict(step.get("input_context") or {}),
                    required_resources=list(step.get("required_resources") or []),
                    timeout=float(
                        step.get("timeout")
                        or (step.get("input_context") or {}).get("timeout")
                        or (180.0 if step.get("tool_name") == "browser.perform_web_task" else 30.0)
                    ),
                    retry_policy={"max_retries": 0},
                )
                if (
                    child.task_id in completed_child_ids
                    or child.input_context.get("preserved_verified") is True
                    or str(step.get("status", "")).upper() == "COMPLETED"
                ):
                    child.status = TaskStatus.COMPLETED
                    child.verified = True
                    child.result = ActionResult(
                        success=True,
                        action=child.tool_name or child.goal,
                        data={},
                        message="Preserved completed step",
                        verified=True,
                        verification_status="VERIFIED",
                        task_id=child.task_id,
                        tool_name=child.tool_name,
                    )
                graph.add_task(child)
            for step in raw_steps:
                if not isinstance(step, dict):
                    continue
                for dep_id in step.get("dependencies") or []:
                    graph.add_dependency(str(step["task_id"]), str(dep_id))
            graph.validate()
            return graph
        except Exception as exc:
            logger.warning(f"[ModificationCoordinator] Could not reconstruct active graph for {task.task_id}: {exc}")
            return None

    def _schedule_parent_for_task(
        self,
        *,
        task: Any,
        bound_graph: TaskGraph,
        turn_id: str,
        wait_for_completion: bool,
        timeout: Optional[float],
    ) -> Any:
        if self._is_runtime_stale_or_shutdown():
            return None
        from contracts.agents.orchestration import OrchestrationRequest

        req = OrchestrationRequest(
            task_id=task.task_id,
            goal=task.goal,
            session_id=task.session_id,
            conversation_id=task.conversation_id or "default_conversation",
            metadata={"correlation_id": task.task_id, "turn_id": turn_id},
        )
        return self._schedule_parent_fn(
            req,
            bound_graph,
            wait_for_completion=wait_for_completion,
            timeout=timeout,
        )
