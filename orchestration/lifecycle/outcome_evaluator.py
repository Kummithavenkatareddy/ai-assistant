"""
Parent Outcome Aggregation, Verification Evaluation & Retry Registry for Sam Orchestration.
orchestration/lifecycle/outcome_evaluator.py
"""

from __future__ import annotations

from datetime import datetime, timezone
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

    def __init__(
        self,
        *,
        get_task_store: Callable[[], Any],
        is_runtime_stale_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._get_task_store = get_task_store
        self._is_runtime_stale_fn = is_runtime_stale_fn
        self._retryable_task: Optional[Dict[str, Any]] = None
        self._retry_lock = threading.Lock()
        self._timings_lock = threading.Lock()
        self._task_timings: Dict[str, Dict[str, float]] = {}
        self._shutdown = False

    def record_task_stage(self, task_id: str, stage: str, mono_ts: Optional[float] = None) -> None:
        """Record monotonic timestamp for a lifecycle stage (bounded LRU/FIFO map)."""
        if not task_id or not stage:
            return
        ts = float(mono_ts if mono_ts is not None else time.monotonic())
        with self._timings_lock:
            entry = self._task_timings.get(task_id)
            if entry is None:
                if len(self._task_timings) >= 256:
                    oldest = next(iter(self._task_timings))
                    self._task_timings.pop(oldest, None)
                entry = {}
                self._task_timings[task_id] = entry
            entry[stage] = ts

    def mark_shutdown(self) -> None:
        self._shutdown = True

    def _is_runtime_inactive(self) -> bool:
        return bool(
            self._shutdown
            or (self._is_runtime_stale_fn is not None and self._is_runtime_stale_fn())
        )

    def finalize_parent(self, req: Any, graph: Any, graph_result: Any) -> Any:
        from contracts.agents.orchestration import FinalTaskOutcome, FinalTaskResult

        if self._is_runtime_inactive():
            return FinalTaskResult(
                task_id=req.task_id,
                session_id=req.session_id,
                conversation_id=req.conversation_id,
                goal=req.goal,
                outcome=FinalTaskOutcome.CANCELLED,
                summary="Skipped finalization due to runtime shutdown or superseded generation.",
                completed_steps=[],
                failed_steps=[],
            )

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
        verified_urls: List[str] = []
        total_facts = 0
        for tid in verified:
            step_res = results[tid]
            sdata = step_res.data if isinstance(getattr(step_res, "data", None), dict) else {}
            if isinstance(sdata.get("artifacts"), list):
                for a in sdata["artifacts"]:
                    if isinstance(a, dict):
                        collected_artifacts.append(a)
                        u = str(a.get("url") or a.get("actual_url") or a.get("source_url") or "").strip()
                        if u and u not in verified_urls:
                            verified_urls.append(u)
            elif isinstance(sdata.get("artifact"), dict):
                collected_artifacts.append(sdata["artifact"])
            elif "buses" in sdata:
                collected_artifacts.append({
                    "artifact_type": "structured_bus_results",
                    "task_id": tid,
                    "data": sdata,
                })
            # Propagate browser destination/extraction artifacts cleanly (WP2/WP3)
            b_url = str(sdata.get("actual_url") or sdata.get("url") or "").strip()
            if b_url.startswith("http") and not any(
                isinstance(a, dict) and a.get("url") == b_url and a.get("task_id") == tid
                for a in collected_artifacts
            ):
                facts = list(sdata.get("collected_facts") or [])
                total_facts += len(facts)
                if b_url not in verified_urls:
                    verified_urls.append(b_url)
                collected_artifacts.append({
                    "artifact_type": "browser_page",
                    "task_id": tid,
                    "url": b_url,
                    "title": str(sdata.get("title") or ""),
                    "excerpt": str(sdata.get("excerpt") or "")[:600],
                    "facts_count": len(facts),
                    "goal_criteria_verified": bool(sdata.get("goal_criteria_verified", True)),
                    "verified": True,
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
        errors_by_step: Dict[str, Any] = {}
        primary_error = ""
        primary_error_type = ""
        if outcome in (FinalTaskOutcome.COMPLETED, FinalTaskOutcome.PARTIALLY_COMPLETED):
            for tid in verified:
                sres = results[tid]
                sdata = sres.data if isinstance(getattr(sres, "data", None), dict) else {}
                msg = str(sdata.get("answer") or sdata.get("summary") or getattr(sres, "message", "") or "").strip()
                if msg and msg not in step_summaries:
                    step_summaries.append(msg)
        for tid in failed:
            fres = results[tid]
            ferr = str(getattr(fres, "error", None) or getattr(fres, "failure_reason", None) or getattr(fres, "message", None) or "").strip()
            ferr_type = str(getattr(fres, "error_type", None) or getattr(fres, "error_code", None) or "").strip()
            if ferr:
                errors_by_step[tid] = {"error": ferr, "error_type": ferr_type or "ExecutionError"}
                if not primary_error:
                    primary_error = ferr
                    primary_error_type = ferr_type or "ExecutionError"
        error_details_payload: Optional[Dict[str, Any]] = None
        if failed or primary_error:
            error_details_payload = {
                "failed_steps": list(failed),
                "primary_error": primary_error or "Task step failed verification or execution.",
                "error_type": primary_error_type or "ExecutionError",
                "errors_by_step": errors_by_step,
            }
        if outcome == FinalTaskOutcome.PARTIALLY_COMPLETED and primary_error:
            done_part = " ".join(step_summaries).strip()
            goal_label = str(getattr(req, "goal", "") or "").strip()
            if done_part and goal_label:
                summary_text = f"{done_part}, but could not complete '{goal_label}': {primary_error}"
            elif done_part:
                summary_text = f"{done_part}, but a step failed: {primary_error}"
            else:
                summary_text = f"Task partially completed with error: {primary_error}"
        elif step_summaries:
            summary_text = " ".join(step_summaries)
        elif outcome == FinalTaskOutcome.FAILED and primary_error:
            summary_text = f"Task failed: {primary_error}"
        elif outcome == FinalTaskOutcome.OUTCOME_UNKNOWN:
            summary_text = primary_error or "Task outcome uncertain; automatic replay prevented."
        else:
            summary_text = f"Task outcome: {outcome.value}"

        current = store.get_canonical_task(req.task_id)
        now_wall = time.time()
        now_mono = time.monotonic()
        with self._timings_lock:
            timings = dict(self._task_timings.get(req.task_id) or {})

        started_wall = float(getattr(current, "created_at", 0.0) or 0.0) if current is not None else 0.0
        if started_wall <= 0.0:
            started_wall = float((getattr(req, "metadata", None) or {}).get("_submitted_wall_at") or now_wall)
        started_at_utc = datetime.fromtimestamp(started_wall, tz=timezone.utc).isoformat()
        completed_at_utc = datetime.fromtimestamp(now_wall, tz=timezone.utc).isoformat()

        submitted_mono = timings.get("submitted_mono") or (getattr(req, "metadata", None) or {}).get("_submitted_mono")
        if isinstance(submitted_mono, (int, float)):
            total_dur_s = max(0.0, float(now_mono - float(submitted_mono)))
        else:
            total_dur_s = max(0.0, float(now_wall - started_wall))

        plan_start = timings.get("planning_started_mono")
        plan_end = timings.get("planning_completed_mono")
        sched_mono = timings.get("scheduled_mono")
        stage_timings_ms: Dict[str, float] = {"total_ms": round(total_dur_s * 1000.0, 2)}
        if plan_start is not None and plan_end is not None:
            stage_timings_ms["planning_ms"] = round(max(0.0, (plan_end - plan_start) * 1000.0), 2)
        if isinstance(submitted_mono, (int, float)) and sched_mono is not None:
            stage_timings_ms["admission_to_schedule_ms"] = round(max(0.0, (sched_mono - float(submitted_mono)) * 1000.0), 2)
        if sched_mono is not None:
            stage_timings_ms["execution_and_verification_ms"] = round(max(0.0, (now_mono - sched_mono) * 1000.0), 2)

        verif_summary = {
            "total_steps": len(expected),
            "verified_steps": len(verified),
            "failed_steps": len(failed),
            "verified_urls": verified_urls,
            "collected_facts_count": total_facts,
            "verified_artifacts_count": len(collected_artifacts),
        }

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
            verification_summary=verif_summary,
            error_details=error_details_payload,
            started_at_utc=started_at_utc,
            completed_at_utc=completed_at_utc,
            duration_seconds=round(total_dur_s, 4),
            metadata={"stage_timings_ms": stage_timings_ms},
        )
        graph_plan_id = str(getattr(graph, "graph_id", "") or "")
        if current is not None:
            # Stale-plan / live-modification CAS guard: never allow an obsolete
            # or fenced graph callback to mutate a newer plan version or settling parent.
            if getattr(current, "modification_pending", False):
                return FinalTaskResult(
                    task_id=req.task_id,
                    session_id=req.session_id,
                    conversation_id=req.conversation_id,
                    goal=current.goal or req.goal,
                    outcome=FinalTaskOutcome.CANCELLED,
                    summary="Skipped stale graph finalization while modification is pending.",
                    completed_steps=verified,
                    failed_steps=failed,
                )
            active_pid = str(getattr(current, "active_plan_id", "") or "")
            if active_pid and graph_plan_id and graph_plan_id != active_pid:
                return FinalTaskResult(
                    task_id=req.task_id,
                    session_id=req.session_id,
                    conversation_id=req.conversation_id,
                    goal=current.goal or req.goal,
                    outcome=FinalTaskOutcome.CANCELLED,
                    summary=f"Skipped stale finalization for superseded plan '{graph_plan_id}' (active='{active_pid}').",
                    completed_steps=verified,
                    failed_steps=failed,
                )
            if graph_plan_id and hasattr(store, "get_task_plan_by_id"):
                try:
                    p_rec = store.get_task_plan_by_id(graph_plan_id)
                    if p_rec and str(p_rec.get("status", "")).upper() in ("FENCED", "SUPERSEDED", "CANCELLED"):
                        return FinalTaskResult(
                            task_id=req.task_id,
                            session_id=req.session_id,
                            conversation_id=req.conversation_id,
                            goal=current.goal or req.goal,
                            outcome=FinalTaskOutcome.CANCELLED,
                            summary=f"Skipped stale finalization for {p_rec.get('status')} plan '{graph_plan_id}'.",
                            completed_steps=verified,
                            failed_steps=failed,
                        )
                except Exception:
                    pass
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
            req_source = str((getattr(req, "metadata", None) or {}).get("source") or "").upper().strip()
            if req_source == "TEXT" and final.outcome.value in ("COMPLETED", "FAILED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
                try:
                    from events.user_stream import emit_user_event  # noqa: PLC0415
                    emit_user_event(
                        "SAM_RESPONSE",
                        final.summary or f"Task {final.outcome.value.lower()}",
                        metadata={
                            "task_id": req.task_id,
                            "request_id": payload["correlation_id"],
                            "session_id": req.session_id,
                            "outcome": final.outcome.value,
                            "source": "TEXT",
                            "error_details": error_details_payload,
                        },
                        session_id=req.session_id,
                    )
                except Exception:
                    pass
            with self._timings_lock:
                self._task_timings.pop(req.task_id, None)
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

        is_verified_ok = verified is True or verif_status in ("OK", "VERIFIED")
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
