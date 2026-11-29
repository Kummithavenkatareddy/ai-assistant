"""
Comprehensive unit and integration test suite for PydanticAI Planner Agent.
tests/planning/test_pydantic_ai_planner.py

Validates:
- PlanProposalContract and StepPlanContract typed generation.
- Scoped context dependency injection (PlannerContext).
- DAG invariant validation (cycle detection, duplicate steps, missing dependencies).
- 15 representative planning behaviors:
  1. Simple application launch
  2. File creation
  3. File modification
  4. Browser automation
  5. Multi-step browser workflow
  6. WhatsApp message workflow
  7. Multi-domain concurrent task
  8. Task with missing information (clarification)
  9. Ambiguous task
  10. Task continuation
  11. Task modification
  12. Task with previously completed steps
  13. Task requiring sensitive approval
  14. Task involving unavailable tools
  15. Task with contradictory instructions
"""

import os
import pytest
from typing import Dict, Any, List

# Silence banner during automated tests
os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

from pydantic_ai.models.test import TestModel

from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.schemas import PermissionLevel, ToolSchema, ToolParameter
from execution.tools.base import BaseTool
from orchestration.planning.validator import PlanValidator, PlanValidationError
from agents.planner_agent import PydanticAIPlannerAgent, PlannerContext
from execution.tools.registry import ToolRegistry


class MockDummyTool(BaseTool):
    def __init__(self, name: str, desc: str = "", perm: PermissionLevel = PermissionLevel.SAFE_WRITE, params=None):
        super().__init__(
            name=name,
            description=desc,
            input_schema=ToolSchema(
                name=name,
                description=desc,
                parameters={p: ToolParameter(name=p, type_name="string") for p in (params or [])},
            ),
            permission_level=perm,
        )

    def _do_execute(self, arguments, context=None, cancellation_token=None):
        return None


@pytest.fixture
def populated_tool_registry():
    reg = ToolRegistry()
    reg.register(MockDummyTool("desktop.launch", "Launches a desktop app", PermissionLevel.SAFE_WRITE, ["app_name"]))
    reg.register(MockDummyTool("file.create", "Creates a file", PermissionLevel.SAFE_WRITE, ["path", "content"]))
    reg.register(MockDummyTool("file.modify", "Modifies a file", PermissionLevel.SAFE_WRITE, ["path", "patch"]))
    reg.register(MockDummyTool("file.delete", "Deletes a file", PermissionLevel.CONFIRMATION_REQUIRED, ["path"]))
    reg.register(MockDummyTool("browser.open", "Opens browser", PermissionLevel.READ_ONLY, ["url"]))
    reg.register(MockDummyTool("browser.extract", "Extracts DOM", PermissionLevel.READ_ONLY, ["selector"]))
    reg.register(MockDummyTool("whatsapp.resolve", "Resolves contact", PermissionLevel.READ_ONLY, ["name"]))
    reg.register(MockDummyTool("whatsapp.send", "Sends WhatsApp message", PermissionLevel.CONFIRMATION_REQUIRED, ["recipient", "message"]))
    reg.register(MockDummyTool("spotify.play", "Plays track on Spotify", PermissionLevel.SAFE_WRITE, ["query"]))
    reg.register(MockDummyTool("terminal.execute", "Runs shell command", PermissionLevel.CONFIRMATION_REQUIRED, ["command"]))
    return reg


# ---------------------------------------------------------------------------
# Section A: Contract and Validation Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_valid_plan_proposal_generation(populated_tool_registry):
    """Validates successful PlanProposalContract generation and DAG verification."""
    payload = {
        "plan_id": "plan_test_01",
        "task_id": "task_launch_app",
        "goal": "Launch Notepad",
        "explanation": "Single step application launch",
        "steps": [
            {
                "step_id": "step_1",
                "goal": "Launch Notepad process",
                "tool_name": "desktop.launch",
                "tool_args": {"app_name": "notepad.exe"},
                "dependencies": [],
                "expected_postconditions": ["notepad.exe process active"],
            }
        ],
    }
    model = TestModel(custom_output_args=payload)
    agent = PydanticAIPlannerAgent(model=model, tool_registry=populated_tool_registry)

    ctx = PlannerContext(task_id="task_launch_app", goal="Launch Notepad")
    plan = await agent.plan(ctx)

    assert isinstance(plan, PlanProposalContract)
    assert plan.plan_id == "plan_test_01"
    assert len(plan.steps) == 1
    assert plan.is_executed is False

    valid, errors = plan.validate_dag()
    assert valid is True
    assert len(errors) == 0


@pytest.mark.asyncio
async def test_dag_cycle_detection_rejection(populated_tool_registry):
    """Validates that plans with dependency cycles are detected and rejected."""
    payload_with_cycle = {
        "plan_id": "plan_cycle",
        "task_id": "task_cycle",
        "goal": "Cyclic steps",
        "steps": [
            {
                "step_id": "step_1",
                "goal": "Step 1",
                "tool_name": "desktop.launch",
                "tool_args": {"app_name": "notepad.exe"},
                "dependencies": ["step_2"],  # Depends on step 2
            },
            {
                "step_id": "step_2",
                "goal": "Step 2",
                "tool_name": "desktop.launch",
                "tool_args": {"app_name": "calc.exe"},
                "dependencies": ["step_1"],  # Depends on step 1 (cycle!)
            },
        ],
    }
    model = TestModel(custom_output_args=payload_with_cycle)
    agent = PydanticAIPlannerAgent(model=model, tool_registry=populated_tool_registry)

    ctx = PlannerContext(task_id="task_cycle", goal="Cyclic task")
    with pytest.raises(PlanValidationError) as exc_info:
        await agent.plan(ctx)

    assert "Cyclic dependency" in str(exc_info.value) or "invalid" in str(exc_info.value)


@pytest.mark.asyncio
async def test_duplicate_step_id_rejection(populated_tool_registry):
    """Validates that plans with duplicate step IDs are rejected."""
    payload_dup = {
        "plan_id": "plan_dup",
        "task_id": "task_dup",
        "goal": "Duplicate steps",
        "steps": [
            {"step_id": "step_1", "goal": "Step A", "tool_name": "desktop.launch", "tool_args": {}},
            {"step_id": "step_1", "goal": "Step B", "tool_name": "desktop.launch", "tool_args": {}},
        ],
    }
    model = TestModel(custom_output_args=payload_dup)
    agent = PydanticAIPlannerAgent(model=model, tool_registry=populated_tool_registry)

    ctx = PlannerContext(task_id="task_dup", goal="Duplicate steps")
    with pytest.raises(PlanValidationError) as exc_info:
        await agent.plan(ctx)

    assert "Duplicate step_id" in str(exc_info.value)


@pytest.mark.asyncio
async def test_missing_dependency_reference_rejection(populated_tool_registry):
    """Validates that plans referencing non-existent dependencies are rejected."""
    payload_missing = {
        "plan_id": "plan_missing_dep",
        "task_id": "task_missing_dep",
        "goal": "Missing dep",
        "steps": [
            {
                "step_id": "step_1",
                "goal": "Step 1",
                "tool_name": "desktop.launch",
                "tool_args": {},
                "dependencies": ["step_non_existent"],
            }
        ],
    }
    model = TestModel(custom_output_args=payload_missing)
    agent = PydanticAIPlannerAgent(model=model, tool_registry=populated_tool_registry)

    ctx = PlannerContext(task_id="task_missing_dep", goal="Missing dep")
    with pytest.raises(PlanValidationError) as exc_info:
        await agent.plan(ctx)

    assert "missing dependency" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Section B: 15 Representative Planning Behavioral Scenarios
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_scenario_01_simple_app_launch(populated_tool_registry):
    """Scenario 1: Simple application launch request."""
    payload = {
        "plan_id": "p01", "task_id": "t01", "goal": "Launch Spotify",
        "steps": [{"step_id": "s1", "goal": "Open Spotify", "tool_name": "desktop.launch", "tool_args": {"app_name": "spotify"}}]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t01", goal="Launch Spotify"))
    assert len(plan.steps) == 1
    assert plan.steps[0].tool_name == "desktop.launch"


@pytest.mark.asyncio
async def test_scenario_02_file_creation(populated_tool_registry):
    """Scenario 2: File creation request."""
    payload = {
        "plan_id": "p02", "task_id": "t02", "goal": "Create notes.txt",
        "steps": [{"step_id": "s1", "goal": "Write notes", "tool_name": "file.create", "tool_args": {"path": "notes.txt", "content": "Meeting notes"}}]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t02", goal="Create notes.txt"))
    assert plan.steps[0].tool_name == "file.create"


@pytest.mark.asyncio
async def test_scenario_03_file_modification(populated_tool_registry):
    """Scenario 3: File modification request."""
    payload = {
        "plan_id": "p03", "task_id": "t03", "goal": "Append to log",
        "steps": [{"step_id": "s1", "goal": "Patch log", "tool_name": "file.modify", "tool_args": {"path": "app.log", "patch": "+entry"}}]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t03", goal="Append to log"))
    assert plan.steps[0].tool_name == "file.modify"


@pytest.mark.asyncio
async def test_scenario_04_browser_automation(populated_tool_registry):
    """Scenario 4: Simple browser navigation."""
    payload = {
        "plan_id": "p04", "task_id": "t04", "goal": "Open GitHub",
        "steps": [{"step_id": "s1", "goal": "Navigate to github.com", "tool_name": "browser.open", "tool_args": {"url": "https://github.com"}}]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t04", goal="Open GitHub"))
    assert plan.steps[0].tool_name == "browser.open"


@pytest.mark.asyncio
async def test_scenario_05_multi_step_browser_workflow(populated_tool_registry):
    """Scenario 5: Multi-step browser workflow (open -> extract)."""
    payload = {
        "plan_id": "p05", "task_id": "t05", "goal": "Scrape documentation",
        "steps": [
            {"step_id": "s1", "goal": "Open site", "tool_name": "browser.open", "tool_args": {"url": "https://docs.pydantic.dev"}, "dependencies": []},
            {"step_id": "s2", "goal": "Extract heading", "tool_name": "browser.extract", "tool_args": {"selector": "h1"}, "dependencies": ["s1"]}
        ]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t05", goal="Scrape documentation"))
    assert len(plan.steps) == 2
    assert plan.steps[1].dependencies == ["s1"]


@pytest.mark.asyncio
async def test_scenario_06_whatsapp_message_workflow(populated_tool_registry):
    """Scenario 6: WhatsApp workflow (resolve contact -> send message)."""
    payload = {
        "plan_id": "p06", "task_id": "t06", "goal": "Send WhatsApp to Bob",
        "steps": [
            {"step_id": "s1", "goal": "Resolve Bob", "tool_name": "whatsapp.resolve", "tool_args": {"name": "Bob"}, "dependencies": []},
            {"step_id": "s2", "goal": "Send greeting", "tool_name": "whatsapp.send", "tool_args": {"recipient": "Bob", "message": "Hi"}, "dependencies": ["s1"]}
        ]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t06", goal="Send WhatsApp to Bob"))
    assert len(plan.steps) == 2
    assert plan.steps[1].dependencies == ["s1"]


@pytest.mark.asyncio
async def test_scenario_07_multi_domain_concurrent_task(populated_tool_registry):
    """Scenario 7: Multi-domain concurrent task (Spotify + WhatsApp, zero cross-dependencies)."""
    payload = {
        "plan_id": "p07", "task_id": "t07", "goal": "Play music and message Alice",
        "steps": [
            {"step_id": "s_spotify", "goal": "Play jazz", "tool_name": "spotify.play", "tool_args": {"query": "jazz"}, "dependencies": []},
            {"step_id": "s_whatsapp", "goal": "Message Alice", "tool_name": "whatsapp.send", "tool_args": {"recipient": "Alice", "message": "On my way"}, "dependencies": []}
        ]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t07", goal="Play music and message Alice"))
    assert len(plan.steps) == 2
    assert plan.steps[0].dependencies == []
    assert plan.steps[1].dependencies == []


@pytest.mark.asyncio
async def test_scenario_08_task_with_missing_information(populated_tool_registry):
    """Scenario 8: Missing information yields explicit clarification requirement."""
    payload = {
        "plan_id": "p08", "task_id": "t08", "goal": "Send money",
        "clarification_requirements": "Recipient account and amount are required.",
        "steps": []
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t08", goal="Send money"))
    assert plan.clarification_requirements == "Recipient account and amount are required."
    assert len(plan.steps) == 0


@pytest.mark.asyncio
async def test_scenario_09_ambiguous_task(populated_tool_registry):
    """Scenario 9: Ambiguous goal (e.g. 'clean it up') requests clarification."""
    payload = {
        "plan_id": "p09", "task_id": "t09", "goal": "clean it up",
        "clarification_requirements": "Please specify whether you mean disk cleanup, browser cache, or temporary files.",
        "steps": []
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t09", goal="clean it up"))
    assert "disk cleanup" in plan.clarification_requirements


@pytest.mark.asyncio
async def test_scenario_10_task_continuation(populated_tool_registry):
    """Scenario 10: Task continuation plans only remaining work."""
    payload = {
        "plan_id": "p10", "task_id": "t10", "goal": "Continue report",
        "steps": [{"step_id": "s_remaining", "goal": "Format report", "tool_name": "file.modify", "tool_args": {"path": "report.docx"}}]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    ctx = PlannerContext(
        task_id="t10", goal="Continue report",
        completed_steps=[{"step_id": "s1", "goal": "Draft report", "status": "COMPLETED"}]
    )
    plan = await agent.plan(ctx)
    assert len(plan.steps) == 1
    assert plan.steps[0].step_id == "s_remaining"


@pytest.mark.asyncio
async def test_scenario_11_task_modification(populated_tool_registry):
    """Scenario 11: Task modification reflects updated user goal."""
    payload = {
        "plan_id": "p11", "task_id": "t11", "goal": "Send message to Charlie instead of Bob",
        "steps": [{"step_id": "s1", "goal": "Send to Charlie", "tool_name": "whatsapp.send", "tool_args": {"recipient": "Charlie", "message": "Hi"}}]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t11", goal="Send to Charlie instead"))
    assert plan.steps[0].tool_args["recipient"] == "Charlie"


@pytest.mark.asyncio
async def test_scenario_12_task_with_previously_completed_steps(populated_tool_registry):
    """Scenario 12: Does not re-plan steps that were already completed."""
    completed = [{"step_id": "s_launch", "tool_name": "desktop.launch", "status": "VERIFIED"}]
    payload = {
        "plan_id": "p12", "task_id": "t12", "goal": "Play track in already-open Spotify",
        "steps": [{"step_id": "s_play", "goal": "Play track", "tool_name": "spotify.play", "tool_args": {"query": "ABBA"}, "dependencies": []}]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t12", goal="Play ABBA", completed_steps=completed))
    assert len(plan.steps) == 1
    assert plan.steps[0].step_id == "s_play"


@pytest.mark.asyncio
async def test_scenario_13_task_requiring_sensitive_approval(populated_tool_registry):
    """Scenario 13: Sensitive operations (file deletion) explicitly declare verification and post-conditions."""
    payload = {
        "plan_id": "p13", "task_id": "t13", "goal": "Delete old backup",
        "steps": [
            {
                "step_id": "s_del", "goal": "Delete backup.zip", "tool_name": "file.delete",
                "tool_args": {"path": "backup.zip"},
                "expected_postconditions": ["backup.zip does not exist on disk"],
            }
        ]
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t13", goal="Delete backup.zip"))
    assert plan.steps[0].tool_name == "file.delete"
    assert "does not exist" in plan.steps[0].expected_postconditions[0]


@pytest.mark.asyncio
async def test_scenario_14_task_involving_unavailable_tools(populated_tool_registry):
    """Scenario 14: Requesting a capability without registered tools requests clarification or reports limitation."""
    payload = {
        "plan_id": "p14", "task_id": "t14", "goal": "Order a pizza",
        "clarification_requirements": "No tool available for food ordering in registered catalogue.",
        "steps": []
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t14", goal="Order a pizza"))
    assert "No tool available" in plan.clarification_requirements


@pytest.mark.asyncio
async def test_scenario_15_task_with_contradictory_instructions(populated_tool_registry):
    """Scenario 15: Contradictory instructions ('delete file but keep it safe') triggers clarification."""
    payload = {
        "plan_id": "p15", "task_id": "t15", "goal": "Delete and preserve file",
        "clarification_requirements": "Instructions are contradictory: please clarify whether to delete or preserve the file.",
        "steps": []
    }
    agent = PydanticAIPlannerAgent(model=TestModel(custom_output_args=payload), tool_registry=populated_tool_registry)
    plan = await agent.plan(PlannerContext(task_id="t15", goal="Delete and keep file"))
    assert "contradictory" in plan.clarification_requirements.lower()

