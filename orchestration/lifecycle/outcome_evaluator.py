"""
Parent Outcome Aggregation, Verification Evaluation & Retry Registry for Sam Orchestration.
orchestration/lifecycle/outcome_evaluator.py
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional

from events.state import emit_event
from orchestration.decision_models import (
    ActionResultEvaluation,
    ActionVerificationStatus,
    RecoveryDecisionType,
)


class OutcomeEvaluationService:
    """Cohesive parent aggregation & action outcome evaluator owned by Orchestrator."""

    def __init__(self, *, get_task_store: Callable[[], Any]) -> None:
        self._get_task_store = get_task_store
        self._retryable_task: Optional[Dict[str, Any]] = None
        self._retry_lock = threading.Lock()

    def finalize_parent(self, req: Any, graph: Any, graph_result: Any) -> Any:
        from contracts.agents.orchestration import FinalTaskOutcome, FinalTaskResult

        store = self._get_task_store()
        results = graph_result.task_results
        expected = {task.task_id for task in graph.get_all_tasks()}
        if set(results) != expected:
            raise ValueError("Parent aggregation missing or unexpected step result")

        unknown = any("OUTCOME_UNKNOWN" in str(r.get("execution_status")) for r in results.values())
        verified = [tid for tid, r in results.items() if r.success and r.verified]
        failed = [
            tid for tid, r in results.items()
            if not r.success or r.get("verification_status") == "FAILED"
        ]
        collected_artifacts: List[Dict[str, Any]] = []
        for tid in verified:
            step_res = results[tid]
            sdata = step_res.data if isinstance(getattr(step_res, "data", None), dict) else {}
            if isinstance(sdata.get("artifacts"), list):
                collected_artifacts.extend(a for a in sdata["artifacts"] if isinstance(a, dict))
            elif isinstance(sdata.get("artifact"), dict):
                collected_artifacts.append(sdata["artifact"])
            elif "buses" in sdata:
                collected_artifacts.append({
                    "artifact_type": "structured_bus_results",
                    "task_id": tid,
                    "data": sdata,
                })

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

        step_summaries: List[str] = []
        if outcome in (FinalTaskOutcome.COMPLETED, FinalTaskOutcome.PARTIALLY_COMPLETED):
            for tid in verified:
                sres = results[tid]
                sdata = sres.data if isinstance(getattr(sres, "data", None), dict) else {}
                msg = str(sdata.get("summary") or getattr(sres, "message", "") or "").strip()
                if msg and msg not in step_summaries:
                    step_summaries.append(msg)
        summary_text = " ".join(step_summaries) if step_summaries else f"Task outcome: {outcome.value}"

        final = FinalTaskResult(
            task_id=req.task_id,
            session_id=req.session_id,
            conversation_id=req.conversation_id,
            goal=req.goal,
            outcome=outcome,
            summary=summary_text,
            completed_steps=verified,
            failed_steps=failed,
            verified_artifacts=collected_artifacts,
        )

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
            store.transition_canonical_task(
                req.task_id, "RUNNING", from_state="WAITING_FOR_USER", reason="All waiting steps settled; finalizing"
            )
            current = store.get_canonical_task(req.task_id)
        if current and current.status == "RUNNING":
            store.transition_canonical_task(
                req.task_id, "VERIFYING", from_state="RUNNING", reason="Aggregating verified steps"
            )
        success, _, updated = store.transition_canonical_task(
            req.task_id,
            final.canonical_task_state.value,
            from_state="VERIFYING",
            reason=final.summary,
            updates={"recovery_state": {"final_result": final.to_dict()}},
        )
        if success:
            payload = {
                **final.to_dict(),
                "correlation_id": req.metadata.get("correlation_id", req.task_id),
                "plan_id": graph.graph_id,
                "task_version": updated.task_version,
            }
            sequence = store.persist_lifecycle_event(req.task_id, "PARENT_FINALIZED", payload)
            emit_event("ORCHESTRATOR_TASK_FINALIZED", {**payload, "sequence": sequence})
        return final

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

    def get_retryable_task(self) -> Optional[Dict[str, Any]]:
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
        with self._retry_lock:
            if self._retryable_task:
                self._retryable_task["retried"] = True

    def clear_retryable_task(self) -> None:
        with self._retry_lock:
            self._retryable_task = None

    def evaluate_action_result(
        self,
        action_result: Optional[Dict[str, Any]] = None,
        retry_count: int = 0,
        max_retries: int = 2,
        task_info: Optional[Dict[str, Any]] = None,
    ) -> ActionResultEvaluation:
        if action_result is None or not isinstance(action_result, dict):
            return ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_UNSUPPORTED,
                recovery_decision=RecoveryDecisionType.UNSUPPORTED,
                can_proceed=False,
                reason="MISSING_ACTION_RESULT",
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
                    metadata={"error": fail_reason, "verif_status": verif_status},
                )
            emit_event("AGENT_STATE", {
                "role": "VERIFIER",
                "status": "IDLE" if res.status == ActionVerificationStatus.ACTION_VERIFIED else "VERIFYING",
                "task": f"Result: {res.status.value}",
                "details": res.reason,
            })
            return res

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
                details=res_data,
            ))

        if err_type in ("TIMEOUT", "ACTION_TIMED_OUT") or "timeout" in fail_reason.lower():
            if retry_count < max_retries and recoverable:
                return _wrap(ActionResultEvaluation(
                    status=ActionVerificationStatus.ACTION_NEEDS_RETRY,
                    recovery_decision=RecoveryDecisionType.TRANSIENT_FAILURE,
                    can_proceed=False,
                    reason="ACTION_TIMEOUT_RETRYABLE",
                    retry_allowed=True,
                    details=res_data,
                ))
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_TIMED_OUT,
                recovery_decision=RecoveryDecisionType.PERMANENT_FAILURE,
                can_proceed=False,
                reason="ACTION_TIMEOUT_EXHAUSTED",
                retry_allowed=False,
                details=res_data,
            ))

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
                    details=res_data,
                ))
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_FAILED,
                recovery_decision=RecoveryDecisionType.VERIFICATION_FAILURE,
                can_proceed=False,
                reason=f"VERIFICATION_FAILED_PERMANENT_{verif_status or 'UNVERIFIED'}",
                retry_allowed=False,
                details=res_data,
            ))

        is_verified_ok = verified is True or verif_status in ("OK", "VERIFIED", "UNAVAILABLE", "")
        if success and is_verified_ok:
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_VERIFIED,
                recovery_decision=RecoveryDecisionType.SUCCESS,
                can_proceed=True,
                reason="ACTION_VERIFIED_SUCCESS",
                retry_allowed=False,
                details=res_data,
            ))

        if not success:
            if recoverable and retry_count < max_retries and err_type not in ("CAPABILITY_NOT_SUPPORTED", "USER_CANCELLED", "USER_REJECTED"):
                return _wrap(ActionResultEvaluation(
                    status=ActionVerificationStatus.ACTION_NEEDS_RETRY,
                    recovery_decision=RecoveryDecisionType.TRANSIENT_FAILURE,
                    can_proceed=False,
                    reason=f"TRANSIENT_FAILURE_{err_type or 'ERROR'}",
                    retry_allowed=True,
                    details=res_data,
                ))
            return _wrap(ActionResultEvaluation(
                status=ActionVerificationStatus.ACTION_FAILED,
                recovery_decision=RecoveryDecisionType.PERMANENT_FAILURE,
                can_proceed=False,
                reason=f"PERMANENT_FAILURE_{err_type or fail_reason or 'FAILED'}",
                retry_allowed=False,
                details=res_data,
            ))

        return _wrap(ActionResultEvaluation(
            status=ActionVerificationStatus.ACTION_UNSUPPORTED,
            recovery_decision=RecoveryDecisionType.UNSUPPORTED,
            can_proceed=False,
            reason="UNRECOGNIZED_ACTION_RESULT_STATE",
            details=res_data,
        ))
