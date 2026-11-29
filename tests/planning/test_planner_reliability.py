"""
Planner Agent Reliability, Timeout, Cancellation, and Gateway Adapter Tests.
Verifies:
1. Provider timeout handling.
2. Cancellation token propagation and clean aborts.
3. Gateway cooldown enforcement and fast-fail.
4. Provider error handling and graceful fallback to heuristic decomposition.
5. High-concurrency planning without state contamination.
6. Error sanitization for sensitive credentials or file paths.
7. Graceful replanning recovery and error containment.
"""

import asyncio
import pytest
from typing import Dict, Any, Optional
from unittest.mock import MagicMock, patch

from contracts.agents.planning import PlanProposalContract, StepPlanContract
from core.cancellation.token import CancellationToken, CancellationError
from orchestration.planning.planner import Planner
from contracts.planner import PlannerOutput
from orchestration.planning.validator import PlanValidator
from interaction.sessions.context import SessionContext, TurnContext
from agents.planner_agent import PydanticAIPlannerAgent, PlannerContext
from execution.tools.registry import ToolRegistry
from pydantic_ai.models.test import TestModel
from providers.llm.pydantic_ai_adapter import SamGatewayModel, sanitize_planner_error


@pytest.mark.asyncio
async def test_planner_timeout_handling():
    """Verify PlannerAgent cancels and raises TimeoutError when execution exceeds timeout limit."""
    async def delayed_inference(*args, **kwargs):
        await asyncio.sleep(0.5)
        return None

    slow_model = SamGatewayModel(mock_inference=delayed_inference)
    agent = PydanticAIPlannerAgent(model=slow_model)

    ctx = PlannerContext(
        task_id="task_timeout_test",
        goal="Do something that times out",
        timeout=0.05,
    )

    with pytest.raises(TimeoutError) as exc:
        await agent.plan(ctx, timeout=0.05)
    assert "timed out after" in str(exc.value)


@pytest.mark.asyncio
async def test_planner_cancellation_handling():
    """Verify planning aborts promptly when CancellationToken is triggered."""
    token = CancellationToken()
    agent = PydanticAIPlannerAgent(model=TestModel())

    ctx = PlannerContext(
        task_id="task_cancel_test",
        goal="Do something that gets cancelled",
    )

    # Cancel before running
    token.cancel()

    with pytest.raises(CancellationError):
        await agent.plan(ctx, cancellation_token=token)


def test_gateway_model_enforces_provider_cooldown():
    """Verify SamGatewayModel fast-fails when the requested provider is under cooldown."""
    with patch("providers.llm.pydantic_ai_adapter.is_provider_available", return_value=False):
        model = SamGatewayModel(model_name="gemini-flash")
        agent = PydanticAIPlannerAgent(model=model)

        ctx = PlannerContext(
            task_id="task_cooldown_test",
            goal="Plan during provider cooldown",
        )

        with pytest.raises(RuntimeError) as exc:
            agent.plan_sync(ctx)
        assert "currently in cooldown" in str(exc.value)


def test_planner_heuristic_fallback_on_model_outage():
    """Verify Planner.plan() gracefully falls back to deterministic heuristic planner when model fails."""
    # Create failing model
    def failing_inference(*args, **kwargs):
        raise RuntimeError("Remote LLM service unavailable 503")

    failing_model = SamGatewayModel(mock_inference=failing_inference)
    failing_agent = PydanticAIPlannerAgent(model=failing_model)

    planner = Planner(planner_agent=failing_agent)

    session_ctx = SessionContext(session_id="session_fallback_01")
    turn_ctx = TurnContext(turn_id="turn_fallback_01", user_input="open browser and then open code")

    # The goal contains recognizable compound actions for heuristic decomposition
    output = planner.plan(
        session_context=session_ctx,
        turn=turn_ctx,
        goal="open browser and then open code",
    )

    assert isinstance(output, PlannerOutput)
    assert output.goal == "open browser and then open code"
    assert len(output.tasks) == 2
    # The heuristic plan should successfully provide fallback steps
    assert output.tasks[0].goal == "open browser"
    assert output.tasks[1].goal == "open code"
    assert "task_step_1" in output.tasks[1].dependencies


@pytest.mark.asyncio
async def test_concurrent_planning_isolation():
    """Verify multiple concurrent planning operations do not leak state or collide."""
    agent = PydanticAIPlannerAgent(model=TestModel())

    async def plan_task(task_index: int):
        ctx = PlannerContext(
            task_id=f"concurrent_task_{task_index}",
            session_id=f"session_{task_index}",
            goal=f"Unique Goal for worker {task_index}",
        )
        proposal = await agent.plan(ctx)
        assert proposal.task_id == f"concurrent_task_{task_index}"
        assert proposal.session_id == f"session_{task_index}"
        assert proposal.is_executed is False
        return proposal

    # Launch 10 concurrent planning requests
    tasks = [plan_task(i) for i in range(10)]
    results = await asyncio.gather(*tasks)

    assert len(results) == 10
    # Verify all returned unique task_ids
    returned_task_ids = {r.task_id for r in results}
    assert len(returned_task_ids) == 10


def test_error_message_sanitization():
    """Verify sensitive filesystem paths, bearer tokens, and internal keys are sanitized."""
    raw_error = "Failed to connect: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.xyz at /home/user/.secrets/key.json"
    sanitized = sanitize_planner_error(raw_error)
    assert "Bearer" not in sanitized
    assert "eyJ" not in sanitized
    assert "/home/user/.secrets" not in sanitized
    assert "[REDACTED_AUTH_TOKEN]" in sanitized
    assert "[REDACTED_PATH]" in sanitized


def test_replan_graceful_containment_on_failure():
    """Verify Planner.replan() safely returns None without throwing on model failure."""
    def failing_inference(*args, **kwargs):
        raise RuntimeError("Replanning catastrophic model error")

    failing_model = SamGatewayModel(mock_inference=failing_inference)
    failing_agent = PydanticAIPlannerAgent(model=failing_model)
    planner = Planner(planner_agent=failing_agent)

    session_ctx = SessionContext(session_id="session_replan_01")
    turn_ctx = TurnContext(turn_id="turn_replan_01", user_input="open spotify")

    result = planner.replan(
        session_context=session_ctx,
        turn=turn_ctx,
        failed_task_id="task_fail_1",
        error="App not installed",
    )

    # Must safely contain the error and return None
    assert result is None
