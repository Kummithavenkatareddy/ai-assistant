"""Deterministic Read-Only Task Activity Projections from TaskStateStore."""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from contracts.events import TaskActivityProjection


_SENSITIVE_URL_QUERY_KEYS = frozenset({
    "token", "access_token", "refresh_token", "id_token", "code", "secret",
    "password", "passwd", "key", "apikey", "api_key", "auth", "session",
    "sid", "cookie", "jwt", "bearer", "sig", "signature", "credential",
})
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _redact_safe_url(raw_url: Any) -> Optional[str]:
    text = str(raw_url or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
        if not parts.scheme and not parts.netloc:
            return text[:180]
        q_pairs = parse_qsl(parts.query, keep_blank_values=True)
        safe_q = [
            (k, "[REDACTED]" if k.lower() in _SENSITIVE_URL_QUERY_KEYS or any(s in k.lower() for s in ("token", "secret", "password", "auth", "key")) else v)
            for k, v in q_pairs
        ]
        cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(safe_q), ""))
        return cleaned[:220]
    except Exception:
        return None


def _clean_short_text(raw: Any, max_len: int = 180) -> Optional[str]:
    if raw is None:
        return None
    txt = _HTML_TAG_RE.sub(" ", str(raw)).strip()
    txt = re.sub(r"\s+", " ", txt)
    if not txt:
        return None
    return (txt[: max_len - 1] + "...") if len(txt) > max_len else txt


def sanitize_browser_progress(raw: Any) -> Optional[Dict[str, Any]]:
    """Build a redacted, read-only browser progress summary for frontend status display.

    Never exposes raw page HTML, DOM dumps, cookies, query secrets, or model reasoning traces.
    """
    if raw is None:
        return None
    get = (lambda k, d=None: raw.get(k, d)) if isinstance(raw, dict) else (lambda k, d=None: getattr(raw, k, d))
    current_ms = _clean_short_text(get("current_milestone"), 100)
    completed_ms = [str(m)[:80] for m in (get("completed_milestones") or []) if m][:12]
    pending_ms = [str(m)[:80] for m in (get("pending_milestones") or []) if m][:12]
    state = get("state")
    if hasattr(state, "value"):
        state = state.value
    paused_reason = _clean_short_text(get("paused_reason") or get("pause_reason") or get("waiting_reason"), 160)
    safe_url = _redact_safe_url(get("safe_url") or get("current_url") or get("url"))
    verified_ops = get("verified_completed_operations") or []
    facts = get("collected_facts") or []
    verified_summary = _clean_short_text(get("verified_summary") or get("final_summary") or get("result_summary"), 200)
    if verified_summary is None and verified_ops:
        last_op = verified_ops[-1]
        if isinstance(last_op, dict):
            op_name = last_op.get("action") or last_op.get("operation") or "step"
            verified_summary = _clean_short_text(f"Verified {len(verified_ops)} browser operation(s); latest: {op_name}", 200)
    if not any([current_ms, completed_ms, pending_ms, safe_url, paused_reason, verified_summary, verified_ops, facts]):
        return None
    return {
        "current_milestone": current_ms,
        "completed_milestones": completed_ms,
        "pending_milestones": pending_ms,
        "state": str(state) if state else None,
        "paused_reason": paused_reason,
        "safe_url": safe_url,
        "verified_actions_count": len(verified_ops) if isinstance(verified_ops, list) else int(get("verified_actions_count") or 0),
        "collected_facts_count": len(facts) if isinstance(facts, list) else int(get("collected_facts_count") or 0),
        "verified_summary": verified_summary,
    }


_PROCESS_START_WALL_TIME = time.time()


def is_parked_historical_task(
    task: Any,
    *,
    live_approval_task_ids: Optional[set] = None,
    stale_before_ts: Optional[float] = None,
) -> bool:
    """Return True when a nonterminal WAITING_FOR_USER record is a parked historical entry rather than active work."""
    status = str(getattr(task, "status", "") or "").upper()
    if status != "WAITING_FOR_USER":
        return False
    if bool(getattr(task, "modification_pending", False)):
        return False
    tid = str(getattr(task, "task_id", "") or "")
    if live_approval_task_ids and tid in live_approval_task_ids:
        return False
    reason = str(getattr(task, "waiting_reason", "") or "").strip().lower()
    if reason == "recovery requires review of the original request":
        return True
    cutoff = stale_before_ts if stale_before_ts is not None else (_PROCESS_START_WALL_TIME - 3600.0)
    updated_at = getattr(task, "updated_at", None)
    if isinstance(updated_at, (int, float)) and updated_at < cutoff:
        return True
    return False


def project_task_summary(
    task: Any,
    plan: Optional[Dict[str, Any]] = None,
    *,
    live_approval_task_ids: Optional[set] = None,
    browser_context: Any = None,
) -> TaskActivityProjection:
    """Derive a read-only TaskActivityProjection from a CanonicalTaskState record."""
    recovery = task.recovery_state if isinstance(getattr(task, "recovery_state", None), dict) else {}
    final = recovery.get("final_result", {})
    final = final if isinstance(final, dict) else {}

    verified = (
        task.status == "COMPLETED"
        and final.get("outcome") == "COMPLETED"
        and bool(final.get("completed_steps"))
        and not final.get("failed_steps")
    )

    tool = getattr(task, "active_tool", None) or ""
    phase: Optional[str] = None
    summary: Optional[str] = None
    agent = getattr(task, "active_agent", None)
    step_index: Optional[int] = None
    step_count: Optional[int] = None

    variables = getattr(task, "variables", None)
    steps = variables.get("operational_steps", {}) if isinstance(variables, dict) else {}
    steps = steps if isinstance(steps, dict) else {}

    if task.status == "RUNNING":
        if len(steps) == 1:
            step_id, activity = next(iter(steps.items()))
            if isinstance(activity, dict):
                tool = activity.get("tool", "")
                agent = "verifier" if activity.get("phase") == "verifying" else "executor"
                if activity.get("phase") == "verifying":
                    phase, summary = "verifying", "Checking the result of the current step"
            plan_steps = (plan or {}).get("plan_data", {}).get("tasks", [])
            ids = [str(s.get("step_id") or s.get("task_id")) for s in plan_steps if isinstance(s, dict)]
            if step_id in ids:
                step_index, step_count = ids.index(step_id) + 1, len(ids)

        if phase != "verifying" and tool in {
            "web_search", "search_web", "search", "retrieve", "search_documents",
            "browser.search", "spotify.search", "files.read", "files.list",
        }:
            phase, summary = "searching", "Searching for information"
        elif phase != "verifying" and tool in {"connect", "connect_service"}:
            phase, summary = "connecting", "Connecting to a service"
        elif phase != "verifying" and tool in {"open_calculator", "launch_calculator"}:
            summary = "Opening Calculator"
        elif phase != "verifying" and tool == "desktop.open_app":
            summary = "Opening an application"
        elif len(steps) > 1 or agent == "orchestrator":
            phase, summary = "coordinating", "Coordinating task steps"
            agent = "orchestrator"

    if verified:
        verification_state = "verified"
    elif task.status == "VERIFYING" or phase == "verifying":
        verification_state = "verifying"
    else:
        verification_state = "unknown"

    modification_pending = bool(getattr(task, "modification_pending", False))
    if modification_pending and task.status in ("RUNNING", "PLANNING"):
        phase = "coordinating"
        summary = "Updating execution plan"

    active_plan_id = getattr(task, "active_plan_id", None) or (plan.get("plan_id") if isinstance(plan, dict) else None)
    active_plan_version = getattr(task, "active_plan_version", None) or (plan.get("version") if isinstance(plan, dict) else None)
    mod_status = recovery.get("last_modification_status") if isinstance(recovery, dict) else None

    created_at = getattr(task, "created_at", None)
    completed_at = getattr(task, "completed_at", None)
    duration = round((completed_at or time.time()) - created_at, 2) if created_at else None
    parked_hist = is_parked_historical_task(task, live_approval_task_ids=live_approval_task_ids)
    raw_bp = (
        browser_context
        or (variables.get("browser_progress") if isinstance(variables, dict) else None)
        or (recovery.get("browser_progress") if isinstance(recovery, dict) else None)
        or (recovery.get("browser_context") if isinstance(recovery, dict) else None)
    )
    if raw_bp is None and final and str(tool or "").startswith("browser"):
        raw_bp = {
            "state": task.status,
            "verified_summary": final.get("summary") or final.get("message"),
        }
    browser_progress = sanitize_browser_progress(raw_bp)

    return TaskActivityProjection(
        task_id=task.task_id,
        session_id=getattr(task, "session_id", "default_session") or "default_session",
        goal=getattr(task, "goal", "") or "",
        status=task.status,
        active_agent=agent,
        active_tool=getattr(task, "active_tool", None),
        created_at=created_at,
        updated_at=getattr(task, "updated_at", None),
        completed_at=completed_at,
        duration_seconds=duration,
        task_version=getattr(task, "task_version", 1) or 1,
        context_version=getattr(task, "context_version", 1) or 1,
        parent_task_id=getattr(task, "parent_task_id", None),
        correlation_id=task.task_id,
        activity_phase=phase,
        activity_summary=summary,
        step_index=step_index,
        step_count=step_count,
        verification_state=verification_state,
        active_plan_id=active_plan_id,
        active_plan_version=active_plan_version,
        modification_pending=modification_pending,
        modification_status=mod_status,
        is_parked_historical=parked_hist,
        browser_progress=browser_progress,
    )


def project_tasks_snapshot(
    task_store: Any,
    *,
    status: Optional[str] = None,
    session_id: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """Build deterministic task snapshot dictionaries straight from durable SQLite TaskStateStore."""
    if task_store is None:
        return []
    tasks = task_store.list_canonical_tasks(status=status, session_id=session_id, limit=limit)
    out: List[Dict[str, Any]] = []
    for t in tasks:
        plan = task_store.get_latest_task_plan(t.task_id) if t.status == "RUNNING" else None
        b_ctx = None
        v = getattr(t, "variables", None)
        bt_id = (v.get("browser_task_id") if isinstance(v, dict) else None) or (t.task_id if str(t.task_id).startswith("btask_") else None)
        if bt_id and hasattr(task_store, "load_browser_task_context"):
            try:
                b_ctx = task_store.load_browser_task_context(str(bt_id))
            except Exception:
                b_ctx = None
        out.append(project_task_summary(t, plan, browser_context=b_ctx).to_dict())
    return out


__all__ = ["project_task_summary", "project_tasks_snapshot", "sanitize_browser_progress"]
