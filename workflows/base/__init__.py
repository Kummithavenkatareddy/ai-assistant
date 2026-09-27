"""
Workflows Base Package for Sam V2.
Canonical workflow base models, compiler, and state machine foundation.
Consolidated during Phase E8.
"""

from workflows.base.state_machine import (
    InvalidWorkflowTransitionError,
    WorkflowType,
    WorkflowOutcomeStatus,
    WorkflowOutcome,
    BaseWorkflowStateMachine,
)
from workflows.base.compiler import (
    WorkflowCompilationStatus,
    DataBinding,
    CompiledStep,
    CompiledWorkflow,
    WorkflowCompiler,
)

__all__ = [
    "InvalidWorkflowTransitionError",
    "WorkflowType",
    "WorkflowOutcomeStatus",
    "WorkflowOutcome",
    "BaseWorkflowStateMachine",
    "WorkflowCompilationStatus",
    "DataBinding",
    "CompiledStep",
    "CompiledWorkflow",
    "WorkflowCompiler",
]
