"""
ExecutionCapability contract, signing, and verification primitives for SAM Phase 1A.

Provides HMAC-SHA256 authenticated, single-use, process-bound, attempt-bound
capabilities for authorized adapter execution.
"""

from dataclasses import dataclass, field
import hashlib
import hmac
import logging
import secrets
import threading
import time
from typing import Dict, Optional, Set
import uuid

logger = logging.getLogger(__name__)


class ExecutionCapabilityError(Exception):
    """Base exception for capability validation failures."""
    pass


class MissingExecutionCapabilityError(ExecutionCapabilityError):
    """Raised when an operation requires an ExecutionCapability but none was provided."""
    pass


class InvalidExecutionCapabilityError(ExecutionCapabilityError):
    """Raised when an ExecutionCapability is invalid, tampered with, mismatched, or replayed."""
    pass


class ExpiredExecutionCapabilityError(InvalidExecutionCapabilityError):
    """Raised when an ExecutionCapability has passed its monotonic validity window."""
    pass


@dataclass(frozen=True)
class ExecutionCapability:
    """
    Immutable capability granting permission for a specific execution attempt.
    
    Fields are cryptographically bound by an HMAC-SHA256 signature generated
    by the authoritative runtime capability issuer.
    """
    capability_id: str
    task_id: str
    attempt_id: str
    approval_id: str
    tool_name: str
    operation: str
    canonical_resource_id: str
    canonical_arg_digest: str
    process_instance_id: str
    valid_until_monotonic: float
    signature: str

    def canonical_payload(self) -> str:
        """Deterministic string representation for cryptographic signing."""
        return (
            f"{self.capability_id}|"
            f"{self.task_id}|"
            f"{self.attempt_id}|"
            f"{self.approval_id}|"
            f"{self.tool_name}|"
            f"{self.operation}|"
            f"{self.canonical_resource_id}|"
            f"{self.canonical_arg_digest}|"
            f"{self.process_instance_id}|"
            f"{self.valid_until_monotonic:.6f}"
        )


class CapabilitySigner:
    """
    Authoritative issuer and verifier of ExecutionCapabilities.
    
    Guarantees:
    - In-memory master secret is unique per process instance and never written to disk.
    - In-memory expiry checked against time.monotonic() (unaffected by NTP or wall-clock shifts).
    - Single-use consumption enforced via an in-memory set with thread synchronization.
    """

    def __init__(
        self,
        process_instance_id: str,
        master_secret: Optional[bytes] = None,
        default_ttl_seconds: float = 30.0,
    ):
        self.process_instance_id = process_instance_id
        self._master_secret = master_secret or secrets.token_bytes(32)
        self.default_ttl_seconds = default_ttl_seconds
        self._consumed_capability_ids: Set[str] = set()
        self._reserved_capability_ids: Dict[str, int] = {}
        self._lock = threading.Lock()

    def compute_signature(self, payload: str) -> str:
        """Computes HMAC-SHA256 signature for the given payload."""
        return hmac.new(
            self._master_secret, payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def sign_capability(
        self,
        task_id: str,
        attempt_id: str,
        approval_id: str,
        tool_name: str,
        operation: str,
        canonical_resource_id: str,
        canonical_arg_digest: str,
        ttl_seconds: Optional[float] = None,
    ) -> ExecutionCapability:
        """
        Signs and issues a new ExecutionCapability.
        """
        capability_id = f"cap-{uuid.uuid4().hex}"
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds
        valid_until_monotonic = time.monotonic() + ttl

        payload = (
            f"{capability_id}|"
            f"{task_id}|"
            f"{attempt_id}|"
            f"{approval_id}|"
            f"{tool_name}|"
            f"{operation}|"
            f"{canonical_resource_id}|"
            f"{canonical_arg_digest}|"
            f"{self.process_instance_id}|"
            f"{valid_until_monotonic:.6f}"
        )
        signature = self.compute_signature(payload)

        return ExecutionCapability(
            capability_id=capability_id,
            task_id=task_id,
            attempt_id=attempt_id,
            approval_id=approval_id,
            tool_name=tool_name,
            operation=operation,
            canonical_resource_id=canonical_resource_id,
            canonical_arg_digest=canonical_arg_digest,
            process_instance_id=self.process_instance_id,
            valid_until_monotonic=valid_until_monotonic,
            signature=signature,
        )

    def verify_capability(
        self,
        capability: Optional[ExecutionCapability],
        attempt_id: str,
        tool_name: str,
        operation: str,
        canonical_resource_id: str,
        canonical_arg_digest: str,
        task_id: Optional[str] = None,
        consume: bool = True,
        reserve: bool = False,
    ) -> None:
        """
        Validates an ExecutionCapability against execution parameters, cryptographic signature,
        expiration, and single-use / atomic execution-reservation constraints.

        Raises:
            MissingExecutionCapabilityError: If capability is None.
            ExpiredExecutionCapabilityError: If monotonic expiration window has passed.
            InvalidExecutionCapabilityError: If signature, fields, or single-use verification fails.
        """
        if capability is None:
            raise MissingExecutionCapabilityError(
                "Execution failed closed: Missing required ExecutionCapability."
            )

        # 1. Process instance boundary verification
        if capability.process_instance_id != self.process_instance_id:
            raise InvalidExecutionCapabilityError(
                f"Capability process_instance_id '{capability.process_instance_id}' does not match "
                f"current running process '{self.process_instance_id}'."
            )

        # 2. Monotonic expiration verification
        now_monotonic = time.monotonic()
        if now_monotonic > capability.valid_until_monotonic:
            raise ExpiredExecutionCapabilityError(
                f"Capability expired (now={now_monotonic:.4f}, valid_until={capability.valid_until_monotonic:.4f})."
            )

        # 3. Exact field binding verification
        if capability.attempt_id != attempt_id:
            raise InvalidExecutionCapabilityError(
                f"Capability attempt_id mismatch: issued for '{capability.attempt_id}', executing '{attempt_id}'."
            )
        if capability.tool_name != tool_name:
            raise InvalidExecutionCapabilityError(
                f"Capability tool_name mismatch: issued for '{capability.tool_name}', executing '{tool_name}'."
            )
        if capability.operation != operation:
            raise InvalidExecutionCapabilityError(
                f"Capability operation mismatch: issued for '{capability.operation}', executing '{operation}'."
            )
        if capability.canonical_resource_id != canonical_resource_id:
            raise InvalidExecutionCapabilityError(
                f"Capability canonical_resource_id mismatch: issued for '{capability.canonical_resource_id}', "
                f"executing '{canonical_resource_id}'."
            )
        if capability.canonical_arg_digest != canonical_arg_digest:
            raise InvalidExecutionCapabilityError(
                f"Capability canonical_arg_digest mismatch: issued for '{capability.canonical_arg_digest}', "
                f"executing '{canonical_arg_digest}'."
            )
        if task_id is not None and capability.task_id != task_id:
            raise InvalidExecutionCapabilityError(
                f"Capability task_id mismatch: issued for '{capability.task_id}', executing '{task_id}'."
            )

        # 4. Cryptographic HMAC signature verification
        expected_payload = capability.canonical_payload()
        expected_signature = self.compute_signature(expected_payload)
        if not hmac.compare_digest(expected_signature, capability.signature):
            raise InvalidExecutionCapabilityError(
                "Cryptographic verification failed: capability HMAC signature is invalid or tampered with."
            )

        # 5. Atomic single-use reservation and consumption verification (Replay & race prevention)
        current_tid = threading.get_ident()
        with self._lock:
            if capability.capability_id in self._consumed_capability_ids:
                raise InvalidExecutionCapabilityError(
                    f"Capability '{capability.capability_id}' has already been consumed (replay attack rejected)."
                )
            reserver_tid = self._reserved_capability_ids.get(capability.capability_id)
            if reserve:
                if reserver_tid is not None:
                    raise InvalidExecutionCapabilityError(
                        f"Capability '{capability.capability_id}' is already reserved by an active execution (concurrent replay rejected)."
                    )
                if consume:
                    self._consumed_capability_ids.add(capability.capability_id)
                else:
                    self._reserved_capability_ids[capability.capability_id] = current_tid
            elif consume:
                if reserver_tid is not None and reserver_tid != current_tid:
                    raise InvalidExecutionCapabilityError(
                        f"Capability '{capability.capability_id}' is reserved by another execution thread."
                    )
                self._reserved_capability_ids.pop(capability.capability_id, None)
                self._consumed_capability_ids.add(capability.capability_id)
            elif reserver_tid is not None and reserver_tid != current_tid:
                raise InvalidExecutionCapabilityError(
                    f"Capability '{capability.capability_id}' is currently reserved for active execution."
                )

    def consume_capability(self, capability_id: str) -> None:
        """Atomically promotes a reserved or verified capability to permanently consumed."""
        with self._lock:
            self._reserved_capability_ids.pop(capability_id, None)
            self._consumed_capability_ids.add(capability_id)


_CANONICAL_SIGNER: Optional[CapabilitySigner] = None
_SIGNER_LOCK = threading.Lock()


def get_capability_signer(process_instance_id: Optional[str] = None) -> CapabilitySigner:
    """Returns the process-wide authoritative CapabilitySigner singleton."""
    global _CANONICAL_SIGNER
    if _CANONICAL_SIGNER is None:
        with _SIGNER_LOCK:
            if _CANONICAL_SIGNER is None:
                proc_id = process_instance_id or f"proc-{uuid.uuid4().hex[:12]}"
                _CANONICAL_SIGNER = CapabilitySigner(process_instance_id=proc_id)
    return _CANONICAL_SIGNER


def reset_capability_signer(signer: Optional[CapabilitySigner] = None) -> None:
    """Resets the process-wide CapabilitySigner singleton (for test isolation)."""
    global _CANONICAL_SIGNER
    with _SIGNER_LOCK:
        _CANONICAL_SIGNER = signer


__all__ = [
    "ExecutionCapability",
    "CapabilitySigner",
    "ExecutionCapabilityError",
    "MissingExecutionCapabilityError",
    "InvalidExecutionCapabilityError",
    "ExpiredExecutionCapabilityError",
    "get_capability_signer",
    "reset_capability_signer",
]


