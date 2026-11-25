"""
Agent Interfaces, Contracts, and Protocol Envelopes for Sam V2 Multi-Agent Architecture.
contracts/agents/__init__.py

Preserves 100% backward compatibility with legacy ABC interfaces (ICoordinator, IPlanner,
IExecutionAgent, IVerifier) while exposing strongly-typed, versioned contract models for:
- Shared Message Envelope (base.py)
- Main Agent Intent (intent.py)
- Planner Proposals & DAG validation (planning.py)
- Executor Requests & Reports (execution.py)
- Verifier Requests & Reports (verification.py)
- Orchestrator Messages & Final Task Result (orchestration.py)
"""

from contracts.agents.coordinator import ICoordinator
from contracts.agents.planner import IPlanner
from contracts.agents.executor import IExecutionAgent
from contracts.agents.verifier import IVerifier

from contracts.agents.base import (
    SUPPORTED_CONTRACT_VERSIONS,
    DEFAULT_CONTRACT_VERSION,
    FORBIDDEN_SENSITIVE_KEYS,
    UnsupportedContractVersionError,
    SensitivePayloadError,
    AgentRole,
    utc_now_iso,
    is_valid_utc_iso,
    AgentMessageEnvelope,
)

from contracts.agents.intent import (
    IntentType,
    INTENT_TO_INTERACTION_TYPE_MAP,
    INTERACTION_TO_INTENT_TYPE_MAP,
    IntentDecisionContract,
)

from contracts.agents.planning import (
    StepPlanContract,
    PlanProposalContract,
)

from contracts.agents.execution import (
    ExecutionOutcome,
    StepExecutionRequest,
    StepExecutionReport,
)

from contracts.agents.verification import (
    VerificationOutcome,
    OUTCOME_TO_STATUS_MAP,
    STATUS_TO_OUTCOME_MAP,
    VerificationRequest,
    VerificationReport,
)

from contracts.agents.orchestration import (
    OrchestratorMessageType,
    FinalTaskOutcome,
    OUTCOME_TO_TASK_STATE_MAP,
    FinalTaskResult,
    OrchestrationRequest,
    OrchestrationResponse,
)

__all__ = [
    # Legacy ABC Interfaces (preserved for 100% backward compatibility)
    "ICoordinator",
    "IPlanner",
    "IExecutionAgent",
    "IVerifier",
    # Envelope & Foundations
    "SUPPORTED_CONTRACT_VERSIONS",
    "DEFAULT_CONTRACT_VERSION",
    "FORBIDDEN_SENSITIVE_KEYS",
    "UnsupportedContractVersionError",
    "SensitivePayloadError",
    "AgentRole",
    "utc_now_iso",
    "is_valid_utc_iso",
    "AgentMessageEnvelope",
    # Main Agent Intent
    "IntentType",
    "INTENT_TO_INTERACTION_TYPE_MAP",
    "INTERACTION_TO_INTENT_TYPE_MAP",
    "IntentDecisionContract",
    # Planner Proposals
    "StepPlanContract",
    "PlanProposalContract",
    # Executor Contracts
    "ExecutionOutcome",
    "StepExecutionRequest",
    "StepExecutionReport",
    # Verifier Contracts
    "VerificationOutcome",
    "OUTCOME_TO_STATUS_MAP",
    "STATUS_TO_OUTCOME_MAP",
    "VerificationRequest",
    "VerificationReport",
    # Orchestrator & Final Result
    "OrchestratorMessageType",
    "FinalTaskOutcome",
    "OUTCOME_TO_TASK_STATE_MAP",
    "FinalTaskResult",
    "OrchestrationRequest",
    "OrchestrationResponse",
]
