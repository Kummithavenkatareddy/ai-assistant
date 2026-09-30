"""
Contracts package for Sam V2.
Canonical, cross-layer, dependency-neutral contracts.
"""

from contracts.action_result import (
    ActionResult,
    ExecutionStatus,
    VerificationStatus,
)
from contracts.execution_identity import (
    ExecutionIdentity,
    generate_session_id,
    generate_turn_id,
    generate_request_id,
    generate_task_id,
    generate_goal_id,
    generate_execution_id,
    generate_correlation_id,
    generate_idempotency_key,
    is_valid_task_id,
)
from contracts.schemas import (
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
    ToolParameter,
    ToolSchema,
)
from contracts.tool import BaseTool
from contracts.task_graph import (
    Goal,
    TaskGraphContract,
    TaskNode,
    TaskDependency,
    TaskInput,
    TaskResult,
    TaskArtifact,
    TaskResourceRequirement,
    TaskCondition,
    TaskStatus,
    TaskPriority,
    WorkflowType,
    PendingInteraction,
    AgentAssignment,
    ExecutionMetadata,
    VerificationResult,
)
from contracts.browser import (
    BrowserActionType,
    SemanticElement,
    SemanticDOM,
    BrowserAction,
    BrowserActionResult,
    BrowserTaskState,
    BrowserTaskResult,
)

__all__ = [
    # Action result
    "ActionResult",
    "ExecutionStatus",
    "VerificationStatus",
    # Execution identity
    "ExecutionIdentity",
    "generate_session_id",
    "generate_turn_id",
    "generate_request_id",
    "generate_task_id",
    "generate_goal_id",
    "generate_execution_id",
    "generate_correlation_id",
    "generate_idempotency_key",
    "is_valid_task_id",
    # Tool schemas & metadata
    "PermissionLevel",
    "IdempotencyMode",
    "RetryPolicy",
    "ToolParameter",
    "ToolSchema",
    # Tool interface
    "BaseTool",
    # TaskGraph contracts
    "Goal",
    "TaskGraphContract",
    "TaskNode",
    "TaskDependency",
    "TaskInput",
    "TaskResult",
    "TaskArtifact",
    "TaskResourceRequirement",
    "TaskCondition",
    "TaskStatus",
    "TaskPriority",
    "WorkflowType",
    "PendingInteraction",
    "AgentAssignment",
    "ExecutionMetadata",
    "VerificationResult",
    # Browser contracts
    "BrowserActionType",
    "SemanticElement",
    "SemanticDOM",
    "BrowserAction",
    "BrowserActionResult",
    "BrowserTaskState",
    "BrowserTaskResult",
]
