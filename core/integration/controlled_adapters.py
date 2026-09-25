"""
Controlled Automation Adapters for SAM V2 Integration Testing.

Provides deterministic, thread-safe test doubles at the external tool boundary.
Preserves all ToolRegistry, ToolCallingLayer, PermissionManager, and CancellationToken contracts.
"""

from __future__ import annotations

import time
from typing import Dict, Any, Optional, List

from core.results.action_result import ActionResult, ExecutionStatus, VerificationStatus
from core.session.context import TaskContext
from core.cancellation.token import CancellationToken
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)


class ControlledDurationTool(BaseTool):
    """
    Tool with precisely controlled execution duration.
    Cooperatively respects CancellationToken and records exact execution timestamps.
    """

    def __init__(
        self,
        name: str = "controlled_duration",
        default_duration: float = 0.2,
        required_resources: Optional[List[str]] = None,
        permission_level: PermissionLevel = PermissionLevel.READ_ONLY,
    ) -> None:
        schema = ToolSchema(
            name=name,
            description=f"Controlled duration test tool ({name})",
            parameters={
                "duration_s": ToolParameter(
                    name="duration_s",
                    type_name="number",
                    description="Execution duration in seconds",
                    required=False,
                    default=default_duration,
                ),
                "payload": ToolParameter(
                    name="payload",
                    type_name="string",
                    description="Optional string payload to return",
                    required=False,
                    default="done",
                ),
            },
        )
        super().__init__(
            name=name,
            description=f"Controlled duration test tool ({name})",
            input_schema=schema,
            permission_level=permission_level,
            required_resources=required_resources or [],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )
        self.default_duration = default_duration
        self.execution_log: List[Dict[str, Any]] = []

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        dur = float(params.get("duration_s", self.default_duration))
        payload = str(params.get("payload", "done"))
        start_ts = time.time()

        # Cooperatively sleep in 10ms intervals
        remaining = dur
        cancelled = False
        while remaining > 0:
            if cancellation_token and cancellation_token.is_cancelled:
                cancelled = True
                break
            sleep_chunk = min(0.01, remaining)
            time.sleep(sleep_chunk)
            remaining -= sleep_chunk

        end_ts = time.time()
        actual_dur_ms = (end_ts - start_ts) * 1000.0

        rec = {
            "start_time": start_ts,
            "end_time": end_ts,
            "duration_ms": actual_dur_ms,
            "cancelled": cancelled,
            "payload": payload,
        }
        self.execution_log.append(rec)

        if cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Cancelled during sleep: {cancellation_token.cancellation_reason if cancellation_token else 'User cancel'}",
                error_type="CancelledError",
                duration_ms=actual_dur_ms,
            )

        return ActionResult.execution_success(
            action=self.name,
            output=f"Completed {self.name} after {actual_dur_ms:.1f}ms: {payload}",
            duration_ms=actual_dur_ms,
            data={"start_time": start_ts, "end_time": end_ts, "payload": payload},
        )


class ControlledFailingTool(BaseTool):
    """
    Tool that intentionally fails with a configurable error and retry behavior.
    """

    def __init__(
        self,
        name: str = "controlled_failing",
        error_message: str = "Intentional controlled failure",
        error_type: str = "ExecutionError",
        fail_times: int = 999,  # Number of times to fail before succeeding (if retried)
        max_retries: int = 0,
    ) -> None:
        schema = ToolSchema(
            name=name,
            description=f"Controlled failing tool ({name})",
            parameters={
                "message": ToolParameter(
                    name="message",
                    type_name="string",
                    description="Error message override",
                    required=False,
                    default="",
                )
            },
        )
        super().__init__(
            name=name,
            description=f"Controlled failing tool ({name})",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=[],
            timeout=5.0,
            retry_policy=RetryPolicy(max_retries=max_retries),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )
        self.error_message = error_message
        self.error_type = error_type
        self.fail_times = fail_times
        self.call_count = 0

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        self.call_count += 1
        msg = params.get("message") or self.error_message

        if self.call_count <= self.fail_times:
            return ActionResult.execution_failure(
                action=self.name,
                error=msg,
                error_type=self.error_type,
            )

        return ActionResult.execution_success(
            action=self.name,
            output=f"Recovered after {self.call_count} attempts",
        )


class ControlledWhatsAppTool(BaseTool):
    """
    Safe test double for WhatsApp send operations.
    Enforces CONFIRMATION_REQUIRED, refuses to send real messages,
    and supports ambiguous contact detection.
    """

    def __init__(
        self,
        name: str = "whatsapp.send_message",
        simulate_ambiguity_for: Optional[List[str]] = None,
    ) -> None:
        schema = ToolSchema(
            name=name,
            description="Send a message to a verified contact in WhatsApp Desktop.",
            parameters={
                "contact_name": ToolParameter(
                    name="contact_name",
                    type_name="string",
                    description="The target contact or chat name.",
                    required=True,
                ),
                "message": ToolParameter(
                    name="message",
                    type_name="string",
                    description="The message text to send.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name=name,
            description="Controlled WhatsApp message sender",
            input_schema=schema,
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            required_resources=["whatsapp.session"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )
        self.simulate_ambiguity_for = [c.lower() for c in (simulate_ambiguity_for or ["rahul"])]
        self.sent_messages: List[Dict[str, Any]] = []

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        contact_name = (params.get("contact_name") or "").strip()
        message = (params.get("message") or "").strip()

        if not contact_name:
            return ActionResult.execution_failure(
                action=self.name,
                error="Contact name is required",
                error_type="InvalidArgumentsError",
            )

        # Ambiguous contact check
        if contact_name.lower() in self.simulate_ambiguity_for:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Multiple contacts matched '{contact_name}'. Disambiguation required.",
                error_type="AmbiguousContactError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error="Send cancelled before completion",
                error_type="CancelledError",
            )

        rec = {
            "contact_name": contact_name,
            "message": message,
            "timestamp": time.time(),
        }
        self.sent_messages.append(rec)

        return ActionResult.execution_success(
            action=self.name,
            output=f"Simulated WhatsApp message sent to '{contact_name}': '{message}'",
            data=rec,
            verified=True,
            verification_status=VerificationStatus.VERIFIED.value,
        )


class ControlledResourceTool(BaseTool):
    """
    Tool that acquires a designated exclusive resource to test contention and serialization.
    """

    def __init__(
        self,
        name: str,
        resource_name: str,
        duration_s: float = 0.1,
    ) -> None:
        schema = ToolSchema(
            name=name,
            description=f"Resource test tool ({name})",
            parameters={},
        )
        super().__init__(
            name=name,
            description=f"Resource test tool ({name})",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=[resource_name],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )
        self.resource_name = resource_name
        self.duration_s = duration_s
        self.start_times: List[float] = []
        self.end_times: List[float] = []

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        st = time.time()
        self.start_times.append(st)
        time.sleep(self.duration_s)
        et = time.time()
        self.end_times.append(et)

        return ActionResult.execution_success(
            action=self.name,
            output=f"Resource {self.resource_name} held from {st:.3f} to {et:.3f}",
            data={"start_time": st, "end_time": et, "duration_ms": (et - st) * 1000.0},
        )
