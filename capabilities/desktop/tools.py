"""
Desktop Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/desktop.py during Phase E7.
Delegates to capabilities.desktop drivers.
"""

from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.tools.base import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from capabilities.desktop.router import ExecutionCoordinator, AutomationAction


class DesktopOpenAppTool(BaseTool):
    """Tool for launching or focusing desktop applications."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="desktop.open_app",
            description="Launch or bring a desktop application to the foreground.",
            parameters={
                "app_name": ToolParameter(
                    name="app_name",
                    type_name="string",
                    description="Name or path of the application to open (e.g. 'notepad', 'calc', 'spotify').",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="desktop.open_app",
            description="Launch or focus a desktop application.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["APP_FOCUS"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        from core.app_resolver import normalize_app_target
        app_name = normalize_app_target(params.get("app_name") or params.get("target") or "")
        if not app_name:
            return ActionResult.execution_failure(
                action="desktop.open_app",
                error="Parameter 'app_name' must not be empty.",
                error_type="InvalidParameterError",
            )

        from events.state import emit_event
        coordinator = ExecutionCoordinator()
        action = AutomationAction(
            action_type="open_app",
            target=app_name,
            metadata={"target": app_name, "app_name": app_name},
        )
        emit_event("DRIVER_STARTED", {
            "tool": self.name,
            "action": "open_app",
            "target": app_name,
        })
        res = coordinator.execute_action(action)
        emit_event("DRIVER_COMPLETED", {
            "tool": self.name,
            "action": "open_app",
            "target": app_name,
            "success": bool(getattr(res, "success", False)),
        })
        return res

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        from core.app_resolver import normalize_app_target
        app_name = normalize_app_target(params.get("app_name") or params.get("target") or "")
        if app_name:
            try:
                from capabilities.desktop.app_actions import verify_active_app
                is_active = verify_active_app(app_name)
                if not is_active and app_name.lower() == "spotify":
                    from capabilities.spotify.driver import SpotifyDriver
                    if SpotifyDriver.get_spotify_hwnd():
                        is_active = True
                result.verified = is_active
                result.verification_status = VerificationStatus.VERIFIED.value if is_active else VerificationStatus.FAILED.value
                if is_active:
                    result.verification = f"Verified {app_name} is running and responsive."
            except Exception as ve:
                result.verification_status = VerificationStatus.UNAVAILABLE.value
                result["verification_error"] = str(ve)
        else:
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
        return result


class DesktopWindowControlTool(BaseTool):
    """Tool for window actions: focus, minimize, maximize, restore, close."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="desktop.window_control",
            description="Control window state (focus, minimize, maximize, restore, close).",
            parameters={
                "action_type": ToolParameter(
                    name="action_type",
                    type_name="string",
                    description="Window action (focus_window, maximize_window, minimize_window, restore_window, close_window).",
                    required=True,
                ),
                "title": ToolParameter(
                    name="title",
                    type_name="string",
                    description="Window title substring or identifier.",
                    required=False,
                    default="",
                ),
            },
        )
        super().__init__(
            name="desktop.window_control",
            description="Manage window positioning and state.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["APP_FOCUS"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        action_type = params.get("action_type", "").strip()
        title = params.get("title", "").strip()

        coordinator = ExecutionCoordinator()
        action = AutomationAction(
            action_type=action_type,
            target=title,
            metadata={"title": title},
        )
        return coordinator.execute_action(action)


class DesktopMediaControlTool(BaseTool):
    """Tool for controlling media playback (play_pause, next_track, prev_track, stop)."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="desktop.media_control",
            description="Trigger media key playback actions (play, pause, next, prev, stop).",
            parameters={
                "control": ToolParameter(
                    name="control",
                    type_name="string",
                    description="Playback command (play_pause, next_track, prev_track, stop).",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="desktop.media_control",
            description="Trigger keyboard media key commands.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["AUDIO_INPUT"],
            timeout=5.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=False,
            supports_cancellation=False,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        control = params.get("control", "").strip()

        coordinator = ExecutionCoordinator()
        action = AutomationAction(
            action_type="media_control",
            target=control,
            metadata={"control": control},
        )
        return coordinator.execute_action(action)


__all__ = [
    "DesktopOpenAppTool",
    "DesktopWindowControlTool",
    "DesktopMediaControlTool",
]
