"""
Arbitration and Queuing Policies for Model Resource Management in Sam V2.
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, Union
from providers.resource_manager.requests import ModelRole, ModelKind


class PreemptionPolicy(str, Enum):
    """Rules for handling lower-priority inference when high-priority requests arrive."""
    NO_PREEMPTION      = "NO_PREEMPTION"
    COOPERATIVE_CANCEL = "COOPERATIVE_CANCEL"
    PAUSE_AND_RESUME   = "PAUSE_AND_RESUME"


@dataclass
class ModelConcurrencyPolicy:
    """Defines concurrency and queuing limits for a specific ModelRole."""
    model_role: ModelRole = ModelRole.FAST_LOCAL
    max_concurrent_leases: int = 1
    max_queue_depth: int = 32
    default_timeout_seconds: float = 30.0
    preemption_policy: PreemptionPolicy = PreemptionPolicy.NO_PREEMPTION

    # Backward compatibility
    @property
    def model_kind(self) -> ModelKind:
        if self.model_role in (ModelRole.HEAVY_LOCAL, ModelRole.VISION):
            return ModelKind.HEAVY_7B_VL
        if self.model_role == ModelRole.CLOUD:
            return ModelKind.CLOUD_GEMINI
        return ModelKind.FAST_1_7B


@dataclass
class ModelResourcePolicyConfig:
    """System-wide configuration for model arbitration policies."""
    policies: Dict[ModelRole, ModelConcurrencyPolicy] = field(default_factory=lambda: {
        ModelRole.FAST_LOCAL: ModelConcurrencyPolicy(
            model_role=ModelRole.FAST_LOCAL,
            max_concurrent_leases=2,
            max_queue_depth=64,
            default_timeout_seconds=15.0,
            preemption_policy=PreemptionPolicy.NO_PREEMPTION,
        ),
        ModelRole.HEAVY_LOCAL: ModelConcurrencyPolicy(
            model_role=ModelRole.HEAVY_LOCAL,
            max_concurrent_leases=1,
            max_queue_depth=16,
            default_timeout_seconds=60.0,
            preemption_policy=PreemptionPolicy.COOPERATIVE_CANCEL,
        ),
        ModelRole.CLOUD: ModelConcurrencyPolicy(
            model_role=ModelRole.CLOUD,
            max_concurrent_leases=5,
            max_queue_depth=100,
            default_timeout_seconds=45.0,
            preemption_policy=PreemptionPolicy.NO_PREEMPTION,
        ),
    })

    def get_policy(self, role_or_kind: Union[ModelRole, ModelKind, str]) -> ModelConcurrencyPolicy:
        """Retrieves concurrency policy for given ModelRole or ModelKind."""
        canonical_role = ModelRole.normalize(role_or_kind)
        if canonical_role in self.policies:
            return self.policies[canonical_role]
        return ModelConcurrencyPolicy(model_role=canonical_role)
