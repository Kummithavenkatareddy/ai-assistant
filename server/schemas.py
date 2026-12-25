"""
Pydantic Schemas for SAM Desktop Migration Server API and WebSocket Contracts.
"""

from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = "ok"
    execution_ready: bool = False
    system_state: str = "IDLE"
    uptime_seconds: float = 0.0
    version: str = "2.0.0"
    vad_active: bool = False
    audio_frames_received: int = 0


class CommandRequest(BaseModel):
    text: str = Field(..., description="User prompt or command text")
    source: str = Field("TEXT_UI", description="Source identifier (e.g. TEXT_UI, VOICE, ATTACHMENT)")
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict, description="Optional metadata dictionary")


class CommandResponse(BaseModel):
    request_id: str
    status: str = "SUBMITTED"
    message: str = "Command ingested into UnifiedInputPipeline"


class ApprovalItem(BaseModel):
    approval_id: str
    confirmation_id: Optional[str] = None
    task_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    step_id: Optional[str] = None
    plan_id: Optional[str] = None
    plan_version: Optional[str] = None
    session_id: Optional[str] = None
    tool_name: str
    operation: str
    arguments: Dict[str, Any]
    canonical_resource_id: Optional[str] = None
    canonical_arg_digest: Optional[str] = None
    human_preview_text: str
    risk_level: str
    status: str
    reason: Optional[str] = None
    created_at_utc: str
    expires_at_utc: Optional[str] = None


class ApprovalResolutionRequest(BaseModel):
    confirmation_id: Optional[str] = None
    approval_id: Optional[str] = None
    decision: str = Field(..., description="'APPROVED' or 'REJECTED'")
    user_id: str = Field("desktop_user", description="Identity of the operator granting authorization")
    session_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    plan_id: Optional[str] = None
    plan_version: Optional[str] = None
    reason: Optional[str] = None
    approved_arguments: Optional[Dict[str, Any]] = None


class ApprovalResolutionResponse(BaseModel):
    success: bool
    message: str
    approval_id: Optional[str] = None
    status: str
    task_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    step_id: Optional[str] = None
    resumed: bool = False
    idempotent: bool = False
    error_code: Optional[str] = None


class CancelTaskRequest(BaseModel):
    task_id: str
    reason: Optional[str] = "User requested cancellation via desktop UI"


class FileDiffRequest(BaseModel):
    file_path: str = Field(..., description="Target file path to compare")
    proposed_content: str = Field(..., description="Proposed file content")


class FileDiffResponse(BaseModel):
    file_path: str
    exists: bool
    diff: str
    original_size_bytes: int
    proposed_size_bytes: int


class FileScopeGrantItem(BaseModel):
    path: str
    scopes: List[str]
    is_directory: bool
    expires_at_utc: Optional[str] = None


class FileScopeRejectedItem(BaseModel):
    path: str
    reason: str


class FileScopeRequest(BaseModel):
    paths: List[str] = Field(..., description="List of file or directory paths to authorize")
    scopes: List[str] = Field(default_factory=lambda: ["READ"], description="Permission scopes to grant (READ, WRITE, DELETE, LIST, TRAVERSE)")
    session_id: str = Field("desktop_session", description="Session identifier for scoping")
    recursive: bool = Field(False, description="Whether directory grants apply recursively")
    ttl_seconds: Optional[float] = Field(3600.0, description="Grant time-to-live in seconds")


class FileScopeResponse(BaseModel):
    success: bool
    granted: List[FileScopeGrantItem] = Field(default_factory=list)
    rejected: List[FileScopeRejectedItem] = Field(default_factory=list)
    message: str


class FileMetadataResponse(BaseModel):
    path: str
    exists: bool
    is_directory: bool
    size_bytes: int
    sha256: Optional[str] = None
    modified_at_utc: Optional[str] = None
    readable: bool
    writable: bool
    mime_type: Optional[str] = None


class FileReadRequest(BaseModel):
    file_path: str = Field(..., description="Path of the file to read")
    max_bytes: Optional[int] = Field(10 * 1024 * 1024, description="Maximum bytes to read (capped at 10MB)")
    session_id: str = Field("desktop_session", description="Session identifier")


class FileReadResponse(BaseModel):
    file_path: str
    content: str
    size_bytes: int
    truncated: bool
    sha256: str
    encoding: str = "utf-8"


class SystemTelemetryResponse(BaseModel):
    cpu_percent: float
    memory_percent: float
    memory_used_mb: float
    memory_total_mb: float
    disk_percent: float
    system_state: str
    active_tasks_count: int
    completed_tasks_count: int
    telemetry: Dict[str, Any] = Field(default_factory=dict)


class WebSocketMessage(BaseModel):
    type: str = Field(..., description="Event type discriminator")
    data: Optional[Dict[str, Any]] = Field(default_factory=dict)
    content: Optional[str] = None
    timestamp: Optional[float] = None
    request_id: Optional[str] = None


class TaskSummaryItem(BaseModel):
    task_id: str
    session_id: str = "default_session"
    goal: str
    status: str
    active_agent: Optional[str] = None
    active_tool: Optional[str] = None
    created_at: float
    updated_at: float
    completed_at: Optional[float] = None
    duration_seconds: Optional[float] = None
    task_version: int = 0
    context_version: int = 0
    parent_task_id: Optional[str] = None
    correlation_id: Optional[str] = None
    activity_phase: Optional[str] = None
    activity_summary: Optional[str] = None
    verification_state: str = "unknown"
    step_index: Optional[int] = None
    step_count: Optional[int] = None
    active_plan_id: Optional[str] = None
    active_plan_version: Optional[int] = None
    modification_pending: bool = False
    modification_status: Optional[str] = None
    is_parked_historical: bool = False
    browser_progress: Optional[Dict[str, Any]] = None


class TaskListResponse(BaseModel):
    tasks: List[TaskSummaryItem]
    total: int


class TaskDetailResponse(BaseModel):
    task_id: str
    session_id: str
    conversation_id: str
    goal: str
    intent: str
    status: str
    priority: str
    active_agent: Optional[str] = None
    active_tool: Optional[str] = None
    pending_question: Optional[str] = None
    waiting_reason: Optional[str] = None
    created_at: float
    updated_at: float
    completed_at: Optional[float] = None
    duration_seconds: Optional[float] = None
    variables: Dict[str, Any] = Field(default_factory=dict)
    checkpoints: List[Dict[str, Any]] = Field(default_factory=list)
    verified_artifacts: List[Dict[str, Any]] = Field(default_factory=list)
    recovery_state: Dict[str, Any] = Field(default_factory=dict)
    active_plan_id: Optional[str] = None
    active_plan_version: Optional[int] = None
    modification_pending: bool = False
    pending_modification_id: Optional[str] = None
    plan_history: List[Dict[str, Any]] = Field(default_factory=list)
    modifications: List[Dict[str, Any]] = Field(default_factory=list)
    browser_progress: Optional[Dict[str, Any]] = None


class TaskEventItem(BaseModel):
    event_id: Any
    task_id: str
    execution_id: Optional[str] = ""
    event_type: str
    timestamp: float
    payload: Dict[str, Any] = Field(default_factory=dict)


class TaskEventsResponse(BaseModel):
    task_id: str
    events: List[TaskEventItem]


class TaskCancelResponse(BaseModel):
    task_id: str
    success: bool
    message: str
    status: str


class ModifyTaskRequest(BaseModel):
    updated_goal: Optional[str] = None
    updated_parameters: Dict[str, Any] = Field(default_factory=dict)
    updated_constraints: List[str] = Field(default_factory=list)
    reason: str = "User task modification"
    session_id: Optional[str] = None


class TaskModifyResponse(BaseModel):
    task_id: str
    modification_request_id: str
    accepted: bool
    status: str
    active_plan_id: Optional[str] = None
    active_plan_version: Optional[int] = None
    waiting_for_settlement: bool = False
    clarification_question: Optional[str] = None
    blocked_by_uncertainty: bool = False
    preserved_step_ids: List[str] = Field(default_factory=list)
    superseded_step_ids: List[str] = Field(default_factory=list)
    invalidated_approval_ids: List[str] = Field(default_factory=list)
    message: str = ""


class MicrophoneStatusResponse(BaseModel):
    status: str
    listening: bool
    streaming: bool
    device_name: str = ""
    mode: str = "CLIENT_INGRESS"
    error: Optional[str] = None
    track_meta: Dict[str, Any] = Field(default_factory=dict)
    signal: Dict[str, Any] = Field(default_factory=dict)


class MicrophoneControlRequest(BaseModel):
    listening: Optional[bool] = None
    action: Optional[str] = None


class PerceptionStartRequest(BaseModel):
    scope_kind: str = Field("window", description="Authorized capture scope: 'window' or 'monitor'")
    target_hwnd: int = Field(0, description="Authorized window HWND when scope_kind='window'")
    target_pid: int = Field(0, description="Authorized process ID when scope_kind='window'")
    target_app_name: str = Field("", description="Authorized executable name when scope_kind='window'")
    monitor_index: Optional[int] = Field(None, description="Explicit monitor index when scope_kind='monitor'")
    active_mode: bool = Field(True, description="True for active cadence (4 FPS), False for low-activity (0.5 FPS)")
    ttl_seconds: Optional[float] = Field(300.0, description="Explicit consent expiration TTL in seconds")
    granted_by: str = Field("diagnostic_user", description="Trusted identity granting observation consent")


class PerceptionActionResponse(BaseModel):
    success: bool
    state: str
    failure_reason: str = "none"
    detail: str = ""
    purged_frames: int = 0
    capture_session_id: Optional[str] = None


class PerceptionStatusResponse(BaseModel):
    status: Dict[str, Any] = Field(default_factory=dict)
    metrics: Dict[str, Any] = Field(default_factory=dict)


class SafetyStatusResponse(BaseModel):
    status: Dict[str, Any] = Field(default_factory=dict)
    counters: Dict[str, Any] = Field(default_factory=dict)
    recent_latencies: List[Dict[str, Any]] = Field(default_factory=list)
    arbiter: Dict[str, Any] = Field(default_factory=dict)


class SafetyActionRequest(BaseModel):
    source: str = Field("trusted_ui", description="Trusted human/UI control source")
    reason: str = Field("", description="Optional operator reason")
    authorized_by: str = Field("desktop_user", description="Trusted human identity authorizing reset")


class SafetyActionResponse(BaseModel):
    success: bool
    state: str
    safety_generation: int = 1
    reason: str = ""
    detail: str = ""




