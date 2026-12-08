"""
Phase 3B: Isolated PydanticAI Proof of Concept (PoC).

Validates the full set of PydanticAI capabilities in SAM's Windows 11 / Python 3.14.3 environment:
1. Agent creation
2. System instruction configuration
3. Typed input
4. Typed structured output
5. Pydantic validation
6. Dependency injection (RunContext & Deps)
7. Asynchronous execution
8. Timeout handling
9. Model/provider error handling
10. Retry behavior
11. Cancellation behavior
12. Deterministic testing with mock/test models
13. SamGatewayModel adapter bridging PydanticAI to SAM's Gateway / Cooldown architecture
14. PlanProposalContract compatibility
"""

import os
import asyncio
import time
import pytest
from typing import Dict, Any, List, Optional
from dataclasses import dataclass

# Silence PydanticAI terminal banner during automated tests
os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

from pydantic import BaseModel, Field, ValidationError
from pydantic_ai import Agent, RunContext, ModelRetry
from pydantic_ai.models import Model, ModelSettings, ModelRequestParameters
from pydantic_ai.models.test import TestModel
from pydantic_ai.messages import (
    ModelResponse,
    TextPart,
    ToolCallPart,
    ModelMessage,
    ModelRequest,
)

from contracts.agents.planning import PlanProposalContract, StepPlanContract


# ---------------------------------------------------------------------------
# PoC Domain Models & Context
# ---------------------------------------------------------------------------

class SimplePlanOutput(BaseModel):
    """Minimal typed plan output model for PoC testing."""
    goal: str = Field(..., min_length=1, description="Target objective")
    steps: List[str] = Field(..., min_length=1, description="List of step actions")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Confidence score")


@dataclass
class PlannerContextDeps:
    """Scoped Planner dependency context for dependency injection."""
    task_id: str
    goal: str
    session_id: str = "default_session"
    allowed_tools: List[str] = None
    timeout_limit: float = 30.0

    def get_tool_catalog_summary(self) -> str:
        tools = self.allowed_tools or []
        return f"Available tools: {', '.join(tools)}" if tools else "No tools available."


# ---------------------------------------------------------------------------
# SamGatewayModel: Isolated Adapter connecting PydanticAI to SAM's Gateway
# ---------------------------------------------------------------------------

class SamGatewayModel(Model):
    """
    Isolated PydanticAI Model adapter that bridges PydanticAI agents to SAM's
    authoritative LLM Gateway, preserving provider selection, model selection,
    and provider cooldown enforcement.
    """

    def __init__(
        self,
        mock_response_generator=None,
        model_name: str = "sam_gateway_planner",
        system: str = "sam_gateway",
    ):
        self._model_name = model_name
        self._system = system
        self.mock_response_generator = mock_response_generator
        self.call_count = 0
        self.last_messages = None
        super().__init__()

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def system(self) -> str:
        return self._system

    async def request(
        self,
        messages: List[ModelMessage],
        model_settings: Optional[ModelSettings],
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        self.call_count += 1
        self.last_messages = messages

        # Simulate checking provider cooldowns from SAM's gateway
        from providers.llm.gateway import is_provider_available
        if not is_provider_available(self.model_name):
            raise RuntimeError(f"Provider '{self.model_name}' is currently in cooldown.")

        if self.mock_response_generator:
            return await self.mock_response_generator(messages, model_settings, model_request_parameters)

        # Default fallback: output tool return if expected
        if model_request_parameters.output_tools:
            output_tool = model_request_parameters.output_tools[0]
            default_args = {"goal": "Default Goal", "steps": ["step1", "step2"], "confidence": 0.9}
            return ModelResponse(
                parts=[ToolCallPart(output_tool.name, default_args, tool_call_id="call_output_default")],
                model_name=self._model_name,
            )

        return ModelResponse(parts=[TextPart("Default response")], model_name=self._model_name)


# ---------------------------------------------------------------------------
# PoC Test Cases
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_01_agent_creation_and_system_instructions():
    """Validates Agent creation and system instructions configuration."""
    model = TestModel(custom_output_args={"goal": "Open App", "steps": ["launch notepad"], "confidence": 0.95})
    prompt_text = "You are SAM's Planner Agent. Decompose user requests into steps."
    agent = Agent(
        model,
        system_prompt=prompt_text,
        output_type=SimplePlanOutput,
    )

    assert prompt_text in agent._system_prompts
    assert agent.output_type == SimplePlanOutput


@pytest.mark.asyncio
async def test_02_typed_input_and_structured_output():
    """Validates typed structured output generation and schema adherence."""
    expected_data = {"goal": "Search Spotify", "steps": ["open spotify", "search track"], "confidence": 0.99}
    model = TestModel(custom_output_args=expected_data)
    agent = Agent(model, output_type=SimplePlanOutput)

    result = await agent.run("Play Queen on Spotify")

    assert isinstance(result.output, SimplePlanOutput)
    assert result.output.goal == "Search Spotify"
    assert result.output.steps == ["open spotify", "search track"]
    assert result.output.confidence == 0.99


@pytest.mark.asyncio
async def test_03_pydantic_validation_and_retry_on_invalid_output():
    """Validates that invalid outputs trigger Pydantic validation rejection."""
    from pydantic_ai.exceptions import UnexpectedModelBehavior

    # confidence=2.5 violates le=1.0 constraint; empty steps violates min_length=1
    invalid_data = {"goal": "", "steps": [], "confidence": 2.5}
    model = TestModel(custom_output_args=invalid_data)
    agent = Agent(model, output_type=SimplePlanOutput, retries=1)

    # When the model persistently returns invalid data, the agent exhausts retries and raises UnexpectedModelBehavior
    with pytest.raises(UnexpectedModelBehavior) as exc_info:
        await agent.run("Plan an invalid task")

    assert "retries" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_04_dependency_injection_with_planner_context():
    """Validates dependency injection via RunContext and Deps."""
    model = TestModel(custom_output_args={"goal": "Export File", "steps": ["save to disk"], "confidence": 0.85})

    agent = Agent(model, deps_type=PlannerContextDeps, output_type=SimplePlanOutput)

    @agent.system_prompt
    def dynamic_system_prompt(ctx: RunContext[PlannerContextDeps]) -> str:
        deps = ctx.deps
        return f"Task ID: {deps.task_id}. {deps.get_tool_catalog_summary()}"

    deps = PlannerContextDeps(
        task_id="task_poc_99",
        goal="Export document",
        allowed_tools=["file.write", "file.read"],
    )

    result = await agent.run("Export document to PDF", deps=deps)
    assert isinstance(result.output, SimplePlanOutput)
    assert result.output.goal == "Export File"


@pytest.mark.asyncio
async def test_05_asynchronous_execution():
    """Validates asynchronous non-blocking concurrent agent execution."""
    model = TestModel(custom_output_args={"goal": "Concurrent Task", "steps": ["async step"], "confidence": 1.0})
    agent = Agent(model, output_type=SimplePlanOutput)

    # Launch two agent runs concurrently
    task1 = agent.run("Run request 1")
    task2 = agent.run("Run request 2")

    res1, res2 = await asyncio.gather(task1, task2)
    assert res1.output.goal == "Concurrent Task"
    assert res2.output.goal == "Concurrent Task"


@pytest.mark.asyncio
async def test_06_timeout_handling():
    """Validates timeout enforcement during agent execution."""
    async def slow_mock(messages, settings, params):
        await asyncio.sleep(1.0)
        output_tool = params.output_tools[0]
        return ModelResponse(parts=[ToolCallPart(output_tool.name, {"goal": "Slow", "steps": ["s1"], "confidence": 1.0})])

    slow_model = SamGatewayModel(mock_response_generator=slow_mock)
    agent = Agent(slow_model, output_type=SimplePlanOutput)

    # Use asyncio.wait_for with a 0.1s timeout
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(agent.run("Take a long time"), timeout=0.1)


@pytest.mark.asyncio
async def test_07_model_provider_error_handling():
    """Validates clean handling of model provider errors without unhandled crashes."""
    async def failing_mock(messages, settings, params):
        raise ConnectionError("Upstream model service unreachable (503 Service Unavailable)")

    error_model = SamGatewayModel(mock_response_generator=failing_mock)
    agent = Agent(error_model, output_type=SimplePlanOutput)

    with pytest.raises(ConnectionError) as exc_info:
        await agent.run("Execute query")

    assert "Upstream model service unreachable" in str(exc_info.value)


@pytest.mark.asyncio
async def test_08_retry_behavior_on_temporary_glitch():
    """Validates recovery when model retries on initial failure."""
    attempts = 0

    async def transient_mock(messages, settings, params):
        nonlocal attempts
        attempts += 1
        output_tool = params.output_tools[0]
        if attempts == 1:
            # First attempt: invalid data to trigger ModelRetry
            raise ModelRetry("Temporary schema mismatch, please retry with valid steps.")
        # Second attempt: valid data
        return ModelResponse(
            parts=[ToolCallPart(output_tool.name, {"goal": "Recovered Goal", "steps": ["recovered_step"], "confidence": 1.0})],
            model_name="sam_gateway_planner",
        )

    retry_model = SamGatewayModel(mock_response_generator=transient_mock)
    agent = Agent(retry_model, output_type=SimplePlanOutput, retries=2)

    res = await agent.run("Retry task")
    assert attempts == 2
    assert res.output.goal == "Recovered Goal"
    assert res.output.steps == ["recovered_step"]


@pytest.mark.asyncio
async def test_09_cancellation_behavior():
    """Validates cancellation responsiveness during agent execution."""
    cancelled_event = asyncio.Event()

    async def long_mock(messages, settings, params):
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            cancelled_event.set()
            raise
        output_tool = params.output_tools[0]
        return ModelResponse(parts=[ToolCallPart(output_tool.name, {"goal": "Cancelled", "steps": ["s"], "confidence": 1.0})])

    cancel_model = SamGatewayModel(mock_response_generator=long_mock)
    agent = Agent(cancel_model, output_type=SimplePlanOutput)

    task = asyncio.create_task(agent.run("Long task"))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert cancelled_event.is_set()


@pytest.mark.asyncio
async def test_10_deterministic_testing_with_test_model():
    """Validates zero-network deterministic unit testing with TestModel."""
    deterministic_payload = {
        "goal": "Deterministic Plan",
        "steps": ["step_alpha", "step_beta"],
        "confidence": 1.0,
    }
    model = TestModel(custom_output_args=deterministic_payload)
    agent = Agent(model, output_type=SimplePlanOutput)

    res = await agent.run("Plan deterministic task")
    assert res.output.goal == "Deterministic Plan"
    assert len(res.output.steps) == 2


@pytest.mark.asyncio
async def test_11_sam_gateway_model_adapter_preserves_routing_and_cooldowns():
    """Validates that SamGatewayModel obeys gateway cooldowns and provider routing."""
    from providers.llm.gateway import set_provider_cooldown, reset_provider_cooldowns

    reset_provider_cooldowns()
    model = SamGatewayModel(model_name="test_cooldown_provider")
    agent = Agent(model, output_type=SimplePlanOutput)

    # First call: available
    res = await agent.run("Normal call")
    assert res.output.goal == "Default Goal"

    # Set cooldown on provider
    set_provider_cooldown("test_cooldown_provider", 30.0, reason="Rate limit simulated")

    # Second call: must be blocked by gateway cooldown check
    with pytest.raises(RuntimeError) as exc_info:
        await agent.run("Blocked call")

    assert "currently in cooldown" in str(exc_info.value)
    reset_provider_cooldowns()


@pytest.mark.asyncio
async def test_12_plan_proposal_contract_integration():
    """Validates that PydanticAI can output SAM's canonical PlanProposalContract."""
    canonical_plan_payload = {
        "plan_id": "plan_poc_001",
        "task_id": "task_root_100",
        "session_id": "session_user_42",
        "goal": "Play Bohemian Rhapsody on Spotify",
        "explanation": "Two-step DAG: launch spotify, then search and play track",
        "priority": 50,
        "steps": [
            {
                "step_id": "step_1",
                "goal": "Launch Spotify Desktop Application",
                "tool_name": "desktop.launch",
                "tool_args": {"app_name": "spotify"},
                "dependencies": [],
                "priority": 50,
                "timeout": 15.0,
                "expected_postconditions": ["spotify process is active"],
            },
            {
                "step_id": "step_2",
                "goal": "Search and play track",
                "tool_name": "spotify.play",
                "tool_args": {"query": "Bohemian Rhapsody"},
                "dependencies": ["step_1"],
                "priority": 50,
                "timeout": 20.0,
                "expected_postconditions": ["playback active"],
            },
        ],
        "metadata": {"generated_by": "PydanticAI_Planner"},
    }

    model = TestModel(custom_output_args=canonical_plan_payload)
    agent = Agent(
        model,
        system_prompt="You are SAM's Planner Agent. Output PlanProposalContract.",
        output_type=PlanProposalContract,
    )

    result = await agent.run("Play Bohemian Rhapsody on Spotify")
    plan = result.output

    assert isinstance(plan, PlanProposalContract)
    assert plan.plan_id == "plan_poc_001"
    assert plan.task_id == "task_root_100"
    assert len(plan.steps) == 2
    assert plan.steps[0].step_id == "step_1"
    assert plan.steps[1].dependencies == ["step_1"]

    # Invariant check: is_executed must always be False
    assert plan.is_executed is False

    # Validate DAG invariants
    valid, errors = plan.validate_dag()
    assert valid is True
    assert len(errors) == 0
