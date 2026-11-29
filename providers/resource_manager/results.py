"""
Structured ModelResult contracts for Sam V2 Model Resource Manager.
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, Iterator


class ModelResultStatus(str, Enum):
    """Execution status for a model inference request."""
    COMPLETED = "COMPLETED"
    FAILED    = "FAILED"
    CANCELLED = "CANCELLED"
    TIMEOUT   = "TIMEOUT"


@dataclass
class ModelResult:
    """
    Standardized, strongly-typed result of a model inference request.
    Strictly distinguishes execution failure, cancellation, and timeout.
    """
    request_id: str
    model_role: str
    success: bool
    status: ModelResultStatus = ModelResultStatus.COMPLETED
    output: str = ""
    error: Optional[str] = None
    error_type: Optional[str] = None
    duration_ms: float = 0.0
    queue_wait_ms: float = 0.0
    inference_duration_ms: float = 0.0
    provider: str = "UNKNOWN"
    model_identifier: str = ""
    is_cancelled: bool = False
    is_timed_out: bool = False
    telemetry: Dict[str, Any] = field(default_factory=dict)
    stream_generator: Optional[Iterator[str]] = None

    @classmethod
    def success_result(
        cls,
        request_id: str,
        model_role: str,
        output: str,
        duration_ms: float,
        queue_wait_ms: float,
        inference_duration_ms: float,
        provider: str,
        model_identifier: str,
        telemetry: Optional[Dict[str, Any]] = None,
        stream_generator: Optional[Iterator[str]] = None,
    ) -> "ModelResult":
        """Factory for successful model execution."""
        return cls(
            request_id=request_id,
            model_role=model_role,
            success=True,
            status=ModelResultStatus.COMPLETED,
            output=output,
            duration_ms=duration_ms,
            queue_wait_ms=queue_wait_ms,
            inference_duration_ms=inference_duration_ms,
            provider=provider,
            model_identifier=model_identifier,
            is_cancelled=False,
            is_timed_out=False,
            telemetry=telemetry or {},
            stream_generator=stream_generator,
        )

    @classmethod
    def failure_result(
        cls,
        request_id: str,
        model_role: str,
        error: str,
        error_type: str = "ModelInferenceError",
        duration_ms: float = 0.0,
        queue_wait_ms: float = 0.0,
        inference_duration_ms: float = 0.0,
        provider: str = "UNKNOWN",
        model_identifier: str = "",
        telemetry: Optional[Dict[str, Any]] = None,
    ) -> "ModelResult":
        """Factory for model execution failure."""
        return cls(
            request_id=request_id,
            model_role=model_role,
            success=False,
            status=ModelResultStatus.FAILED,
            error=error,
            error_type=error_type,
            duration_ms=duration_ms,
            queue_wait_ms=queue_wait_ms,
            inference_duration_ms=inference_duration_ms,
            provider=provider,
            model_identifier=model_identifier,
            is_cancelled=False,
            is_timed_out=False,
            telemetry=telemetry or {},
        )

    @classmethod
    def cancellation_result(
        cls,
        request_id: str,
        model_role: str,
        reason: str = "Request was cancelled",
        queue_wait_ms: float = 0.0,
        inference_duration_ms: float = 0.0,
        provider: str = "UNKNOWN",
        model_identifier: str = "",
        telemetry: Optional[Dict[str, Any]] = None,
    ) -> "ModelResult":
        """Factory for cooperatively cancelled request."""
        total_ms = queue_wait_ms + inference_duration_ms
        return cls(
            request_id=request_id,
            model_role=model_role,
            success=False,
            status=ModelResultStatus.CANCELLED,
            error=reason,
            error_type="CancelledError",
            duration_ms=total_ms,
            queue_wait_ms=queue_wait_ms,
            inference_duration_ms=inference_duration_ms,
            provider=provider,
            model_identifier=model_identifier,
            is_cancelled=True,
            is_timed_out=False,
            telemetry=telemetry or {},
        )

    @classmethod
    def timeout_result(
        cls,
        request_id: str,
        model_role: str,
        timeout_type: str = "QUEUE_TIMEOUT",  # "QUEUE_TIMEOUT" or "EXECUTION_TIMEOUT"
        reason: str = "Request timed out",
        queue_wait_ms: float = 0.0,
        inference_duration_ms: float = 0.0,
        provider: str = "UNKNOWN",
        model_identifier: str = "",
        telemetry: Optional[Dict[str, Any]] = None,
    ) -> "ModelResult":
        """Factory for timed out request."""
        total_ms = queue_wait_ms + inference_duration_ms
        tel = telemetry or {}
        tel["timeout_phase"] = timeout_type
        return cls(
            request_id=request_id,
            model_role=model_role,
            success=False,
            status=ModelResultStatus.TIMEOUT,
            error=reason,
            error_type=timeout_type,
            duration_ms=total_ms,
            queue_wait_ms=queue_wait_ms,
            inference_duration_ms=inference_duration_ms,
            provider=provider,
            model_identifier=model_identifier,
            is_cancelled=False,
            is_timed_out=True,
            telemetry=tel,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serializes ModelResult into dictionary representation."""
        return {
            "request_id": self.request_id,
            "model_role": self.model_role,
            "success": self.success,
            "status": self.status.value,
            "output": self.output,
            "error": self.error,
            "error_type": self.error_type,
            "duration_ms": self.duration_ms,
            "queue_wait_ms": self.queue_wait_ms,
            "inference_duration_ms": self.inference_duration_ms,
            "provider": self.provider,
            "model_identifier": self.model_identifier,
            "is_cancelled": self.is_cancelled,
            "is_timed_out": self.is_timed_out,
            "telemetry": self.telemetry,
            "is_streaming": self.stream_generator is not None,
        }
