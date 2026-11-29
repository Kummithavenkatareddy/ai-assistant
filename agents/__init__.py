"""
Canonical General-Purpose Agents Package for Sam V2.

Exposes the four authoritative general-purpose agent roles:
1. MainAgent — intent understanding & interaction classification
2. PlannerAgent (PydanticAIPlannerAgent) — structured DAG plan proposals
3. ExecutionAgent (PydanticAIExecutionAgent) — trusted step tool execution
4. VerifierAgent — independent read-only outcome verification
"""

from agents._concurrency import (
    AgentCapacityExceededError,
    BoundedAgentCallRunner,
    get_agent_call_runner,
    set_agent_call_runner,
    reset_agent_call_runner,
)
from agents.execution_agent import (
    ExecutionAgent,
    PydanticAIExecutionAgent,
    ExecutorContext,
    ToolSelectionProposal,
    get_execution_agent,
    set_execution_agent,
)
from agents.verifier_agent import (
    VerifierAgent,
    LLMVerificationAssessment,
    VERIFIER_SYSTEM_PROMPT,
    get_verifier_agent,
    set_verifier_agent,
)
from agents.planner_agent import (
    PlannerAgent,
    PydanticAIPlannerAgent,
    PlannerContext,
    get_planner_agent,
    set_planner_agent,
    reset_planner_agent,
)
from agents.main_agent import (
    MainAgent,
    PydanticAIMainAgent,
    MainAgentContext,
    get_main_agent,
    set_main_agent,
)

__all__ = [
    "AgentCapacityExceededError",
    "BoundedAgentCallRunner",
    "get_agent_call_runner",
    "set_agent_call_runner",
    "reset_agent_call_runner",
    "ExecutionAgent",
    "PydanticAIExecutionAgent",
    "ExecutorContext",
    "ToolSelectionProposal",
    "get_execution_agent",
    "set_execution_agent",
    "VerifierAgent",
    "LLMVerificationAssessment",
    "VERIFIER_SYSTEM_PROMPT",
    "get_verifier_agent",
    "set_verifier_agent",
    "PlannerAgent",
    "PydanticAIPlannerAgent",
    "PlannerContext",
    "get_planner_agent",
    "set_planner_agent",
    "reset_planner_agent",
    "MainAgent",
    "PydanticAIMainAgent",
    "MainAgentContext",
    "get_main_agent",
    "set_main_agent",
]
