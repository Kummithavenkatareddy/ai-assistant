"""
REST Router for SAM Desktop Server.
Provides endpoints for health checks, command submission, pending approvals, and system telemetry.
"""

import time
import threading
import os
import difflib
import psutil
import hashlib
import mimetypes
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from logs.logger import logger
from events.state import (
    get_audio_frames_received,
    get_system_state,
    get_vad_active,
)
from interaction.input_pipeline import get_unified_pipeline
from interaction.pending.confirmation_manager import get_confirmation_manager
from interaction.pending.pending_interaction import get_pending_interaction_manager
from capabilities.filesystem.path_sanitizer import (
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
from capabilities.filesystem.tools import FileReadTool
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
    ModifyTaskRequest,
    TaskModifyResponse,
    MicrophoneStatusResponse,
    MicrophoneControlRequest,
    PerceptionStartRequest,
    PerceptionActionResponse,
    PerceptionStatusResponse,
    SafetyStatusResponse,
    SafetyActionRequest,
    SafetyActionResponse,
)

router = APIRouter()
_server_start_time = time.time()
_BOOTSTRAP_CODES: Dict[str, float] = {}
_BOOTSTRAP_LOCK = threading.Lock()


class BootstrapExchangeRequest(BaseModel):
    code: str = Field(..., min_length=8, max_length=128)


@router.post("/api/auth/bootstrap-issue", dependencies=[Depends(verify_token)])
def issue_dashboard_bootstrap_code() -> Dict[str, Any]:
    """Issue a single-use, short-lived (30s) loopback bootstrap code for the React dashboard.

    Called exclusively by authenticated launcher/client; avoids placing SAM_AUTH_TOKEN
    in URL query parameters, CLI arguments, or JS bundles.
    """
    import secrets
    now = time.time()
    with _BOOTSTRAP_LOCK:
        for k, exp in list(_BOOTSTRAP_CODES.items()):
            if exp <= now:
                _BOOTSTRAP_CODES.pop(k, None)
        while len(_BOOTSTRAP_CODES) >= 16:
            _BOOTSTRAP_CODES.pop(next(iter(_BOOTSTRAP_CODES)))
        code = secrets.token_urlsafe(24)
        _BOOTSTRAP_CODES[code] = now + 30.0
    return {"code": code, "expires_in": 30}


@router.post("/api/auth/bootstrap-exchange")
def exchange_dashboard_bootstrap_code(req: BootstrapExchangeRequest, request: Request) -> Dict[str, Any]:
    """Exchange a single-use bootstrap code (loopback-only) for the active session token."""
    from server.auth import get_session_token
    client_host = request.client.host if request.client else "unknown"
    if client_host not in ("127.0.0.1", "localhost", "::1", "testclient"):
        raise HTTPException(status_code=403, detail="Loopback only")
    now = time.time()
    with _BOOTSTRAP_LOCK:
        exp = _BOOTSTRAP_CODES.pop(req.code, None)
    if exp is None or exp <= now:
        raise HTTPException(status_code=401, detail="Invalid or expired bootstrap code")
    return {"token": get_session_token() or ""}


@router.get("/health", response_model=HealthResponse)
def get_health(request: Request) -> HealthResponse:
    """
    Public loopback healthcheck endpoint polled by Tauri on application startup.
    """
    uptime = time.time() - _server_start_time
    rt = getattr(request.app.state, "runtime", None)
    app_ready = bool(getattr(request.app.state, "execution_ready", False))
    if rt is not None and (getattr(rt, "is_shutdown", False) or getattr(getattr(rt, "scheduler", None), "is_shutdown", False)):
        app_ready = False
    return HealthResponse(
        status="ok",
        execution_ready=app_ready,
        system_state=get_system_state(),
        uptime_seconds=round(uptime, 2),
        version="2.0.0",
        vad_active=get_vad_active(),
        audio_frames_received=get_audio_frames_received(),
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
    if "user_id" in meta:
        from server.auth import resolve_server_user_id  # noqa: PLC0415

        server_uid = resolve_server_user_id()
        if str(meta.get("user_id") or "").strip() not in ("", server_uid, "desktop_user"):
            logger.warning(f"[REST] Overriding client-supplied user_id with authoritative server identity {server_uid!r}.")
        meta["user_id"] = server_uid
    meta.setdefault("source", cmd.source)

    pipeline = get_unified_pipeline()
    req_id = pipeline.submit(source=cmd.source, text=clean_text, metadata=meta)

    return CommandResponse(
        request_id=req_id,
        status="SUBMITTED",
        message=f"Command accepted into pipeline with request_id={req_id}"
    )


@router.get("/api/approvals/pending", response_model=List[ApprovalItem], dependencies=[Depends(verify_token)])
def get_pending_approvals(
    session_id: Optional[str] = Query(None, description="Optional session filter"),
    parent_task_id: Optional[str] = Query(None, description="Optional parent task filter"),
) -> List[ApprovalItem]:
    """
    Retrieves the list of active operations currently awaiting human approval.
    Authoritatively backed by ApprovalManager (SQLite trusted_approvals).
    Only exposes UI-safe fields (never capabilities, signatures, or secrets).
    """
    items: List[ApprovalItem] = []
    from security.approval_manager import ApprovalManager, get_approval_manager
    am = get_approval_manager()
    try:
        am.expire_overdue_approvals()
    except Exception:
        pass
    pending_approvals = am.list_pending_approvals(session_id=session_id, parent_task_id=parent_task_id)

    cm = get_confirmation_manager()
    pending_cm = cm.get_pending()

    for app in pending_approvals:
        conf_id = app.get("confirmation_id") or None
        if not conf_id and pending_cm and pending_cm.approval_id == app["approval_id"]:
            conf_id = pending_cm.confirmation_id
        elif not conf_id and pending_cm and pending_cm.goal_id == app["task_id"] and pending_cm.action_name == app["tool_name"]:
            conf_id = pending_cm.confirmation_id

        pub = ApprovalManager.to_public_approval_dict(app)
        if conf_id and not pub.get("confirmation_id"):
            pub["confirmation_id"] = conf_id
        if not pub.get("human_preview_text"):
            pub["human_preview_text"] = f"Authorize {app['tool_name']}"
        items.append(ApprovalItem(**pub))

    # Include in-flight confirmation if not yet in SQLite items
    if pending_cm and not any(it.approval_id == (pending_cm.approval_id or pending_cm.confirmation_id) for it in items):
        safe_cm_args = {
            k: v for k, v in (pending_cm.parameters or {}).items()
            if not str(k).startswith("_") and k not in ("capability", "signature", "secret", "token")
        }
        items.append(
            ApprovalItem(
                approval_id=(pending_cm.approval_id or pending_cm.confirmation_id or "pending_1"),
                confirmation_id=pending_cm.confirmation_id,
                task_id=pending_cm.goal_id,
                tool_name=pending_cm.action_name,
                operation=pending_cm.action_name.split(".", 1)[-1] if "." in pending_cm.action_name else pending_cm.action_name,
                arguments=safe_cm_args,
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
    via the canonical Orchestrator control plane and triggers safe resumption or rejection.
    """
    from orchestration.orchestrator import get_orchestrator

    decision = req.decision.upper().strip()
    if decision not in ("APPROVED", "REJECTED"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Decision must be 'APPROVED' or 'REJECTED'."
        )

    cm = get_confirmation_manager()
    pending = cm.get_pending()

    # Determine authoritative approval_id when omitted (never cross session boundaries)
    appr_id = req.approval_id
    pending_sess = getattr(pending, "session_id", None) if pending else None
    same_session_pending = pending is not None and (
        not req.session_id or not pending_sess or pending_sess == req.session_id
    )
    if not appr_id and req.confirmation_id:
        if same_session_pending and pending.confirmation_id == req.confirmation_id:
            appr_id = pending.approval_id
    if not appr_id and same_session_pending:
        appr_id = pending.approval_id

    if not appr_id and not req.confirmation_id:
        return ApprovalResolutionResponse(
            success=False,
            message="No active confirmation pending on server.",
            approval_id=req.approval_id,
            status="NOT_FOUND",
            error_code="APPROVAL_NOT_FOUND",
        )

    res = get_orchestrator().resolve_approval(
        decision=decision,
        approval_id=appr_id,
        confirmation_id=req.confirmation_id,
        user_id=req.user_id,
        session_id=req.session_id,
        parent_task_id=req.parent_task_id,
        plan_id=req.plan_id,
        plan_version=req.plan_version,
        approved_arguments=req.approved_arguments,
        approval_method="UI_BUTTON",
        reason=req.reason,
    )

    err_code = res.get("error_code")
    if err_code == "APPROVAL_NOT_FOUND":
        # Check PendingInteractionManager fallback for legacy clarification dialogs
        pim = get_pending_interaction_manager()
        pi = pim.get_active()
        if pi and (not req.confirmation_id or pi.interaction_id == req.confirmation_id):
            outcome = "CONFIRMED" if decision == "APPROVED" else "REJECTED"
            pi.resolved = True
            pi.status = outcome
            return ApprovalResolutionResponse(
                success=True,
                message=f"Pending interaction {decision.lower()}.",
                approval_id=pi.interaction_id,
                status=outcome,
            )
        if req.approval_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=res.get("message", "Approval not found."))
        return ApprovalResolutionResponse(
            success=False,
            message="No active confirmation pending on server.",
            approval_id=req.approval_id,
            status="NOT_FOUND",
            error_code="APPROVAL_NOT_FOUND",
        )

    if not res.get("success") and not res.get("idempotent"):
        if err_code in (
            "APPROVAL_EXPIRED",
            "ProcessInstanceMismatchError",
            "InvalidApprovalStateError",
            "CONFLICTING_DECISION",
            "SESSION_MISMATCH",
            "PARENT_TASK_MISMATCH",
            "PLAN_MISMATCH",
            "PLAN_VERSION_MISMATCH",
            "STALE_PLAN_VERSION",
            "ALREADY_IN_FLIGHT_OR_CONSUMED",
            "PARENT_CANCELLED",
            "PARENT_COMPLETED",
            "PARENT_FAILED",
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=res.get("message", "Approval conflict."))
        if err_code in ("ApprovalBindingMismatchError", "SecurityViolationError", "INVALID_DECISION"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=res.get("message", "Invalid approval resolution."))

    outcome = "CONFIRMED" if res.get("status") == "APPROVED" else str(res.get("status") or decision)
    return ApprovalResolutionResponse(
        success=bool(res.get("success", False)),
        message=str(res.get("message") or f"Approval decision '{decision}' processed."),
        approval_id=res.get("approval_id") or appr_id,
        status=outcome,
        task_id=res.get("task_id"),
        parent_task_id=res.get("parent_task_id"),
        step_id=res.get("step_id"),
        resumed=bool(res.get("resumed", False)),
        idempotent=bool(res.get("idempotent", False)),
        error_code=err_code,
    )


@router.get("/api/system/telemetry", response_model=SystemTelemetryResponse, dependencies=[Depends(verify_token)])
def get_telemetry() -> SystemTelemetryResponse:
    """
    Returns real-time host CPU, RAM, Disk, and Task metrics.
    """
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(".")

    from persistence.task_state_store import get_task_state_store
    from events.projections.tasks import is_parked_historical_task
    from security.approval_manager import get_approval_manager
    store = get_task_state_store()
    live_approval_ids = set()
    try:
        for app in get_approval_manager().list_pending_approvals():
            tid = app.get("parent_task_id") or app.get("task_id")
            if tid:
                live_approval_ids.add(str(tid))
    except Exception:
        pass
    active_count = sum(
        1 for t in store.get_nonterminal_canonical_tasks()
        if not is_parked_historical_task(t, live_approval_task_ids=live_approval_ids)
    )
    completed_count = len(store.list_canonical_tasks(status="COMPLETED", limit=500)) + len(
        store.list_canonical_tasks(status="PARTIALLY_COMPLETED", limit=500)
    )

    from events.telemetry import get_telemetry_collector
    telemetry_snap = get_telemetry_collector().snapshot()

    return SystemTelemetryResponse(
        cpu_percent=psutil.cpu_percent(interval=None),
        memory_percent=mem.percent,
        memory_used_mb=round(mem.used / (1024 * 1024), 1),
        memory_total_mb=round(mem.total / (1024 * 1024), 1),
        disk_percent=disk.percent,
        system_state=get_system_state(),
        active_tasks_count=active_count,
        completed_tasks_count=completed_count,
        telemetry=telemetry_snap,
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
    include_parked: bool = Query(False, description="Include parked historical review tasks in ACTIVE filter"),
) -> TaskListResponse:
    """
    Retrieves tasks from authoritative SQLite TaskStateStore.
    """
    from persistence.task_state_store import get_task_state_store
    from events.projections.tasks import project_task_summary
    from security.approval_manager import get_approval_manager
    store = get_task_state_store()
    live_approval_ids = set()
    try:
        for app in get_approval_manager().list_pending_approvals(session_id=session_id):
            tid = app.get("parent_task_id") or app.get("task_id")
            if tid:
                live_approval_ids.add(str(tid))
    except Exception:
        pass
    c_tasks = store.list_canonical_tasks(status=status, session_id=session_id, limit=limit)
    items = []
    for t in c_tasks:
        b_ctx = None
        tv = getattr(t, "variables", None)
        bt_id = (tv.get("browser_task_id") if isinstance(tv, dict) else None) or (t.task_id if str(t.task_id).startswith("btask_") else None)
        if bt_id and hasattr(store, "load_browser_task_context"):
            try:
                b_ctx = store.load_browser_task_context(str(bt_id))
            except Exception:
                b_ctx = None
        proj = project_task_summary(
            t,
            store.get_latest_task_plan(t.task_id) if t.status == "RUNNING" else None,
            live_approval_task_ids=live_approval_ids,
            browser_context=b_ctx,
        )
        if status and status.upper().strip() == "ACTIVE" and not include_parked and proj.is_parked_historical:
            continue
        items.append(TaskSummaryItem(**proj.to_dict()))
    return TaskListResponse(tasks=items, total=len(items))


@router.get("/api/tasks/{task_id}", response_model=TaskDetailResponse, dependencies=[Depends(verify_token)])
def get_task_detail(
    task_id: str,
    session_id: Optional[str] = Query(None, description="Optional session ownership verification filter"),
) -> TaskDetailResponse:
    """
    Returns full details for a task from TaskStateStore.
    """
    from persistence.task_state_store import get_task_state_store
    from orchestration.orchestrator import get_orchestrator

    store = get_task_state_store()
    t = store.get_canonical_task(task_id)
    if t and session_id and t.session_id and t.session_id != session_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Task belongs to another session.",
        )
    if not t:
        sched = get_orchestrator().get_scheduler()
        s_task = sched.inspect_task(task_id) if hasattr(sched, "inspect_task") else None
        if not s_task:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Task '{task_id}' not found.")
        duration = round(time.time() - s_task.created_at, 2) if getattr(s_task, "created_at", None) else None
        return TaskDetailResponse(
            task_id=s_task.task_id,
            session_id=s_task.session_id or "default_session",
            conversation_id="",
            goal=getattr(s_task, "goal", "") or getattr(s_task, "command", "") or "Executing task",
            intent="",
            status=s_task.status.value if hasattr(s_task.status, "value") else str(s_task.status),
            priority=str(getattr(s_task, "priority", "NORMAL")),
            active_agent=None,
            active_tool=getattr(s_task, "tool_name", None),
            created_at=getattr(s_task, "created_at", time.time()),
            updated_at=getattr(s_task, "completed_at", None) or getattr(s_task, "created_at", time.time()),
            completed_at=getattr(s_task, "completed_at", None),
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

    plans = store.list_task_plans(task_id) if hasattr(store, "list_task_plans") else []
    sanitized_plans = [
        {
            "plan_id": p.get("plan_id"),
            "version": p.get("version"),
            "status": p.get("status"),
            "is_active": bool(p.get("is_active")),
            "superseded_by_plan_id": p.get("superseded_by_plan_id"),
            "created_at": p.get("created_at"),
            "fenced_at": p.get("fenced_at"),
            "activated_at": p.get("activated_at"),
        }
        for p in plans
    ]
    mods = store.list_modification_requests(task_id) if hasattr(store, "list_modification_requests") else []
    sanitized_mods = [
        {
            "modification_request_id": m.get("modification_request_id"),
            "status": m.get("status"),
            "expected_plan_version": m.get("expected_plan_version"),
            "created_at": m.get("created_at"),
            "settled_at": m.get("settled_at"),
        }
        for m in mods
    ]

    from events.projections.tasks import sanitize_browser_progress
    tv = t.variables if isinstance(t.variables, dict) else {}
    bt_id = tv.get("browser_task_id") or (t.task_id if str(t.task_id).startswith("btask_") else None)
    b_ctx = None
    if bt_id and hasattr(store, "load_browser_task_context"):
        try:
            b_ctx = store.load_browser_task_context(str(bt_id))
        except Exception:
            b_ctx = None
    b_prog = sanitize_browser_progress(
        b_ctx
        or tv.get("browser_progress")
        or (t.recovery_state.get("browser_progress") if isinstance(t.recovery_state, dict) else None)
    )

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
        active_plan_id=getattr(t, "active_plan_id", None),
        active_plan_version=getattr(t, "active_plan_version", None),
        modification_pending=bool(getattr(t, "modification_pending", False)),
        pending_modification_id=getattr(t, "pending_modification_id", None),
        plan_history=sanitized_plans,
        modifications=sanitized_mods,
        browser_progress=b_prog,
    )


@router.get("/api/tasks/{task_id}/events", response_model=TaskEventsResponse, dependencies=[Depends(verify_token)])
def get_task_events(
    task_id: str,
    limit: int = Query(100, ge=1, le=500, description="Max events to return"),
) -> TaskEventsResponse:
    """
    Returns persisted timeline events for a task.
    """
    from persistence.task_state_store import get_task_state_store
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
    Authoritatively cancels a task through the canonical Orchestrator.
    """
    from orchestration.orchestrator import get_orchestrator

    reason = req.reason if req and req.reason else "Cancelled by user via desktop UI"
    session_id = getattr(req, "session_id", None) if req else None
    result = get_orchestrator().cancel_task_detailed(
        task_id,
        reason=reason,
        session_id=session_id,
    )

    return TaskCancelResponse(
        task_id=task_id,
        success=bool(result.get("success", False)),
        message=result.get("message", "Cancellation processed."),
        status=result.get("status", "UNKNOWN"),
    )


@router.post("/api/tasks/{task_id}/modify", response_model=TaskModifyResponse, dependencies=[Depends(verify_token)])
def modify_task_endpoint(
    task_id: str,
    req: ModifyTaskRequest,
) -> TaskModifyResponse:
    """
    Safely modifies a live or waiting task through the canonical Orchestrator
    using durable plan versioning, fencing, settlement, and validation.
    """
    from contracts.agents.orchestration import TaskModificationRequest
    from orchestration.orchestrator import get_orchestrator

    try:
        mod_req = TaskModificationRequest(
            parent_task_id=task_id,
            session_id=req.session_id or "",
            trusted_source="REST",
            updated_goal=req.updated_goal,
            updated_parameters=dict(req.updated_parameters or {}),
            updated_constraints=list(req.updated_constraints or []),
            reason=req.reason or "User task modification via UI/REST",
        )
    except ValueError as sec_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(sec_err))

    res = get_orchestrator().modify_task_detailed(mod_req)
    return TaskModifyResponse(
        task_id=task_id,
        modification_request_id=res.modification_request_id,
        accepted=bool(res.accepted),
        status=res.status.value,
        active_plan_id=res.active_plan_id,
        active_plan_version=res.active_plan_version,
        waiting_for_settlement=bool(res.waiting_for_settlement),
        clarification_question=res.clarification_question,
        blocked_by_uncertainty=bool(res.blocked_by_uncertainty),
        preserved_step_ids=list(res.preserved_step_ids),
        superseded_step_ids=list(res.superseded_step_ids),
        invalidated_approval_ids=list(res.invalidated_approval_ids),
        message=res.message,
    )


@router.get("/api/agents", dependencies=[Depends(verify_token)])
def get_agents_telemetry() -> Dict[str, Any]:
    """
    Live operational telemetry for Coordinator, Planner, Executor, Verifier and worker pool.
    Authoritatively backed by orchestration.orchestrator.get_agents_panel_state().
    """
    from orchestration.orchestrator import get_orchestrator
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
        from persistence.task_state_store import get_task_state_store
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
        raw_st = air.get_status() if hasattr(air, "get_status") else None
        st = raw_st if isinstance(raw_st, dict) else {}
        listening_flag = bool(st["listening"]) if isinstance(st.get("listening"), bool) else bool(air.is_listening)
        streaming_flag = bool(st["streaming"]) if isinstance(st.get("streaming"), bool) else bool(air.is_running)
        raw_status = st.get("status")
        status_str = raw_status if isinstance(raw_status, str) else ("ON" if listening_flag else ("MUTED" if streaming_flag else "OFF"))
        raw_dev = st.get("device_name")
        dev_name = raw_dev if isinstance(raw_dev, str) else (str(getattr(air, "_device_name", "")) if isinstance(getattr(air, "_device_name", ""), str) else "")
        raw_mode = st.get("mode")
        mode_str = raw_mode if isinstance(raw_mode, str) else (getattr(air, "mode", "CLIENT_INGRESS") if isinstance(getattr(air, "mode", ""), str) else "CLIENT_INGRESS")
        raw_err = st.get("error")
        err_str = raw_err if isinstance(raw_err, str) else None
        track_meta = dict(st["track_meta"]) if isinstance(st.get("track_meta"), dict) else {}
        signal = dict(st["signal"]) if isinstance(st.get("signal"), dict) else {}
        return MicrophoneStatusResponse(
            status=status_str,
            listening=listening_flag,
            streaming=streaming_flag,
            device_name=dev_name,
            mode=mode_str,
            error=err_str,
            track_meta=track_meta,
            signal=signal,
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
            ws_manager.schedule_broadcast({
                "type": "MIC_STATUS_CHANGED",
                "status": status_str,
                "listening": air.is_listening,
                "streaming": air.is_running,
                "device_name": getattr(air, "_device_name", ""),
                "timestamp": time.time(),
            })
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


class BrowserInteractionResolveRequest(BaseModel):
    interaction_id: str = Field(default="")
    task_id: str = Field(default="")
    profile_id: Optional[str] = Field(default=None)
    remember_preference: bool = Field(default=False)
    user_response: str = Field(default="Done")


@router.get("/api/browser/interactions/pending", dependencies=[Depends(verify_token)])
def get_pending_browser_interactions(
    session_id: Optional[str] = Query(None, description="Optional session filter"),
) -> Dict[str, Any]:
    """Lists unresolved browser PendingInteractions and configured SAM browser profiles."""
    from capabilities.browser.drivers.browser_lifecycle import list_pending_browser_interactions_and_profiles

    return list_pending_browser_interactions_and_profiles(session_id=session_id)


class BrowserPreferencesRequest(BaseModel):
    preferred_profile_id: Optional[str] = Field(default=None)
    browser_visibility: Optional[str] = Field(default=None)
    create_profile_id: Optional[str] = Field(default=None)
    create_display_name: Optional[str] = Field(default=None)
    execution_visualization: Optional[Dict[str, Any]] = Field(default=None)


class BrowserFocusRequest(BaseModel):
    instance_id: Optional[str] = Field(default=None)
    title_hint: Optional[str] = Field(default=None)


@router.get("/api/browser/preferences", dependencies=[Depends(verify_token)])
def get_browser_preferences() -> Dict[str, Any]:
    """Returns persisted SAM browser profile registry and execution visibility preference."""
    from capabilities.browser.drivers.browser_lifecycle import SAMBrowserProfileStore

    store = SAMBrowserProfileStore()
    return {
        "profiles": [p.to_dict() for p in store.list_profiles(ensure_default=True)],
        "preferred_profile_id": store.get_preferred_profile_id(),
        "browser_visibility": store.get_visibility_preference(),
        "execution_visualization": store.get_visualization_preferences(),
    }


@router.post("/api/browser/preferences", dependencies=[Depends(verify_token)])
def update_browser_preferences(req: BrowserPreferencesRequest) -> Dict[str, Any]:
    """Updates preferred automation profile or browser visibility ('visible' vs 'background')."""
    from capabilities.browser.drivers.browser_lifecycle import SAMBrowserProfileStore

    store = SAMBrowserProfileStore()
    if req.create_profile_id:
        store.ensure_profile(
            profile_id=req.create_profile_id,
            display_name=req.create_display_name,
            set_as_preferred=bool(req.preferred_profile_id == req.create_profile_id),
        )
    if req.preferred_profile_id is not None:
        if req.preferred_profile_id == "":
            store.set_preferred_profile(None)
        elif not store.set_preferred_profile(req.preferred_profile_id):
            raise HTTPException(status_code=404, detail=f"Browser profile '{req.preferred_profile_id}' not found.")
    if req.browser_visibility is not None:
        store.set_visibility_preference(req.browser_visibility)
    if req.execution_visualization is not None:
        store.set_visualization_preferences(req.execution_visualization)
    return {
        "success": True,
        "profiles": [p.to_dict() for p in store.list_profiles(ensure_default=True)],
        "preferred_profile_id": store.get_preferred_profile_id(),
        "browser_visibility": store.get_visibility_preference(),
        "execution_visualization": store.get_visualization_preferences(),
    }


@router.post("/api/browser/focus", dependencies=[Depends(verify_token)])
def focus_active_browser_window(req: Optional[BrowserFocusRequest] = None) -> Dict[str, Any]:
    """Explicitly activates the SAM-owned Chrome tab/window and reports verified foreground status."""
    from capabilities.browser.drivers.browser_lifecycle import focus_managed_browser_window
    from capabilities.browser.drivers.controller import BrowserController

    ctrl = BrowserController.get()
    page = None
    try:
        if getattr(ctrl, "_started", False) and ctrl.is_connected():
            page = ctrl.run_on_thread(ctrl._get_active_page)
    except Exception:
        page = None
    return focus_managed_browser_window(
        instance_id=req.instance_id if req else None,
        title_hint=req.title_hint if req else None,
        page=page,
        controller=ctrl,
    )


@router.post("/api/browser/interactions/resolve", dependencies=[Depends(verify_token)])
def resolve_browser_interaction(req: BrowserInteractionResolveRequest) -> Dict[str, Any]:
    """Resolves a pending browser profile-selection or manual user pause and updates remembered profile."""
    from capabilities.browser.drivers.browser_lifecycle import resolve_pending_browser_interaction
    from orchestration.orchestrator import get_orchestrator

    sched = None
    try:
        orch = get_orchestrator()
        sched = orch.get_scheduler() if orch is not None and hasattr(orch, "get_scheduler") else None
    except Exception:
        sched = None

    payload = resolve_pending_browser_interaction(
        interaction_id=req.interaction_id,
        task_id=req.task_id,
        session_id=getattr(req, "session_id", None),
        profile_id=req.profile_id,
        remember_preference=req.remember_preference,
        user_response=req.user_response,
        scheduler=sched,
        caller_trusted=True,
    )
    try:
        from server.ws import ws_manager
        ws_manager.schedule_broadcast({
            "type": "BROWSER_INTERACTION_RESOLVED",
            "interaction_id": payload["interaction_id"],
            "task_id": payload["task_id"],
            "profile_id": req.profile_id,
            "user_response": req.user_response,
            "timestamp": time.time(),
        })
    except Exception:
        pass
    return payload


def _resolve_perception_service(request: Request):
    """Resolve runtime-owned PerceptionService without crossing isolated runtimes."""
    from perception.service import get_perception_service  # noqa: PLC0415

    rt = getattr(request.app.state, "runtime", None)
    if rt is not None and getattr(rt, "perception_service", None) is not None:
        return rt.perception_service
    return get_perception_service()


@router.get("/api/perception/status", response_model=PerceptionStatusResponse, dependencies=[Depends(verify_token)])
def get_perception_status(request: Request) -> PerceptionStatusResponse:
    """Trusted diagnostic status & metrics endpoint (sanitized metadata only, never raw images)."""
    svc = _resolve_perception_service(request)
    return PerceptionStatusResponse(
        status=svc.get_status(),
        metrics=svc.get_metrics(),
    )


@router.post("/api/perception/start", response_model=PerceptionActionResponse, dependencies=[Depends(verify_token)])
def start_perception_diagnostic(request: Request, req: PerceptionStartRequest) -> PerceptionActionResponse:
    """Trusted diagnostic endpoint granting explicit, bounded local perception consent."""
    import uuid as _uuid  # noqa: PLC0415
    from contracts.perception import (  # noqa: PLC0415
        CaptureScope,
        CaptureScopeKind,
        ObservationConsent,
    )

    svc = _resolve_perception_service(request)
    raw_kind = (req.scope_kind or "window").strip().lower()
    if raw_kind == "monitor":
        kind = CaptureScopeKind.MONITOR
    elif raw_kind == "window":
        kind = CaptureScopeKind.WINDOW
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported scope_kind '{req.scope_kind}'. Allowed: 'window', 'monitor'.",
        )

    scope = CaptureScope(
        kind=kind,
        target_hwnd=int(req.target_hwnd or 0),
        target_pid=int(req.target_pid or 0),
        target_app_name=str(req.target_app_name or ""),
        monitor_index=req.monitor_index,
        allow_monitor_fallback=False,
    )
    now = time.monotonic()
    ttl = float(req.ttl_seconds) if req.ttl_seconds is not None else None
    cur_gen = int(svc.get_status().get("consent_generation", 0) or 0) + 1
    consent = ObservationConsent(
        consent_id=f"diag_{_uuid.uuid4().hex[:10]}",
        consent_generation=cur_gen,
        granted_by=str(req.granted_by or "diagnostic_user")[:64],
        allowed_scope=scope,
        granted_monotonic=now,
        expires_monotonic=(now + max(1.0, ttl)) if ttl is not None else None,
        cloud_vision_allowed=False,
    )
    ok, reason, detail = svc.start_observation(consent, active_mode=bool(req.active_mode))
    st = svc.get_status()
    return PerceptionActionResponse(
        success=ok,
        state=str(st.get("state") or "unknown"),
        failure_reason=reason.value,
        detail=detail,
        capture_session_id=st.get("capture_session_id"),
    )


@router.post("/api/perception/pause", response_model=PerceptionActionResponse, dependencies=[Depends(verify_token)])
def pause_perception_diagnostic(request: Request) -> PerceptionActionResponse:
    """Trusted diagnostic control to pause local perception capture."""
    svc = _resolve_perception_service(request)
    ok = svc.pause(reason="diagnostic_api_pause")
    st = svc.get_status()
    return PerceptionActionResponse(
        success=ok,
        state=str(st.get("state") or "unknown"),
        failure_reason=str(st.get("last_failure_reason") or "none"),
        detail="paused" if ok else "not_paused",
        capture_session_id=st.get("capture_session_id"),
    )


@router.post("/api/perception/revoke", response_model=PerceptionActionResponse, dependencies=[Depends(verify_token)])
def revoke_perception_diagnostic(request: Request) -> PerceptionActionResponse:
    """Trusted diagnostic control to revoke observation consent and purge volatile ring buffer."""
    svc = _resolve_perception_service(request)
    purged = svc.revoke_consent(reason="diagnostic_api_revoke")
    st = svc.get_status()
    return PerceptionActionResponse(
        success=True,
        state=str(st.get("state") or "unknown"),
        failure_reason=str(st.get("last_failure_reason") or "none"),
        detail="consent_revoked",
        purged_frames=purged,
        capture_session_id=st.get("capture_session_id"),
    )


@router.post("/api/perception/stop", response_model=PerceptionActionResponse, dependencies=[Depends(verify_token)])
def stop_perception_diagnostic(request: Request) -> PerceptionActionResponse:
    """Trusted diagnostic control to stop active local perception observation."""
    svc = _resolve_perception_service(request)
    purged = svc.stop(reason="diagnostic_api_stop")
    st = svc.get_status()
    return PerceptionActionResponse(
        success=True,
        state=str(st.get("state") or "unknown"),
        failure_reason=str(st.get("last_failure_reason") or "none"),
        detail="stopped",
        purged_frames=purged,
        capture_session_id=st.get("capture_session_id"),
    )


def _resolve_safety_authorities(request: Request):
    rt = getattr(request.app.state, "runtime", None)
    sc = getattr(rt, "safety_controller", None) if rt is not None else None
    arb = getattr(rt, "input_arbiter", None) if rt is not None else None
    if sc is None:
        from security.safety_controller import get_safety_controller  # noqa: PLC0415
        sc = get_safety_controller()
    return sc, arb


_ALLOWED_TRUSTED_UI_ORIGINS = (
    "http://localhost:",
    "http://127.0.0.1:",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
)


def _assert_trusted_safety_origin(
    request: Request,
    req_source: str,
    *,
    require_authenticated_context: bool = False,
) -> Dict[str, str]:
    from server.auth import get_session_token, resolve_server_user_id  # noqa: PLC0415

    client_host = request.client.host if request.client else "unknown"
    if client_host not in ("127.0.0.1", "localhost", "::1", "testclient"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Non-loopback safety control request rejected.",
        )

    origin = str(request.headers.get("origin") or "").strip().lower()
    origin_ok = bool(origin and any(origin.startswith(pfx) for pfx in _ALLOWED_TRUSTED_UI_ORIGINS))
    if origin and not origin_ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-origin safety control request rejected.",
        )

    if require_authenticated_context:
        has_token = bool(get_session_token())
        if not has_token and not origin_ok:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Safety reset requires authenticated session token or trusted local UI origin.",
            )

    src = str(req_source or "").strip().lower()
    if src not in ("trusted_ui", "desktop_ui", "tauri_ui", "trusted_operator", "trusted_cli"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Untrusted safety control source '{req_source}' rejected.",
        )
    return {
        "origin": origin or "authenticated_loopback",
        "client_host": client_host,
        "server_user_id": resolve_server_user_id(),
        "channel": "trusted_server_token" if bool(get_session_token()) else "trusted_local_ui_origin",
    }


@router.get("/api/safety/status", response_model=SafetyStatusResponse, dependencies=[Depends(verify_token)])
def get_safety_status(request: Request) -> SafetyStatusResponse:
    """Trusted diagnostic/UI safety latch, lease quiescence, and Win32 hook health status."""
    sc, arb = _resolve_safety_authorities(request)
    st = sc.get_status()
    return SafetyStatusResponse(
        status=st,
        counters=dict(st.get("counters") or {}),
        recent_latencies=sc.get_latency_records(limit=20),
        arbiter=arb.get_stats() if arb is not None else {"install_os_hooks": False},
    )


@router.post("/api/safety/emergency-stop", response_model=SafetyActionResponse, dependencies=[Depends(verify_token)])
def trigger_safety_emergency_stop(req: SafetyActionRequest, request: Request) -> SafetyActionResponse:
    """Trusted UI/operator emergency-stop trigger."""
    _assert_trusted_safety_origin(request, req.source, require_authenticated_context=False)
    sc, _ = _resolve_safety_authorities(request)
    evt = sc.trigger_emergency_stop(
        source=req.source,
        reason=req.reason or "Emergency stop activated from trusted UI",
    )
    st = sc.get_status()
    return SafetyActionResponse(
        success=True,
        state=str(st.get("state") or "emergency_stop_latched"),
        safety_generation=int(st.get("safety_generation") or 1),
        reason=evt.reason,
        detail=evt.event_id,
    )


@router.post("/api/safety/reset", response_model=SafetyActionResponse, dependencies=[Depends(verify_token)])
def reset_safety_latch(req: SafetyActionRequest, request: Request) -> SafetyActionResponse:
    """Trusted human/UI explicit safety latch reset. Never resurrects cancelled tasks or consent."""
    provenance = _assert_trusted_safety_origin(request, req.source, require_authenticated_context=True)
    sc, _ = _resolve_safety_authorities(request)
    server_uid = provenance["server_user_id"]
    requested_auth = str(req.authorized_by or "").strip()
    if not requested_auth:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Safety reset requires explicit operator identity.",
        )
    trusted_ctx = sc.issue_trusted_reset_context(
        authorized_by=requested_auth,
        channel=provenance["channel"],
        origin=provenance["origin"],
        server_user_id=server_uid,
    )
    ok, msg = sc.reset(
        authorized_by=requested_auth,
        source=req.source,
        reason=req.reason or "Trusted UI operator reset",
        trusted_context=trusted_ctx,
        require_trusted_context=True,
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=msg,
        )
    st = sc.get_status()
    return SafetyActionResponse(
        success=True,
        state=str(st.get("state") or "normal"),
        safety_generation=int(st.get("safety_generation") or 1),
        reason=msg,
        detail="safety_latch_reset",
    )


class DockPreferencesRequest(BaseModel):
    x: Optional[int] = Field(default=None)
    y: Optional[int] = Field(default=None)
    monitor_name: Optional[str] = Field(default=None)
    show_status_card: Optional[bool] = Field(default=None)
    show_virtual_cursor: Optional[bool] = Field(default=None)
    show_target_highlights: Optional[bool] = Field(default=None)
    show_contextual_feedback: Optional[bool] = Field(default=None)
    dashboard_url: Optional[str] = Field(default=None)
    launch_at_login: Optional[bool] = Field(default=None)
    show_dock_on_startup: Optional[bool] = Field(default=None)
    restore_dock_position: Optional[bool] = Field(default=None)
    open_dashboard_on_demand: Optional[bool] = Field(default=None)
    auto_start_mic: Optional[bool] = Field(default=None)
    auto_start_observation: Optional[bool] = Field(default=None)


@router.get("/api/dock/preferences", dependencies=[Depends(verify_token)])
def get_dock_preferences() -> Dict[str, Any]:
    """Return persisted floating-dock UI preferences ONLY (never task state)."""
    from contracts.dock import DockPreferences
    from services.config_manager import get_config_manager

    cm = get_config_manager()
    raw = (cm.settings or {}).get("floating_dock") if cm is not None else {}
    return DockPreferences.from_dict(raw if isinstance(raw, dict) else {}).to_dict()


@router.post("/api/dock/preferences", dependencies=[Depends(verify_token)])
def update_dock_preferences(req: DockPreferencesRequest) -> Dict[str, Any]:
    """Persist floating-dock position/display preferences via existing ConfigManager."""
    from contracts.dock import DockPreferences
    from services.config_manager import get_config_manager

    cm = get_config_manager()
    cur = DockPreferences.from_dict((cm.settings or {}).get("floating_dock") if cm is not None else {})
    merged = {
        "x": req.x if req.x is not None else cur.x,
        "y": req.y if req.y is not None else cur.y,
        "monitor_name": req.monitor_name if req.monitor_name is not None else cur.monitor_name,
        "show_status_card": req.show_status_card if req.show_status_card is not None else cur.show_status_card,
        "show_virtual_cursor": req.show_virtual_cursor if req.show_virtual_cursor is not None else cur.show_virtual_cursor,
        "show_target_highlights": req.show_target_highlights if req.show_target_highlights is not None else cur.show_target_highlights,
        "show_contextual_feedback": req.show_contextual_feedback if req.show_contextual_feedback is not None else cur.show_contextual_feedback,
        "dashboard_url": req.dashboard_url if req.dashboard_url is not None else cur.dashboard_url,
        "launch_at_login": req.launch_at_login if req.launch_at_login is not None else cur.launch_at_login,
        "show_dock_on_startup": req.show_dock_on_startup if req.show_dock_on_startup is not None else cur.show_dock_on_startup,
        "restore_dock_position": req.restore_dock_position if req.restore_dock_position is not None else cur.restore_dock_position,
        "open_dashboard_on_demand": req.open_dashboard_on_demand if req.open_dashboard_on_demand is not None else cur.open_dashboard_on_demand,
        "auto_start_mic": req.auto_start_mic if req.auto_start_mic is not None else cur.auto_start_mic,
        "auto_start_observation": req.auto_start_observation if req.auto_start_observation is not None else cur.auto_start_observation,
    }
    clean = DockPreferences.from_dict(merged).to_dict()
    if cm is not None:
        with cm._lock:  # noqa: SLF001
            cm.settings["floating_dock"] = clean
            cm._save(cm.settings_path, cm.settings)  # noqa: SLF001
    return {"success": True, **clean}


def _collect_unified_pending_requests(
    request: Request,
    *,
    session_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Read-only aggregation of ALL unresolved requests across authoritative stores (Phase V3-A.1).

    ZERO new approval database. Never acts as an authorization authority.
    """
    from contracts.dock import PendingRequestCategory, build_safe_pending_request_item
    from interaction.pending.pending_interaction import get_pending_interaction_manager
    from security.approval_manager import get_approval_manager

    sc, _ = _resolve_safety_authorities(request)
    safety_st = sc.get_status() if sc is not None else {}
    e_stop = bool(safety_st.get("emergency_stop_latched", False))
    safety_gen = int(safety_st.get("safety_generation") or 0)
    unavail = "EMERGENCY_STOP_LATCHED" if e_stop else ""

    items: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    # 1. Authoritative consequential action approvals (ApprovalManager SQLite)
    try:
        am = get_approval_manager()
        try:
            am.expire_overdue_approvals()
        except Exception:
            pass
        for app in (am.list_pending_approvals(session_id=session_id) or []):
            aid = str(app.get("approval_id") or "").strip()
            if not aid or aid in seen_ids:
                continue
            seen_ids.add(aid)
            tool_nm = str(app.get("tool_name") or "action")
            op_nm = str(app.get("operation") or tool_nm)
            desc = str(app.get("human_preview_text") or f"Authorize {tool_nm}")
            scope = str(app.get("canonical_resource_id") or "Specified action only")
            it = build_safe_pending_request_item(
                request_id=aid,
                request_type=PendingRequestCategory.ACTION_APPROVAL,
                source_store="approval_manager",
                task_id=str(app.get("task_id") or ""),
                session_id=str(app.get("session_id") or ""),
                task_label=tool_nm,
                description=desc,
                capability_or_action=op_nm,
                target_resource=str(app.get("resource_type") or ""),
                permission_scope=scope,
                risk_level=str(app.get("risk_level") or "CONFIRMATION_REQUIRED"),
                resolution_options=("Deny", "Approve once"),
                created_at=float(app.get("created_at_utc") or 0.0) if isinstance(app.get("created_at_utc"), (int, float)) else 0.0,
                expires_at=float(app.get("expires_at_utc")) if isinstance(app.get("expires_at_utc"), (int, float)) else None,
                status=str(app.get("status") or "PENDING"),
                state_revision=int(app.get("version") or 1),
                safety_generation=safety_gen,
                unavailable_reason=unavail,
            )
            items.append(it.to_dict())
    except Exception:
        pass

    # 2. Active ConfirmationManager item (deduplicated against ApprovalManager)
    try:
        cm = get_confirmation_manager()
        pending_cm = cm.get_pending()
        if pending_cm is not None and not getattr(pending_cm, "resolved", False) and not getattr(pending_cm, "is_expired", False):
            cid = str(getattr(pending_cm, "approval_id", "") or getattr(pending_cm, "confirmation_id", "") or "")
            cm_sess = str(getattr(pending_cm, "session_id", "") or "")
            if cid and cid not in seen_ids and (not session_id or not cm_sess or cm_sess == session_id):
                seen_ids.add(cid)
                act_nm = str(getattr(pending_cm, "action_name", "") or "action")
                it = build_safe_pending_request_item(
                    request_id=cid,
                    request_type=PendingRequestCategory.ACTION_APPROVAL,
                    source_store="confirmation_manager",
                    task_id=str(getattr(pending_cm, "goal_id", "") or ""),
                    session_id=cm_sess,
                    task_label=act_nm,
                    description=str(getattr(pending_cm, "prompt_text", "") or f"Authorize {act_nm}"),
                    capability_or_action=act_nm,
                    permission_scope="This action only",
                    risk_level=str(getattr(pending_cm, "risk_level", "CONFIRMATION_REQUIRED") or "CONFIRMATION_REQUIRED"),
                    resolution_options=("Deny", "Approve once"),
                    created_at=float(getattr(pending_cm, "created_at", 0.0) or 0.0),
                    status="PENDING",
                    state_revision=1,
                    safety_generation=safety_gen,
                    unavailable_reason=unavail,
                )
                items.append(it.to_dict())
    except Exception:
        pass

    # 3. PendingInteractionManager (human intervention, permission requests & clarifications)
    try:
        pim = get_pending_interaction_manager()
        for pi in (pim.get_all_active(session_id=session_id) or []):
            if getattr(pi, "resolved", False):
                continue
            pid = str(getattr(pi, "interaction_id", "") or getattr(pi, "task_id", "") or getattr(pi, "goal_id", "") or "")
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            q_type = str(getattr(pi, "question_type", "") or "").upper()
            w_for = str(getattr(pi, "waiting_for", "") or "").lower()
            is_human_int = q_type in ("AUTH_REQUIRED", "HUMAN_VERIFICATION", "SECURITY_WARNING", "SUSPECTED_CHALLENGE") or w_for in ("human_verification", "user_action")
            is_perm = q_type in ("PERMISSION_REQUEST", "OBSERVATION_CONSENT", "CAPABILITY_PERMISSION") or w_for == "permission"
            if is_perm:
                cat = PendingRequestCategory.PERMISSION_REQUEST
                opts: Tuple[str, ...] = ("Deny", "Allow once")
                scope_txt = "Current window · Current task" if "window" in str(getattr(pi, "question", "") or "").lower() else "Current task only"
            elif is_human_int:
                cat = PendingRequestCategory.HUMAN_INTERVENTION
                opts = ("Cancel task", "Completed & Resume")
                scope_txt = "Observation suspended"
            else:
                cat = PendingRequestCategory.CLARIFICATION
                opts = ("Cancel task",)
                scope_txt = "Clarification required"
            cands_raw = list(getattr(pi, "candidates", None) or [])
            cands = [
                str(c.get("label") or c.get("title") or c) if isinstance(c, dict) else str(c)
                for c in cands_raw
            ]
            it = build_safe_pending_request_item(
                request_id=pid,
                request_type=cat,
                source_store="pending_interaction_manager",
                task_id=str(getattr(pi, "task_id", "") or getattr(pi, "goal_id", "") or ""),
                session_id=str(getattr(pi, "session_id", "") or ""),
                task_label=str(getattr(pi, "objective", "") or getattr(pi, "workflow_type", "") or q_type or "Task"),
                description=str(getattr(pi, "question", "") or ""),
                capability_or_action=str(getattr(pi, "action", "") or q_type),
                permission_scope=scope_txt,
                risk_level="HIGH" if is_human_int else "CONFIRMATION_REQUIRED",
                resolution_options=opts,
                created_at=float(getattr(pi, "created_at", 0.0) or 0.0),
                expires_at=float(getattr(pi, "expires_at")) if getattr(pi, "expires_at", None) is not None else None,
                status=str(getattr(pi, "status", "WAITING_FOR_USER") or "WAITING_FOR_USER"),
                state_revision=int(getattr(pi, "task_version", 1) or 1),
                safety_generation=safety_gen,
                observation_suspended=is_human_int,
                unavailable_reason=unavail,
                candidates=cands,
            )
            items.append(it.to_dict())
    except Exception:
        pass

    return items


class DockResolveRequest(BaseModel):
    request_id: str = Field(..., min_length=1)
    source_store: str = Field(..., min_length=1)
    decision: str = Field(..., min_length=1)
    task_id: Optional[str] = Field(default=None)
    session_id: Optional[str] = Field(default=None)
    state_revision: Optional[int] = Field(default=None)


@router.get("/api/dock/pending-requests", dependencies=[Depends(verify_token)])
def get_dock_pending_requests(
    request: Request,
    session_id: Optional[str] = Query(None, description="Optional session filter"),
) -> Dict[str, Any]:
    """Authenticated read-only unified pending-request projection for the floating dock."""
    items = _collect_unified_pending_requests(request, session_id=session_id)
    sc, _ = _resolve_safety_authorities(request)
    safety_st = sc.get_status() if sc is not None else {}
    return {
        "count": len(items),
        "emergency_stopped": bool(safety_st.get("emergency_stop_latched", False)),
        "safety_generation": int(safety_st.get("safety_generation") or 0),
        "items": items,
        "timestamp": time.time(),
    }


@router.post("/api/dock/pending-requests/resolve", dependencies=[Depends(verify_token)])
def resolve_dock_pending_request(req: DockResolveRequest, request: Request) -> Dict[str, Any]:
    """Route a floating-dock resolution atomically to the exact authoritative backend store."""
    dec_raw = str(req.decision or "").strip()
    dec_low = dec_raw.lower()
    src = str(req.source_store or "").strip().lower()
    if "approve all" in dec_low:
        raise HTTPException(status_code=400, detail="Approve All is prohibited; resolve each request individually.")

    sc, _ = _resolve_safety_authorities(request)
    e_stop = bool((sc.get_status() if sc is not None else {}).get("emergency_stop_latched", False))
    is_cancel = dec_low in ("cancel", "cancel task", "deny", "rejected", "reject")
    if e_stop and not is_cancel:
        return {
            "success": False,
            "request_id": req.request_id,
            "error_code": "EMERGENCY_STOP_LATCHED",
            "message": "Emergency stop is active; approvals and resumes are blocked until trusted reset.",
        }

    if src in ("approval_manager", "confirmation_manager"):
        if dec_low not in ("approve once", "approved", "allow once", "deny", "rejected", "reject"):
            raise HTTPException(status_code=400, detail=f"Unsupported approval decision: {dec_raw!r}")
        mapped = "APPROVED" if dec_low in ("approve once", "approved", "allow once") else "REJECTED"
        from orchestration.orchestrator import get_orchestrator
        res = get_orchestrator().resolve_approval(
            decision=mapped,
            approval_id=req.request_id,
            confirmation_id=req.request_id if src == "confirmation_manager" else None,
            session_id=req.session_id,
            approval_method="UI_BUTTON",
            reason="Resolved via floating dock Permission Centre",
        )
        return {
            "success": bool(res.get("success") or res.get("idempotent")),
            "request_id": req.request_id,
            "decision": mapped,
            "status": str(res.get("status") or ""),
            "error_code": res.get("error_code"),
            "message": str(res.get("message") or ""),
            "idempotent": bool(res.get("idempotent", False)),
        }

    if src == "pending_interaction_manager":
        from capabilities.browser.drivers.browser_lifecycle import resolve_pending_browser_interaction
        from interaction.pending.pending_interaction import get_pending_interaction_manager
        pim = get_pending_interaction_manager()
        matched = None
        for pi in (pim.get_all_active() or []):
            if str(getattr(pi, "interaction_id", "") or "") == req.request_id:
                matched = pi
                break
        if matched is None:
            return {
                "success": False,
                "request_id": req.request_id,
                "error_code": "STALE_OR_UNKNOWN_INTERACTION_ID",
                "message": "Pending request no longer exists or was already resolved.",
            }
        pi_sess = str(getattr(matched, "session_id", "") or "")
        if req.session_id and pi_sess and pi_sess != req.session_id:
            return {
                "success": False,
                "request_id": req.request_id,
                "error_code": "SESSION_ID_MISMATCH",
                "message": "Request belongs to a different session.",
            }
        if getattr(matched, "workflow_type", "") == "browser" or str(getattr(matched, "question_type", "")).upper() in (
            "AUTH_REQUIRED", "HUMAN_VERIFICATION", "SECURITY_WARNING", "SUSPECTED_CHALLENGE",
        ):
            user_resp = "Done" if "resume" in dec_low or dec_low in ("allow once", "approve once") else (
                "Cancel" if is_cancel else dec_raw
            )
            br = resolve_pending_browser_interaction(
                interaction_id=req.request_id,
                task_id=req.task_id or str(getattr(matched, "task_id", "") or ""),
                session_id=req.session_id or pi_sess,
                user_response=user_resp,
                caller_trusted=True,
            )
            return {
                "success": bool(br.get("success", False)),
                "request_id": req.request_id,
                "decision": user_resp,
                "error_code": br.get("error"),
                "message": str(br.get("message") or ""),
            }
        # Generic permission / clarification interaction
        resolved = pim.resolve(
            goal_id=str(getattr(matched, "goal_id", "") or ""),
            session_id=pi_sess,
            user_response=dec_raw,
        )
        return {
            "success": bool(resolved),
            "request_id": req.request_id,
            "decision": dec_raw,
            "status": "RESOLVED" if resolved else "NOT_FOUND",
            "message": "Request resolved." if resolved else "Request already resolved or expired.",
        }

    raise HTTPException(status_code=400, detail=f"Unsupported source_store: {src!r}")


@router.get("/api/dock/state", dependencies=[Depends(verify_token)])
def get_dock_state(request: Request) -> Dict[str, Any]:
    """Authoritative sanitized floating-dock snapshot mapped from existing runtime services."""
    from contracts.dock import DockStatusSnapshot, map_runtime_events_to_dock_state, sanitize_dock_status_text
    from events.state import get_system_state

    sc, _ = _resolve_safety_authorities(request)
    safety_st = sc.get_status() if sc is not None else {}
    e_stop = bool(safety_st.get("emergency_stop_latched", False))

    # Perception paused check
    obs_paused = False
    try:
        psvc = _resolve_perception_service(request)
        pst = psvc.get_status() if psvc is not None else {}
        obs_paused = str(pst.get("state") or "").upper() in ("PAUSED", "PRIVACY_BLOCKED")
    except Exception:
        pass

    # Voice & mic status
    mic_status = "OFF"
    mic_capturing = False
    mic_rms = 0.0
    voice_state = "IDLE"
    try:
        from services.audio.audio_input_runtime import get_audio_input_runtime
        air = get_audio_input_runtime()
        raw_st = air.get_status() if hasattr(air, "get_status") else {}
        if isinstance(raw_st, dict):
            mic_status = str(raw_st.get("status") or ("ON" if air.is_listening else "OFF"))
            mic_capturing = bool(raw_st.get("listening", False))
            sig = raw_st.get("signal") if isinstance(raw_st.get("signal"), dict) else {}
            mic_rms = float(sig.get("rms", 0.0) or 0.0)
        import interaction.voice.session as vs_mod
        cs = getattr(vs_mod, "_global_conversation_session", None)
        if cs is not None and getattr(cs, "state", None) is not None:
            voice_state = str(getattr(cs.state, "value", cs.state))
    except Exception:
        pass

    # Unified pending requests (authoritative read-only projection!)
    pending_items = _collect_unified_pending_requests(request)
    pi_id = ""
    pi_type = ""
    pi_question = ""
    waiting_user = False
    for pit in pending_items:
        if pit.get("request_type") == "human_intervention":
            waiting_user = True
            pi_id = str(pit.get("request_id") or "")
            pi_type = str(pit.get("capability_or_action") or "")
            pi_question = str(pit.get("description") or "")
            break
    if not waiting_user and pending_items:
        pi_id = str(pending_items[0].get("request_id") or "")
        pi_type = str(pending_items[0].get("request_type") or "")
        pi_question = str(pending_items[0].get("description") or "")

    # Staged startup readiness (task services vs voice/STT initializing vs fully ready)
    readiness: Dict[str, Any] = {
        "backend_alive": True,
        "http_reachable": True,
        "dock_connected": True,
        "task_services_ready": True,
        "tts_ready": True,
        "stt_ready": True,
        "voice_initializing": False,
        "voice_ready": True,
        "fully_ready": True,
        "voice_state_label": "VOICE_READY",
    }
    try:
        import services.assistant_manager as am_mod  # noqa: PLC0415
        mgr = getattr(am_mod, "_assistant_instance", None) or getattr(request.app.state, "assistant_manager", None)
        if mgr is not None and hasattr(mgr, "get_startup_readiness"):
            r_info = mgr.get_startup_readiness()
            if isinstance(r_info, dict):
                readiness.update(r_info)
                readiness["dock_connected"] = True
    except Exception:
        pass

    # Active or latest task summary from TaskStateStore
    active_tid = ""
    active_goal = ""
    active_status = ""
    last_terminal = ""
    try:
        from persistence.task_state_store import get_task_state_store
        store = get_task_state_store()
        all_tasks = store.list_tasks() if hasattr(store, "list_tasks") else []
        for t in reversed(list(all_tasks or [])[-20:]):
            tst = str(getattr(t, "status", "") or (t.get("status") if isinstance(t, dict) else "")).upper()
            tid = str(getattr(t, "task_id", "") or (t.get("task_id") if isinstance(t, dict) else ""))
            gl = sanitize_dock_status_text(getattr(t, "goal", "") or (t.get("goal") if isinstance(t, dict) else ""))
            if tst in ("RUNNING", "EXECUTING", "PLANNING", "THINKING", "VERIFYING", "OBSERVING", "PENDING", "WAITING_FOR_USER"):
                active_tid, active_goal, active_status = tid, gl, tst
                break
            if not last_terminal and tst in ("COMPLETED", "FAILED", "CANCELLED"):
                last_terminal = tst
                active_tid, active_goal = tid, gl
    except Exception:
        pass

    d_state, d_label = map_runtime_events_to_dock_state(
        connected=True,
        emergency_stopped=e_stop,
        voice_state=voice_state,
        mic_capturing=mic_capturing,
        observation_paused=obs_paused,
        waiting_for_user=waiting_user,
        active_task_status=active_status,
        system_state=str(get_system_state() or ""),
        last_terminal_status=last_terminal,
    )
    detail = pi_question if waiting_user else active_goal
    snap_dict = DockStatusSnapshot(
        state=d_state,
        label=d_label,
        detail=sanitize_dock_status_text(detail),
        active_task_id=active_tid,
        active_task_goal=active_goal,
        pending_interaction_id=pi_id,
        pending_interaction_type=pi_type,
        pending_count=len(pending_items),
        pending_requests=tuple(pending_items),
        mic_status=mic_status,
        mic_capturing=mic_capturing,
        mic_rms=round(max(0.0, min(1.0, mic_rms)), 4),
        voice_state=voice_state,
        observation_paused=obs_paused,
        emergency_stopped=e_stop,
        connected=True,
    ).to_dict()
    snap_dict["readiness"] = readiness
    return snap_dict


class AudioSpeakerTestRequest(BaseModel):
    mode: str = Field(default="tone")  # "tone" | "voice"


@router.get("/api/audio/diagnostics", dependencies=[Depends(verify_token)])
def get_audio_diagnostics() -> Dict[str, Any]:
    """Read-only native audio mode, stream status, signal telemetry, and last playback outcome."""
    from services.audio.audio_input_runtime import get_audio_input_runtime, resolve_effective_audio_mode
    from services.audio.audio_output import AudioOutput
    from services.audio.audio_utils import AudioDeviceManager

    eff_mode = resolve_effective_audio_mode()
    air = get_audio_input_runtime()
    mic_st = air.get_status()
    out_dev = None
    last_pb: Dict[str, Any] = {}
    try:
        d = AudioDeviceManager.get_output_device(caller="diagnostics", purpose="audio_panel")
        out_dev = {"name": d.name, "hostapi": d.hostapi, "index": d.device_index, "samplerate": d.samplerate, "channels": d.channels}
    except Exception:
        pass
    try:
        from services.audio.audio_runtime import get_audio_runtime
        ao = getattr(get_audio_runtime(), "_output", None)
        if isinstance(ao, AudioOutput):
            last_pb = dict(getattr(ao, "_last_playback_result", {}) or {})
    except Exception:
        pass
    return {
        "effective_audio_mode": eff_mode,
        "runtime_mode": getattr(air, "mode", eff_mode),
        "mode_consistent": (eff_mode == getattr(air, "mode", eff_mode)),
        "mic": mic_st,
        "output_device": out_dev,
        "last_playback_result": last_pb,
    }


@router.post("/api/audio/test-speaker", dependencies=[Depends(verify_token)])
def run_native_speaker_test(req: AudioSpeakerTestRequest) -> Dict[str, Any]:
    """Play a short moderate-volume 440Hz tone or fixed Kokoro sentence via production AudioOutput (bypasses LLM)."""
    import numpy as np
    from services.audio.audio_output import AudioOutput

    ao = AudioOutput()
    try:
        dev = ao.initialize()
        if str(req.mode).lower() == "voice":
            from interaction.voice.tts import get_tts_runtime
            rt = get_tts_runtime()
            res = rt.synthesize("Sam native audio output test complete.") if hasattr(rt, "synthesize") else None
            if res is not None and isinstance(res, tuple) and len(res) >= 2:
                samples, sr = res[0], int(res[1])
                ok = ao.play(np.asarray(samples, dtype=np.float32), sample_rate=sr, channels=1, request_id="DIAG-VOICE", blocking=True)
                return {"success": bool(ok), "mode": "voice", "device": dev.name, "host_api": dev.host_api, "result": dict(ao._last_playback_result)}
        # Default: short 0.3s 440Hz sine tone at moderate volume
        sr = int(dev.sample_rate or 44100)
        t = np.linspace(0, 0.3, int(sr * 0.3), endpoint=False, dtype=np.float32)
        tone = (0.18 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        ok = ao.play(tone, sample_rate=sr, channels=1, request_id="DIAG-TONE", blocking=True)
        return {"success": bool(ok), "mode": "tone", "device": dev.name, "host_api": dev.host_api, "result": dict(ao._last_playback_result)}
    except Exception as exc:
        return {"success": False, "mode": req.mode, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        ao.shutdown()






