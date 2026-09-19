from dataclasses import dataclass, field
from typing import Optional, Any, Dict


class ActionResult(dict):
    """
    Standard ActionResult contract for Buddy.
    Subclasses dict for 100% backward compatibility with dictionary consumers and string equality tests.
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
        # Compatibility arguments:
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

        status_str = status_string or status or ("SUCCESS" if success else "FAILED")
        verif_status = verification_status or verification or ("OK" if (verified and success) else "")
        err_type = error_type or error or (failure_reason if not success else None)
        msg = message or output or failure_reason or verification or ""
        meta = metadata if metadata is not None else (data if data is not None else {})

        super().__init__(
            success=success,
            action=action,
            message=msg,
            data=meta,
            duration_ms=duration_ms,
            verified=verified,
            verification_status=verif_status,
            retry_count=retry_count,
            error_type=err_type,
            status=status_str.upper() if status_str else ("SUCCESS" if success else "FAILED"),
            status_string=status_str.lower(),
            verification=verif_status,
            failure_reason=msg if not success else "",
            execution_time=round(duration_ms / 1000.0, 3),
            metadata=meta,
            output=output or msg,
            error=err_type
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
            )
        return super().__eq__(other)


@dataclass
class RetryPolicy:
    max_retries: int = 1
    backoff_factor: float = 1.0

    def should_retry(self, result: ActionResult) -> bool:
        """Returns True if the result represents a retriable failure."""
        return not result.success and result.error not in ("blocked", "permission_denied")
