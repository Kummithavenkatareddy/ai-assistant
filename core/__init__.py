"""
Core module for Sam architecture.
core/__init__.py
"""

from core.context_assembler import ContextAssembler, _scope_element_id
from core.prompt_builder import PromptBuilder
from core.agent_harness import (
    AgentHarness,
    FailureClassification,
    HarnessStepDecision,
    VerificationResult,
    WaitCondition,
    CancellationToken,
    HarnessStepResult,
    HarnessTaskResult,
    classify_failure,
)
from contracts.context import (
    GoalContext,
    TaskStateContext,
    ConversationContext,
    ObservationContext,
    RelevantMemoryContext,
    UserPreferenceContext,
    ToolCapabilityContext,
    ConstraintContext,
    RecoveryContext,
    DecisionContext,
    DecisionOutput,
)

__all__ = [
    "ContextAssembler",
    "_scope_element_id",
    "PromptBuilder",
    "AgentHarness",
    "FailureClassification",
    "HarnessStepDecision",
    "VerificationResult",
    "WaitCondition",
    "CancellationToken",
    "HarnessStepResult",
    "HarnessTaskResult",
    "classify_failure",
    "GoalContext",
    "TaskStateContext",
    "ConversationContext",
    "ObservationContext",
    "RelevantMemoryContext",
    "UserPreferenceContext",
    "ToolCapabilityContext",
    "ConstraintContext",
    "RecoveryContext",
    "DecisionContext",
    "DecisionOutput",
]
