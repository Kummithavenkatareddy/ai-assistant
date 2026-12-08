"""
Canonical ActionResult contract for Sam V2.
Consolidated into contracts/ during Phase E2.
Preserves 100% backward compatibility with core.models.ActionResult and core.results.action_result.
"""

from enum import Enum
from typing import Optional, Any, Dict


class ExecutionStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED  = "FAILED"
    FAILURE = "FAILED"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"
    SKIPPED = "SKIPPED"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


class VerificationStatus(str, Enum):
    OK                   = "OK"
    VERIFIED             = "VERIFIED"
    UNAVAILABLE          = "UNAVAILABLE"
    FAILED               = "FAILED"
    DELIVERY_UNVERIFIED  = "DELIVERY_UNVERIFIED"
    NOT_APPLICABLE       = "NOT_APPLICABLE"


class ActionResult(dict):
    """
    Standard ActionResult contract for Sam V2.
    Subclasses dict for 100% backward compatibility with existing dictionary
    consumers and string equality assertions.
    """

    def __init__(
        self,
        success: bool,
        action: str = "",
        message: str = "",
        data: Optional[Dict[str, Any]] = None,
        duration_ms: float = 0.0,
        verified: bool = False,
        verification_status: str = "",
        retry_count: int = 0,
        error_type: Optional[str] = None,
        # Extended V2 fields
        task_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        correlation_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        execution_status: Optional[str] = None,
        verification_details: Optional[Any] = None,
        request_id: Optional[str] = None,
        execution_id: Optional[str] = None,
        attempt_number: Optional[int] = None,
        # Backward-compatibility arguments:
        execution_time: float = 0.0,
        verification: str = "",
        failure_reason: str = "",
        status_string: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        status: Optional[str] = None,
        output: str = "",
        error: Optional[str] = None,
        **kwargs
    ):
        if isinstance(success, str):
            status = success
            success = (status.upper() == "SUCCESS")

        if execution_time > 0 and duration_ms == 0.0:
            duration_ms = execution_time * 1000.0

        status_str = status or execution_status or status_string or ("SUCCESS" if success else "FAILED")
        verif_status = verification_status or verification or ("OK" if (verified and success) else "")
        err_type = error_type or error or (failure_reason if not success else None)
        msg = message or output or failure_reason or verification or ""
        meta = metadata if metadata is not None else (data if data is not None else {})
        data_payload = data if data is not None else (metadata if metadata is not None else {})
        resolved_attempt = attempt_number if attempt_number is not None else (retry_count + 1 if retry_count >= 0 else 1)

        super().__init__(
            success=success,
            action=action or tool_name or "",
            message=msg,
            data=data_payload,
            duration_ms=duration_ms,
            verified=verified,
            verification_status=verif_status,
            retry_count=retry_count,
            error_type=err_type,
            # Extended V2 metadata
            task_id=task_id,
            tool_name=tool_name or action or "",
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            execution_status=status_str.upper() if status_str else ("SUCCESS" if success else "FAILED"),
            verification_details=verification_details or {},
            request_id=request_id,
            execution_id=execution_id,
            attempt_number=resolved_attempt,
            # Backward-compatibility aliases
            status=status_str.upper() if status_str else ("SUCCESS" if success else "FAILED"),
            status_string=status_str.lower(),
            verification=verif_status,
            failure_reason=msg if not success else "",
            execution_time=round(duration_ms / 1000.0, 3),
            metadata=meta,
            output=output or msg,
            error=error or failure_reason or err_type,
        )
        for k, v in kwargs.items():
            self[k] = v

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"'ActionResult' object has no attribute '{name}'")

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value
        if name == "execution_time" and isinstance(value, (int, float)):
            self["duration_ms"] = value * 1000.0
        elif name == "duration_ms" and isinstance(value, (int, float)):
            self["execution_time"] = round(value / 1000.0, 3)
        elif name == "status" and isinstance(value, str):
            self["success"] = (value.upper() == "SUCCESS")
        elif name == "success" and isinstance(value, bool):
            self["status"] = "SUCCESS" if value else "FAILED"
            self["execution_status"] = "SUCCESS" if value else "FAILED"

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, str):
            if other in ("success", "SUCCESS"):
                return self["success"]
            elif other in ("failure", "FAILED"):
                return not self["success"]
            return (
                other == self.get("status_string")
                or other == self.get("status")
                or other == self.get("failure_reason")
                or other == self.get("verification")
                or other == self.get("error_type")
                or other == self.get("execution_status")
            )
        return super().__eq__(other)

    @property
    def is_success(self) -> bool:
        return bool(self.get("success", False))

    @property
    def is_failure(self) -> bool:
        return not self.is_success

    @property
    def is_outcome_unknown(self) -> bool:
        return self.get("execution_status") == ExecutionStatus.OUTCOME_UNKNOWN.value or self.get("status") == ExecutionStatus.OUTCOME_UNKNOWN.value

    @property
    def is_cancelled(self) -> bool:
        return self.get("execution_status") == "CANCELLED" or self.get("status") == "CANCELLED"

    @property
    def action_type(self) -> str:
        return self.get("action") or self.get("tool_name") or ""

    @property
    def error_message(self) -> str:
        return self.get("message") or self.get("failure_reason") or self.get("error") or ""

    @property
    def error_code(self) -> Optional[str]:
        return self.get("error_code") or self.get("error_type")

    def to_dict(self) -> Dict[str, Any]:
        """Returns a standard dictionary representation of this ActionResult."""
        return dict(self)

    def mark_verification_failure(self, details: str) -> None:
        """Sets verification outcome to failed while retaining execution status."""
        self.verified = False
        self.verification_status = VerificationStatus.FAILED.value
        self.verification_details = {"reason": details}

    def mark_verification_success(self, details: str = "") -> None:
        """Sets verification outcome to verified."""
        self.verified = True
        self.verification_status = VerificationStatus.VERIFIED.value
        if details:
            self.verification_details = {"details": details}

    @classmethod
    def execution_success(
        cls,
        action: str,
        message: str = "Execution succeeded",
        data: Optional[Dict[str, Any]] = None,
        duration_ms: float = 0.0,
        task_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        verified: bool = False,
        verification_status: str = "",
        output: Optional[str] = None,
        **kwargs: Any,
    ) -> "ActionResult":
        msg = output if output is not None else message
        return cls(
            success=True,
            action=action,
            message=msg,
            data=data or {},
            duration_ms=duration_ms,
            task_id=task_id,
            tool_name=tool_name or action,
            verified=verified,
            verification_status=verification_status,
            execution_status=ExecutionStatus.SUCCESS.value,
            output=msg,
            **kwargs,
        )

    @classmethod
    def execution_failure(
        cls,
        action: str,
        error: Optional[str] = None,
        message: Optional[str] = None,
        error_type: Optional[str] = None,
        duration_ms: float = 0.0,
        task_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        output: Optional[str] = None,
        **kwargs: Any,
    ) -> "ActionResult":
        err_msg = output or error or message or "Execution failed"
        return cls(
            success=False,
            action=action,
            message=err_msg,
            failure_reason=err_msg,
            error=err_msg,
            error_type=error_type or "EXECUTION_ERROR",
            duration_ms=duration_ms,
            task_id=task_id,
            tool_name=tool_name or action,
            verified=False,
            verification_status=VerificationStatus.FAILED.value,
            execution_status=ExecutionStatus.FAILED.value,
            output=err_msg,
            **kwargs,
        )

    @classmethod
    def verification_unavailable(
        cls,
        action: str,
        message: str = "Executed successfully (verification unavailable)",
        data: Optional[Dict[str, Any]] = None,
        duration_ms: float = 0.0,
        task_id: Optional[str] = None,
        output: Optional[str] = None,
        **kwargs: Any,
    ) -> "ActionResult":
        """Special constructor ensuring verification unavailable does not fail execution."""
        msg = output if output is not None else message
        return cls(
            success=True,
            action=action,
            message=msg,
            data=data or {},
            duration_ms=duration_ms,
            task_id=task_id,
            verified=False,
            verification_status=VerificationStatus.UNAVAILABLE.value,
            execution_status=ExecutionStatus.SUCCESS.value,
            output=msg,
            **kwargs,
        )


    @classmethod
    def outcome_unknown(
        cls,
        action: str = "",
        message: str = "Execution outcome could not be determined with certainty.",
        data: Optional[Dict[str, Any]] = None,
        duration_ms: float = 0.0,
        task_id: Optional[str] = None,
        output: Optional[str] = None,
        error_type: Optional[str] = "OUTCOME_UNKNOWN",
        **kwargs: Any,
    ) -> "ActionResult":
        """Special constructor for ambiguous outcomes where side effect may have occurred."""
        msg = output if output is not None else message
        return cls(
            success=False,
            action=action,
            message=msg,
            data=data or {},
            duration_ms=duration_ms,
            task_id=task_id,
            verified=False,
            verification_status=VerificationStatus.UNAVAILABLE.value,
            execution_status=ExecutionStatus.OUTCOME_UNKNOWN.value,
            status=ExecutionStatus.OUTCOME_UNKNOWN.value,
            output=msg,
            error=msg,
            error_type=error_type,
            **kwargs,
        )

    @classmethod
    def requires_approval(
        cls,
        action: str,
        message: str = "Execution requires trusted human approval",
        approval_id: Optional[str] = None,
        task_id: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> "ActionResult":
        """Special constructor when an action requires trusted human confirmation before execution."""
        meta = dict(data or {})
        if approval_id:
            meta["approval_id"] = approval_id
        return cls(
            success=False,
            action=action,
            message=message,
            data=meta,
            task_id=task_id,
            verified=False,
            verification_status=VerificationStatus.UNAVAILABLE.value,
            execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
            status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
            error=message,
            error_type="REQUIRES_APPROVAL",
            **kwargs,
        )

__all__ = [

    "ActionResult",
    "ExecutionStatus",
    "VerificationStatus",
]
