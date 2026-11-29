"""
Abstract interface definitions for Sam V2 Model Resource Manager and Providers.
"""

from abc import ABC, abstractmethod
from typing import Optional, List, Dict, Any, Union
from providers.resource_manager.requests import ModelRequest, ModelLease, ModelRole, ModelKind
from providers.resource_manager.results import ModelResult


class IModelProvider(ABC):
    """
    Contract for concrete underlying model providers (Local OpenVINO, Cloud, Mocks).
    """

    @abstractmethod
    def execute(self, request: ModelRequest) -> ModelResult:
        """Executes model inference and returns structured ModelResult."""
        pass

    @abstractmethod
    def is_available(self) -> bool:
        """Returns True if the underlying model is loaded and ready for inference."""
        pass

    @abstractmethod
    def get_model_identifier(self) -> str:
        """Returns the canonical model identifier string (e.g. 'Qwen3-1.7B-int4-ov')."""
        pass

    @abstractmethod
    def is_resident(self) -> bool:
        """Returns True if the model remains resident in memory across requests."""
        pass


class IModelResourceManager(ABC):
    """
    Canonical contract for model resource arbitration in Sam V2.
    
    Arbitrates inference capacity across Fast Local (1.7B), Heavy Local (7B VL), and Cloud tiers.
    Prevents VRAM/compute exhaustion, enforces deterministic priority queuing, and provides
    cooperative cancellation and timeout semantics.
    """

    def execute_request(self, request: ModelRequest) -> ModelResult:
        """
        Submits and arbitrates a model inference request through priority queueing.
        Blocks calling thread until execution completes or times out / is cancelled.
        """
        raise NotImplementedError("Subclasses must implement execute_request")

    @abstractmethod
    def acquire_lease(
        self,
        request: ModelRequest,
        timeout: Optional[float] = None
    ) -> Optional[ModelLease]:
        """
        Request an inference execution lease for a specific model tier.
        Blocks until lease is granted or timeout expires.
        Returns None if timeout or cancelled.
        """
        pass

    @abstractmethod
    def release_lease(self, lease: ModelLease) -> None:
        """
        Release an active inference lease, allowing waiting requests to acquire capacity.
        """
        pass

    @abstractmethod
    def cancel_request(self, request_id: str, reason: str = "Request cancelled") -> bool:
        """
        Cancel a queued or in-progress model request.
        """
        pass

    @abstractmethod
    def inspect_queue(self, role_or_kind: Optional[Union[ModelRole, ModelKind, str]] = None) -> List[ModelRequest]:
        """
        Inspect currently queued model requests, optionally filtered by tier.
        """
        pass

    @abstractmethod
    def inspect_active_leases(self, role_or_kind: Optional[Union[ModelRole, ModelKind, str]] = None) -> List[ModelLease]:
        """
        Inspect currently active leases, optionally filtered by tier.
        """
        pass

    def get_status(self) -> Dict[str, Any]:
        """
        Returns telemetry and status of all model roles, active leases, and queues.
        """
        return {}
