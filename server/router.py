"""
REST Router for SAM Desktop Server.
Provides endpoints for health checks, command submission, pending approvals, and system telemetry.
"""

import time
import os
import difflib
import psutil
import hashlib
import mimetypes
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status

from logs.logger import logger
from core.events import get_system_state, audio_frames_received, vad_active
from core.unified_input_pipeline import get_unified_pipeline
from core.confirmation_manager import get_confirmation_manager
from core.pending_interaction import get_pending_interaction_manager
from execution.security.path_sanitizer import (
    get_path_sanitizer,
    PathTraversalError,
    ForbiddenPathError,
)
from security.filesystem_policy import (
    get_filesystem_policy,
    FilePermissionScope,
    ForbiddenResourceError,
    PermissionDeniedError,
)
from execution.adapters.files import FileReadTool
from server.auth import verify_token
from server.schemas import (
    HealthResponse,
    CommandRequest,
    CommandResponse,
    ApprovalItem,
    ApprovalResolutionRequest,
    ApprovalResolutionResponse,
    SystemTelemetryResponse,
    CancelTaskRequest,
    FileDiffRequest,
    FileDiffResponse,
    FileScopeRequest,
    FileScopeResponse,
    FileScopeGrantItem,
    FileScopeRejectedItem,
    FileMetadataResponse,
    FileReadRequest,
    FileReadResponse,
    TaskSummaryItem,
    TaskListResponse,
    TaskDetailResponse,
    TaskEventItem,
    TaskEventsResponse,
    TaskCancelResponse,
    MicrophoneStatusResponse,
    MicrophoneControlRequest,
)

router = APIRouter()
_server_start_time = time.time()


@router.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    """
    Public loopback healthcheck endpoint polled by Tauri on application startup.
    """
    uptime = time.time() - _server_start_time
    return HealthResponse(
        status="ok",
        system_state=get_system_state(),
        uptime_seconds=round(uptime, 2),
        version="2.0.0",
        vad_active=vad_active,
        audio_frames_received=audio_frames_received,
    )


@router.post("/api/commands", response_model=CommandResponse, dependencies=[Depends(verify_token)])
def submit_command(cmd: CommandRequest) -> CommandResponse:
    """
    Submits a user prompt or action request to the UnifiedInputPipeline.
    """
    clean_text = cmd.text.strip()
    if not clean_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Command text cannot be empty."
        )

    meta = dict(cmd.metadata or {})
    meta.setdefault("source", cmd.source)

    pipeline = get_unified_pipeline()
    req_id = pipeline.submit(source=cmd.source, text=clean_text, metadata=meta)

    return CommandResponse(
        request_id=req_id,
        status="SUBMITTED",
        message=f"Command accepted into pipeline with request_id={req_id}"
    )


@router.get("/api/approvals/pending", response_model=List[ApprovalItem], dependencies=[Depends(verify_token)])
def get_pending_approvals() -> List[ApprovalItem]:
    """
    Retrieves the list of active operations currently awaiting human approval.
    Authoritatively backed by ApprovalManager (SQLite trusted_approvals).
    """
    items: List[ApprovalItem] = []
    from security.approval_manager import get_approval_manager
    am = get_approval_manager()
    pending_approvals = am.list_pending_approvals()

    cm = get_confirmation_manager()
    pending_cm = cm.get_pending()

    for app in pending_approvals:
        conf_id = None
        if pending_cm and pending_cm.approval_id == app["approval_id"]:
            conf_id = pending_cm.confirmation_id
        elif pending_cm and pending_cm.goal_id == app["task_id"] and pending_cm.action_name == app["tool_name"]:
            conf_id = pending_cm.confirmation_id

        created_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(app["created_at_utc"]))
        expires_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(app["expires_at_utc"])) if app.get("expires_at_utc") else None

        items.append(
            ApprovalItem(
                approval_id=app["approval_id"],
                confirmation_id=conf_id,
                task_id=app["task_id"],
                tool_name=app["tool_name"],
                operation=app["operation"],
                arguments=app.get("arguments") or {},
                human_preview_text=app["human_preview_text"] or f"Authorize {app['tool_name']}",
                risk_level=app["risk_level"],
                status=app["status"],
                created_at_utc=created_iso,
                expires_at_utc=expires_iso,
            )
        )

    # Include in-flight confirmation if not yet in SQLite items
    if pending_cm and not any(it.approval_id == (pending_cm.approval_id or pending_cm.confirmation_id) for it in items):
        items.append(
            ApprovalItem(
                approval_id=(pending_cm.approval_id or pending_cm.confirmation_id or "pending_1"),
                confirmation_id=pending_cm.confirmation_id,
                task_id=pending_cm.goal_id,
                tool_name=pending_cm.action_name,
                operation=pending_cm.action_name.split(".", 1)[-1] if "." in pending_cm.action_name else pending_cm.action_name,
                arguments=pending_cm.parameters or {},
                human_preview_text=pending_cm.prompt_text or f"Authorize {pending_cm.action_name}",
                risk_level=getattr(pending_cm, "risk_level", "CONFIRMATION_REQUIRED"),
                status="PENDING",
                created_at_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(pending_cm.created_at)),
            )
        )

    return items


@router.post("/api/approvals/resolve", response_model=ApprovalResolutionResponse, dependencies=[Depends(verify_token)])
def resolve_approval(req: ApprovalResolutionRequest) -> ApprovalResolutionResponse:
    """
    Authoritatively records the human operator's decision (APPROVED / REJECTED)
    in ApprovalManager and unblocks the pending task.
    """
    from security.approval_manager import (
        get_approval_manager,
        ApprovalNotFoundError,
        ApprovalExpiredError,
        ProcessInstanceMismatchError,
        InvalidApprovalStateError,
        SecurityViolationError,
    )

    decision = req.decision.upper().strip()
    if decision not in ("APPROVED", "REJECTED"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Decision must be 'APPROVED' or 'REJECTED'."
        )

    cm = get_confirmation_manager()
    pending = cm.get_pending()

    # Determine authoritative approval_id
    appr_id = req.approval_id
    if not appr_id and req.confirmation_id:
        if pending and pending.confirmation_id == req.confirmation_id:
            appr_id = pending.approval_id
    if not appr_id and pending:
        appr_id = pending.approval_id

    if not appr_id:
        return ApprovalResolutionResponse(
            success=False,
            message="No active confirmation pending on server.",
            approval_id=req.approval_id,
            status="NOT_FOUND",
        )

    # 1. Authoritatively record decision in ApprovalManager first
    am = get_approval_manager()
    try:
        am.record_human_decision(
            approval_id=appr_id,
            decision=decision,
            user_id=req.user_id,
            approved_arguments=req.approved_arguments,
        )
    except ApprovalNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ApprovalExpiredError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ProcessInstanceMismatchError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except InvalidApprovalStateError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except (SecurityViolationError, ValueError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # 2. Only on authoritative success, unblock ConfirmationManager and PendingInteractionManager
    outcome = "CONFIRMED" if decision == "APPROVED" else "REJECTED"
    cm.resolve_explicit(outcome, reason=f"REST_API_{outcome}", approval_id=appr_id)

    pim = get_pending_interaction_manager()
    pi = pim.get_active()
    if pi:
        pi.resolved = True
        pi.status = outcome

    return ApprovalResolutionResponse(
        success=True,
        message=f"Approval decision '{decision}' recorded successfully.",
        approval_id=appr_id,
        status=outcome,
    )


@router.get("/api/system/telemetry", response_model=SystemTelemetryResponse, dependencies=[Depends(verify_token)])
def get_telemetry() -> SystemTelemetryResponse:
    """
    Returns real-time host CPU, RAM, Disk, and Task metrics.
    """
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(".")

    from core.task_scheduler import get_task_scheduler
    scheduler = get_task_scheduler()
    active_count = len(scheduler.active_tasks) if hasattr(scheduler, "active_tasks") else 0
    completed_count = len(scheduler.completed_tasks) if hasattr(scheduler, "completed_tasks") else 0

    return SystemTelemetryResponse(
        cpu_percent=psutil.cpu_percent(interval=None),
        memory_percent=mem.percent,
        memory_used_mb=round(mem.used / (1024 * 1024), 1),
        memory_total_mb=round(mem.total / (1024 * 1024), 1),
        disk_percent=disk.percent,
        system_state=get_system_state(),
        active_tasks_count=active_count,
        completed_tasks_count=completed_count,
    )


@router.post("/api/files/diff", response_model=FileDiffResponse, dependencies=[Depends(verify_token)])
def get_file_diff(req: FileDiffRequest) -> FileDiffResponse:
    """
    Computes unified diff for human inspection of proposed file modifications before approval.
    Sanitizes paths to guard against path traversal attacks.
    """
    clean_path = req.file_path.strip()
    if not clean_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File path cannot be empty."
        )

    try:
        sanitizer = get_path_sanitizer()
        resolved_path = sanitizer.sanitize_path(clean_path)
    except (PathTraversalError, ForbiddenPathError) as sec_exc:
        logger.warning(f"[ROUTER] Path traversal rejected for diff: {clean_path} - {sec_exc}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access forbidden: {sec_exc}"
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid file path: {exc}"
        )

    file_exists = resolved_path.exists() and resolved_path.is_file()
    existing_content = ""
    original_size = 0

    if file_exists:
        try:
            with open(resolved_path, "r", encoding="utf-8", errors="replace") as f:
                existing_content = f.read()
            original_size = len(existing_content.encode("utf-8"))
        except Exception as read_err:
            logger.error(f"[ROUTER] Failed to read existing file '{resolved_path}': {read_err}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to read existing file: {read_err}"
            )

    proposed = req.proposed_content
    proposed_size = len(proposed.encode("utf-8"))

    existing_lines = existing_content.splitlines(keepends=True)
    proposed_lines = proposed.splitlines(keepends=True)

    diff_lines = list(difflib.unified_diff(
        existing_lines,
        proposed_lines,
        fromfile=f"a/{resolved_path.name}" if file_exists else "/dev/null",
        tofile=f"b/{resolved_path.name}",
        lineterm="",
    ))
    diff_text = "".join(diff_lines)

    return FileDiffResponse(
        file_path=str(resolved_path),
        exists=file_exists,
        diff=diff_text,
        original_size_bytes=original_size,
        proposed_size_bytes=proposed_size,
    )


@router.post("/api/files/scope", response_model=FileScopeResponse, dependencies=[Depends(verify_token)])
def scope_files(req: FileScopeRequest) -> FileScopeResponse:
    """
    Authoritatively registers explicit permission scopes for user-selected paths.
    Enforces DOS device checks, path traversal checks, and SAM internal database shielding.
    """
    if not req.paths:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Paths list cannot be empty."
        )

    policy = get_filesystem_policy()
    granted_items: List[FileScopeGrantItem] = []
    rejected_items: List[FileScopeRejectedItem] = []

    # Map string scopes to FilePermissionScope enum
    valid_scopes = set()
    for s in req.scopes:
        s_upper = s.upper().strip()
        try:
            valid_scopes.add(FilePermissionScope[s_upper])
        except KeyError:
            pass
    if not valid_scopes:
        valid_scopes = {FilePermissionScope.READ}

    for raw_path in req.paths:
        clean = (raw_path or "").strip()
        if not clean:
            rejected_items.append(FileScopeRejectedItem(path=raw_path, reason="Path is empty."))
            continue

        try:
            canonical = policy.canonicalize_path(clean)
            is_dir = canonical.is_dir() if canonical.exists() else (req.recursive or False)

            grant = policy.grant_scope(
                path=canonical,
                scopes=valid_scopes,
                is_directory=is_dir,
                recursive=req.recursive,
                session_id=req.session_id,
                ttl_seconds=req.ttl_seconds,
            )
            expires_iso = (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(grant.expires_at))
                if grant.expires_at
                else None
            )
            granted_items.append(
                FileScopeGrantItem(
                    path=str(canonical),
                    scopes=[s.value for s in valid_scopes],
                    is_directory=is_dir,
                    expires_at_utc=expires_iso,
                )
            )
        except Exception as e:
            rejected_items.append(FileScopeRejectedItem(path=clean, reason=str(e)))

    success = len(granted_items) > 0
    msg = f"Scoped {len(granted_items)} paths ({len(rejected_items)} rejected)."
    return FileScopeResponse(
        success=success,
        granted=granted_items,
        rejected=rejected_items,
        message=msg,
    )


@router.get("/api/files/metadata", response_model=FileMetadataResponse, dependencies=[Depends(verify_token)])
def get_file_metadata(
    path: str = Query(..., description="Target file path to inspect"),
    session_id: str = Query("desktop_session", description="Session identifier"),
) -> FileMetadataResponse:
    """
    Returns metadata for a file or directory, including size, sha256 hash, and access status.
    Guarded against path traversal and forbidden resources.
    """
    clean_path = path.strip()
    if not clean_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File path cannot be empty."
        )

    policy = get_filesystem_policy()
    sanitizer = get_path_sanitizer()

    try:
        canonical = sanitizer.sanitize_path(clean_path)
    except (PathTraversalError, ForbiddenPathError) as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access forbidden: {e}"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid file path: {e}"
        )

    # Check protected targets in policy
    is_prot, reason = policy.is_protected_target(canonical)
    if is_prot:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access forbidden: {reason}"
        )

    if not canonical.exists():
        return FileMetadataResponse(
            path=str(canonical),
            exists=False,
            is_directory=False,
            size_bytes=0,
            readable=False,
            writable=False,
        )

    is_dir = canonical.is_dir()
    size_bytes = 0
    mtime_iso = None
    sha256_hash = None
    mime_type = None

    try:
        stat_res = canonical.stat()
        mtime_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat_res.st_mtime))
        if not is_dir:
            size_bytes = stat_res.st_size
            mime_type, _ = mimetypes.guess_type(str(canonical))
            if size_bytes <= 10 * 1024 * 1024:
                # Calculate sha256 for files up to 10MB
                hasher = hashlib.sha256()
                with open(canonical, "rb") as f:
                    while chunk := f.read(65536):
                        hasher.update(chunk)
                sha256_hash = hasher.hexdigest()
    except Exception as e:
        logger.warning(f"[ROUTER] Metadata reading error for '{canonical}': {e}")

    # Check read/write permissions
    has_session_grants = bool(policy._grants.get(session_id))
    readable = (not has_session_grants) or policy.check_permission(canonical, FilePermissionScope.READ, session_id=session_id)
    writable = (not has_session_grants) or policy.check_permission(canonical, FilePermissionScope.WRITE, session_id=session_id)

    return FileMetadataResponse(
        path=str(canonical),
        exists=True,
        is_directory=is_dir,
        size_bytes=size_bytes,
        sha256=sha256_hash,
        modified_at_utc=mtime_iso,
        readable=readable,
        writable=writable,
        mime_type=mime_type,
    )


@router.post("/api/files/read", response_model=FileReadResponse, dependencies=[Depends(verify_token)])
def read_file_content(req: FileReadRequest) -> FileReadResponse:
    """
    Safely reads file text content within scoped permissions and size bounds.
    Delegates to FileReadTool for deterministic security and binary file detection.
    """
    clean_path = req.file_path.strip()
    if not clean_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File path cannot be empty."
        )

    from types import SimpleNamespace
    ctx = SimpleNamespace(session_id=req.session_id)
    tool = FileReadTool()
    res = tool.execute(
        params={"file_path": clean_path, "max_bytes": req.max_bytes or (10 * 1024 * 1024)},
        context=ctx,
    )

    if not res.success:
        err_type = res.error_type
        if err_type in ("PermissionDeniedError", "ForbiddenResourceError", "ForbiddenPathError", "PathTraversalError", "SecurityViolationError"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=res.error)
        elif err_type == "FileNotFoundError":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=res.error)
        elif err_type == "BinaryFileError":
            raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=res.error)
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=res.error)

    data = res.data or {}
    return FileReadResponse(
        file_path=data.get("file_path", clean_path),
        content=data.get("content", ""),
        size_bytes=data.get("size", len(data.get("content", ""))),
        truncated=data.get("truncated", False),
        sha256=data.get("sha256", ""),
        encoding="utf-8",
    )


@router.get("/api/tasks", response_model=TaskListResponse, dependencies=[Depends(verify_token)])
def list_tasks(
    status: Optional[str] = Query(None, description="Filter by status: ACTIVE, COMPLETED, FAILED, CANCELLED, etc."),
    session_id: Optional[str] = Query(None, description="Optional session filter"),
    limit: int = Query(50, ge=1, le=200, description="Max tasks to return"),
) -> TaskListResponse:
    """
    Retrieves tasks from authoritative SQLite TaskStateStore.
    """
    from core.task_state_store import get_task_state_store
    store = get_task_state_store()
    c_tasks = store.list_canonical_tasks(status=status, session_id=session_id, limit=limit)
    items = []
    for t in c_tasks:
        duration = None
        if t.completed_at and t.created_at:
            duration = round(t.completed_at - t.created_at, 2)
        elif t.created_at:
            duration = round(time.time() - t.created_at, 2)

        items.append(
            TaskSummaryItem(
                task_id=t.task_id,
                session_id=t.session_id or "default_session",
                goal=t.goal or t.intent or "Agent Task",
                status=t.status,
                active_agent=t.active_agent,
                active_tool=t.active_tool,
                created_at=t.created_at,
                updated_at=t.updated_at,
                completed_at=t.completed_at,
                duration_seconds=duration,
            )
        )
    return TaskListResponse(tasks=items, total=len(items))


@router.get("/api/tasks/{task_id}", response_model=TaskDetailResponse, dependencies=[Depends(verify_token)])
def get_task_detail(task_id: str) -> TaskDetailResponse:
    """
    Returns full details for a task from TaskStateStore.
    """
    from core.task_state_store import get_task_state_store
    from core.task_scheduler import get_task_scheduler

    store = get_task_state_store()
    t = store.get_canonical_task(task_id)
    if not t:
        scheduler = get_task_scheduler()
        s_task = scheduler._tasks.get(task_id) if hasattr(scheduler, "_tasks") else None
        if not s_task:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Task '{task_id}' not found.")
        duration = round(time.time() - s_task.created_at, 2)
        return TaskDetailResponse(
            task_id=s_task.task_id,
            session_id=s_task.session_id or "default_session",
            conversation_id="",
            goal=s_task.command or "Executing task",
            intent=s_task.intent,
            status=s_task.status.value if hasattr(s_task.status, "value") else str(s_task.status),
            priority=s_task.priority.name if hasattr(s_task.priority, "name") else str(s_task.priority),
            active_agent=s_task.agent_id,
            active_tool=s_task.current_action,
            created_at=s_task.created_at,
            updated_at=s_task.last_progress_at or s_task.created_at,
            completed_at=s_task.completed_at,
            duration_seconds=duration,
            variables={},
            checkpoints=[],
            verified_artifacts=[],
            recovery_state={},
        )

    duration = None
    if t.completed_at and t.created_at:
        duration = round(t.completed_at - t.created_at, 2)
    elif t.created_at:
        duration = round(time.time() - t.created_at, 2)

    return TaskDetailResponse(
        task_id=t.task_id,
        session_id=t.session_id or "default_session",
        conversation_id=t.conversation_id or "",
        goal=t.goal or t.intent or "Agent Task",
        intent=t.intent or "",
        status=t.status,
        priority=t.priority or "NORMAL",
        active_agent=t.active_agent,
        active_tool=t.active_tool,
        pending_question=t.pending_question,
        waiting_reason=t.waiting_reason,
        created_at=t.created_at,
        updated_at=t.updated_at,
        completed_at=t.completed_at,
        duration_seconds=duration,
        variables=t.variables if isinstance(t.variables, dict) else {},
        checkpoints=t.checkpoints if isinstance(t.checkpoints, list) else [],
        verified_artifacts=t.verified_artifacts if isinstance(t.verified_artifacts, list) else [],
        recovery_state=t.recovery_state if isinstance(t.recovery_state, dict) else {},
    )


@router.get("/api/tasks/{task_id}/events", response_model=TaskEventsResponse, dependencies=[Depends(verify_token)])
def get_task_events(
    task_id: str,
    limit: int = Query(100, ge=1, le=500, description="Max events to return"),
) -> TaskEventsResponse:
    """
    Returns persisted timeline events for a task.
    """
    from core.task_state_store import get_task_state_store
    store = get_task_state_store()
    raw_events = store.get_task_events(task_id, limit=limit)
    items = []
    for ev in raw_events:
        items.append(
            TaskEventItem(
                event_id=ev["event_id"],
                task_id=ev["task_id"],
                execution_id=ev.get("execution_id", ""),
                event_type=ev["event_type"],
                timestamp=ev["timestamp"],
                payload=ev.get("payload", {}),
            )
        )
    return TaskEventsResponse(task_id=task_id, events=items)


@router.post("/api/tasks/{task_id}/cancel", response_model=TaskCancelResponse, dependencies=[Depends(verify_token)])
def cancel_task_endpoint(
    task_id: str,
    req: Optional[CancelTaskRequest] = None,
) -> TaskCancelResponse:
    """
    Authoritatively cancels a task via TaskScheduler.
    """
    from core.task_scheduler import get_task_scheduler
    from core.task_state_store import get_task_state_store

    reason = req.reason if req and req.reason else "Cancelled by user via desktop UI"
    scheduler = get_task_scheduler()
    cancelled = scheduler.cancel_task(task_id, reason=reason)

    store = get_task_state_store()
    c_task = store.get_canonical_task(task_id)
    new_status = c_task.status if c_task else ("CANCELLED" if cancelled else "NOT_FOUND")

    return TaskCancelResponse(
        task_id=task_id,
        success=cancelled,
        message=f"Task cancellation {'succeeded' if cancelled else 'ignored or already terminal'}.",
        status=new_status,
    )


@router.get("/api/agents", dependencies=[Depends(verify_token)])
def get_agents_telemetry() -> Dict[str, Any]:
    """
    Live operational telemetry for Coordinator, Planner, Executor, Verifier and worker pool.
    Authoritatively backed by core.orchestrator.get_agents_panel_state().
    """
    from core.orchestrator import get_orchestrator
    orch = get_orchestrator()
    return orch.get_agents_panel_state()


@router.get("/api/files/permissions", dependencies=[Depends(verify_token)])
def get_filesystem_permissions() -> Dict[str, Any]:
    """
    Returns authorized filesystem scopes, protected paths, and recent cryptographic audit records.
    """
    from security.filesystem_policy import get_filesystem_policy
    policy = get_filesystem_policy()

    active_grants = []
    with policy._lock:
        for sid, grants in policy._grants.items():
            for g in grants:
                if g.is_valid:
                    active_grants.append({
                        "path": str(g.canonical_path),
                        "scopes": [s.value for s in g.scopes],
                        "is_directory": g.is_directory,
                        "recursive": g.recursive,
                        "session_id": g.session_id,
                        "task_id": g.task_id,
                        "granted_at": g.granted_at,
                    })

    recent_audits = []
    try:
        from core.task_state_store import get_task_state_store
        store = get_task_state_store()
        with store._get_connection() as conn:
            rows = conn.execute(
                "SELECT entry_id, event_type, target_resource, decision, user_id, timestamp_utc "
                "FROM trusted_audit_ledger ORDER BY id DESC LIMIT 15"
            ).fetchall()
            for r in rows:
                recent_audits.append({
                    "entry_id": r[0],
                    "event_type": r[1],
                    "target_resource": r[2],
                    "decision": r[3],
                    "user_id": r[4],
                    "timestamp": r[5],
                })
    except Exception as ae:
        logger.debug(f"[Router] Audit query notice: {ae}")

    return {
        "project_root": str(policy.project_root),
        "path_sanitizer_enabled": True,
        "protected_paths": [str(p) for p in policy.internal_protected_paths],
        "active_grants": active_grants,
        "recent_audit_records": recent_audits,
    }


@router.get("/api/settings", dependencies=[Depends(verify_token)])
def get_runtime_settings() -> Dict[str, Any]:
    """
    Retrieves safe runtime settings from ConfigManager.
    """
    from services.config_manager import get_config_manager
    cm = get_config_manager()
    return {
        "status": "ok",
        "settings": cm.get_safe_runtime_settings(),
    }


@router.post("/api/settings", dependencies=[Depends(verify_token)])
def update_runtime_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validates and updates runtime settings via ConfigManager.
    """
    from services.config_manager import get_config_manager
    cm = get_config_manager()
    success, errors = cm.update_safe_runtime_settings(updates)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"message": "Failed to update settings", "errors": errors}
        )
    return {
        "status": "ok",
        "message": "Settings updated successfully",
        "settings": cm.get_safe_runtime_settings(),
    }


@router.get("/api/audio/microphone", response_model=MicrophoneStatusResponse, dependencies=[Depends(verify_token)])
def get_microphone_status() -> MicrophoneStatusResponse:
    """
    Retrieves authoritative microphone status from AudioInputRuntime.
    """
    try:
        from services.audio.audio_input_runtime import get_audio_input_runtime
        air = get_audio_input_runtime()
        return MicrophoneStatusResponse(
            status="ON" if air.is_listening else ("MUTED" if air.is_running else "OFF"),
            listening=air.is_listening,
            streaming=air.is_running,
            device_name=getattr(air, "_device_name", ""),
        )
    except Exception as e:
        logger.warning(f"[ROUTER] Error getting mic status: {e}")
        return MicrophoneStatusResponse(status="OFF", listening=False, streaming=False, device_name="")


@router.post("/api/audio/microphone", response_model=MicrophoneStatusResponse, dependencies=[Depends(verify_token)])
def set_microphone_status(req: MicrophoneControlRequest) -> MicrophoneStatusResponse:
    """
    Updates microphone listening state (enable, disable, toggle) via AudioInputRuntime.
    Broadcasts MIC_STATUS_CHANGED event to all connected WebSocket clients.
    """
    try:
        from services.audio.audio_input_runtime import get_audio_input_runtime
        air = get_audio_input_runtime()
        if req.action == "toggle":
            air.toggle_listening()
        elif req.action == "enable" or req.listening is True:
            air.set_listening(True)
        elif req.action == "disable" or req.listening is False:
            air.set_listening(False)
        elif req.listening is not None:
            air.set_listening(req.listening)

        status_str = "ON" if air.is_listening else ("MUTED" if air.is_running else "OFF")

        # Broadcast change to all connected WebSocket clients
        try:
            from server.ws import ws_manager
            if ws_manager._loop and ws_manager._loop.is_running():
                import asyncio
                asyncio.run_coroutine_threadsafe(
                    ws_manager.broadcast({
                        "type": "MIC_STATUS_CHANGED",
                        "status": status_str,
                        "listening": air.is_listening,
                        "streaming": air.is_running,
                        "device_name": getattr(air, "_device_name", ""),
                        "timestamp": time.time(),
                    }),
                    ws_manager._loop
                )
        except Exception as ws_err:
            logger.debug(f"[ROUTER] WebSocket broadcast error: {ws_err}")

        return MicrophoneStatusResponse(
            status=status_str,
            listening=air.is_listening,
            streaming=air.is_running,
            device_name=getattr(air, "_device_name", ""),
        )
    except Exception as e:
        logger.warning(f"[ROUTER] Error setting mic status: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update microphone state: {e}"
        )





