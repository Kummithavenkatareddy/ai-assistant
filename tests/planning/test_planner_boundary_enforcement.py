"""
Planner Agent Safe Execution Boundary Enforcement Tests.
Verifies non-negotiable architectural invariants:
1. Planner produces proposals only; it NEVER executes tools.
2. is_executed is strictly False and immutable.
3. Planner cannot directly mutate task state or task graphs.
4. Planner cannot claim resource locks or capabilities.
5. Planner cannot bypass PlanValidator or dispatch its own plans.
"""

import pytest
from typing import Dict, Any, Optional

from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.schemas import PermissionLevel, ToolSchema, ToolParameter
from execution.tools.base import BaseTool
from orchestration.planning.planner import Planner
from orchestration.planning.validator import PlanValidator, PlanValidationError
from interaction.sessions.context import SessionContext, TurnContext
from agents.planner_agent import PydanticAIPlannerAgent, PlannerContext
from execution.tools.registry import ToolRegistry
from pydantic_ai.models.test import TestModel


class DummyExecutionTool(BaseTool):
    def __init__(self):
        super().__init__(
            name="test_tool",
            description="Tool to verify planner cannot execute it",
            input_schema=ToolSchema(
                name="test_tool",
                description="test",
                parameters={"arg": ToolParameter(name="arg", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )
        self.execution_count = 0

    def _do_execute(self, arguments: Dict[str, Any], context=None, cancellation_token=None):
        self.execution_count += 1
        return {"status": "executed"}


def test_planner_has_no_tool_execution_methods():
    """Verify Planner and PydanticAIPlannerAgent do not have tool execution methods."""
    agent = PydanticAIPlannerAgent(model=TestModel())
    assert not hasattr(agent, "execute")
    assert not hasattr(agent, "execute_tool")
    assert not hasattr(agent, "run_tool")
    assert not hasattr(agent, "call_tool")

    planner = Planner(planner_agent=agent)
    assert not hasattr(planner, "execute")
    assert not hasattr(planner, "execute_tool")
    assert not hasattr(planner, "run_tool")


@pytest.mark.asyncio
async def test_planner_does_not_execute_registered_tools():
    """Verify planning process never invokes Tool._do_execute or tool execution pathways."""
    tool = DummyExecutionTool()
    registry = ToolRegistry()
    registry.register(tool)

    agent = PydanticAIPlannerAgent(
        model=TestModel(),
        tool_registry=registry,
    )

    ctx = PlannerContext(
        task_id="task_boundary_01",
        session_id="session_test",
        goal="Run the dummy tool",
    )

    # Run planning
    proposal = await agent.plan(ctx)

    assert isinstance(proposal, PlanProposalContract)
    # The dummy tool must NEVER have been executed
    assert tool.execution_count == 0


def test_proposal_is_executed_is_strictly_false_and_immutable():
    """Verify is_executed invariant: it is always False and cannot be set to True."""
    proposal = PlanProposalContract(
        plan_id="plan_test_01",
        task_id="task_01",
        session_id="session_01",
        goal="Test proposal",
        steps=[
            StepPlanContract(
                step_id="step_1",
                goal="Step 1",
                tool_name="test_tool",
                tool_args={"arg": "val"},
            )
        ],
    )

    assert proposal.is_executed is False

    # Attempting to mutate is_executed must raise AttributeError
    with pytest.raises(AttributeError):
        proposal.is_executed = True


def test_planner_cannot_directly_mutate_task_state():
    """Verify PlanProposalContract lacks any task state mutation methods."""
    proposal = PlanProposalContract(
        task_id="task_02",
        goal="Test mutation",
    )

    assert not hasattr(proposal, "transition_to")
    assert not hasattr(proposal, "set_status")
    assert not hasattr(proposal, "mark_completed")
    assert not hasattr(proposal, "mark_failed")
    assert not hasattr(proposal, "execute_all")


def test_planner_resource_declarations_are_non_locking():
    """Verify resource requirements in steps are passive strings, not lock handles."""
    step = StepPlanContract(
        step_id="step_res_1",
        goal="Use resource",
        resources=["gpu_memory", "exclusive_audio"],
    )
    assert isinstance(step.resources, list)
    assert step.resources == ["gpu_memory", "exclusive_audio"]
    # Verify no lock acquiring or releasing handles exist
    assert not hasattr(step, "acquire_lock")
    assert not hasattr(step, "release_lock")


def test_plan_validator_enforces_complexity_limit():
    """Verify PlanValidator enforces MAX_PLAN_TASKS complexity boundary (50)."""
    validator = PlanValidator()

    # Create 51 steps
    steps = [
        StepPlanContract(
            step_id=f"step_{i}",
            goal=f"Step {i}",
            tool_name="tool_generic",
        )
        for i in range(51)
    ]

    proposal = PlanProposalContract(
        task_id="task_overflow",
        goal="Too many steps",
        steps=steps,
    )

    with pytest.raises(PlanValidationError) as exc:
        validator.validate(proposal)
    assert "exceeds maximum allowed task complexity" in str(exc.value)


def test_plan_validator_rejects_unknown_tool_when_registry_provided():
    """Verify PlanValidator rejects tools not found in ToolRegistry."""
    registry = ToolRegistry()
    registry.register(DummyExecutionTool())  # registers "test_tool"
    validator = PlanValidator(tool_registry=registry)

    proposal = PlanProposalContract(
        task_id="task_unknown_tool",
        goal="Use bad tool",
        steps=[
            StepPlanContract(
                step_id="step_1",
                goal="Invoke missing tool",
                tool_name="non_existent_tool_xyz",
            )
        ],
    )

    with pytest.raises(PlanValidationError) as exc:
        validator.validate(proposal)
    assert "references unknown tool" in str(exc.value)


def test_plan_validator_rejects_negative_or_extreme_timeout():
    """Verify StepPlanContract enforces timeout validation >= 1.0s."""
    with pytest.raises(Exception):
        StepPlanContract(
            step_id="step_bad_timeout",
            goal="Bad timeout",
            timeout=0.0,
        )

    with pytest.raises(Exception):
        StepPlanContract(
            step_id="step_negative_timeout",
            goal="Negative timeout",
            timeout=-10.0,
        )


def test_planner_has_no_dispatch_capability():
    """Verify Planner cannot dispatch plans to execution queues or workers."""
    agent = PydanticAIPlannerAgent(model=TestModel())
    planner = Planner(planner_agent=agent)

    assert not hasattr(planner, "dispatch")
    assert not hasattr(planner, "schedule")
    assert not hasattr(planner, "enqueue")
    assert not hasattr(planner, "run_graph")
