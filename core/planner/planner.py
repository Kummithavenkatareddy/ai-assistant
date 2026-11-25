"""
Planner implementation for Sam V2.

Uses ModelResourceManager with ModelRole.HEAVY_LOCAL (Qwen2.5-VL-7B-int4)
to perform structured, declarative multi-task decomposition without
directly executing tools or scheduler actions.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Optional, Dict, Any, List, TYPE_CHECKING

from core.planner.interfaces import IPlanner
from core.planner.schemas import PlannedTask, PlannerOutput
from core.planner.validator import PlanValidator, PlanValidationError
from core.session.context import SessionContext, TurnContext
from execution.tools.registry import ToolRegistry
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRequest, ModelRole, ModelPriority
from contracts.agents.planning import PlanProposalContract
if TYPE_CHECKING:
    from execution.agents.planner_agent import PydanticAIPlannerAgent, PlannerContext
from providers.llm.pydantic_ai_adapter import SamGatewayModel

logger = logging.getLogger("SAM.V2.Planner")


PLANNER_SYSTEM_PROMPT = """You are the Sam V2 Task Decomposition Planner.
Given a user command or goal, decompose it into a structured, declarative execution plan.
You must NOT execute tools directly. You must output only a valid JSON object matching this schema:

{
  "plan_id": "string",
  "goal": "string",
  "explanation": "string",
  "tasks": [
    {
      "task_id": "string (unique identifier, e.g. task_1)",
      "goal": "string",
      "tool_name": "string (registered tool name or empty)",
      "tool_args": { "param_name": value },
      "dependencies": ["string (prerequisite task_id)"],
      "priority": 50,
      "confirmation_required": false,
      "timeout": 30.0
    }
  ]
}

CRITICAL RULES:
1. Every task_id must be unique.
2. Dependencies must only reference preceding task_ids in the plan. Never create cycles.
3. If two commands are independent (e.g. "open spotify and send message"), their tasks MUST have no dependency between them so they run concurrently.
4. Only reference registered tool names.
5. Return ONLY the JSON object.
"""


class Planner(IPlanner):
    """
    Intelligent decomposition engine.
    Uses PydanticAIPlannerAgent as the primary typed agent engine, delegating model requests
    through SamGatewayModel to SAM's ModelResourceManager / Gateway.
    """

    def __init__(
        self,
        model_manager: Optional[IModelResourceManager] = None,
        tool_registry: Optional[ToolRegistry] = None,
        validator: Optional[PlanValidator] = None,
        planner_agent: Optional[PydanticAIPlannerAgent] = None,
    ):
        self.model_manager = model_manager
        self.tool_registry = tool_registry
        self.validator = validator or PlanValidator(tool_registry=tool_registry)

        if planner_agent is not None:
            self.planner_agent = planner_agent
        else:
            from execution.agents.planner_agent import PydanticAIPlannerAgent
            gateway_model = SamGatewayModel(model_manager=model_manager)
            self.planner_agent = PydanticAIPlannerAgent(
                model=gateway_model,
                tool_registry=tool_registry,
            )

    def plan(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        goal: str,
        reasoning_context: Optional[Dict[str, Any]] = None,
    ) -> PlannerOutput:
        """
        Decomposes the goal into a structured PlannerOutput via PydanticAIPlannerAgent.
        Enforces DAG validation and falls back to deterministic heuristic decomposition if offline.
        """
        from execution.agents.planner_agent import PlannerContext

        deterministic = self._try_heuristic_plan(goal, session_context.session_id, turn.turn_id)
        if deterministic is not None:
            self.validator.validate(deterministic)
            return deterministic

        context = PlannerContext(
            task_id=f"task_{turn.turn_id}",
            goal=goal,
            session_id=session_context.session_id,
            turn_id=turn.turn_id,
            constraints=reasoning_context,
        )

        try:
            plan_proposal: PlanProposalContract = self.planner_agent.plan_sync(context)
            planner_output = plan_proposal.to_planner_output()
            # Validate output via authoritative PlanValidator
            self.validator.validate(planner_output)
            return planner_output
        except Exception as exc:
            logger.warning(
                f"[Planner] PydanticAI plan generation failed: {exc}. Attempting heuristic plan fallback."
            )
            heuristic = self._try_heuristic_plan(goal, session_context.session_id, turn.turn_id)
            if heuristic is not None:
                logger.info("[Planner] Successfully fell back to deterministic heuristic plan.")
                return heuristic
            raise PlanValidationError(f"Planning failed: {exc}") from exc

    def replan(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        failed_task_id: str,
        error: str,
        reasoning_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[PlannerOutput]:
        """
        Produces a recovery plan when a task fails due to a recoverable error.
        """
        from execution.agents.planner_agent import PlannerContext

        recovery_goal = f"Recover from failure in task '{failed_task_id}': {error}. User goal: {turn.user_input}"
        context = PlannerContext(
            task_id=f"replan_{turn.turn_id}_{failed_task_id}",
            goal=recovery_goal,
            session_id=session_context.session_id,
            turn_id=turn.turn_id,
            constraints={"failed_task_id": failed_task_id, "error": error, **(reasoning_context or {})},
        )

        try:
            plan_proposal: PlanProposalContract = self.planner_agent.plan_sync(context)
            return plan_proposal.to_planner_output()
        except Exception as e:
            logger.warning(f"[Planner] Replanning failed: {e}")
            return None
            return None

    def _get_tool_descriptions(self) -> str:
        """Collect registered tool signatures if registry provided."""
        if not self.tool_registry:
            return "No registered tools explicitly provided."

        lines = []
        for tool in self.tool_registry.list_tools():
            tool_name = tool.name if hasattr(tool, "name") else str(tool)
            desc = getattr(tool, "description", "")
            schema = getattr(tool, "input_schema", None)
            params = list(schema.parameters.keys()) if schema and hasattr(schema, "parameters") else []
            if params:
                lines.append(f"- {tool_name}: {desc} (params: {params})")
            elif desc:
                lines.append(f"- {tool_name}: {desc}")
            else:
                lines.append(f"- {tool_name}")
        return "\n".join(lines) if lines else "No tools registered."

    def _parse_model_output(
        self,
        raw_output: str,
        session_id: str,
        turn_id: str,
        goal: str,
    ) -> PlannerOutput:
        """Extract and validate JSON block from model text output."""
        if not raw_output or not raw_output.strip():
            raise PlanValidationError("Model produced empty output")

        # Strip markdown fences if present
        text = raw_output.strip()
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if fence_match:
            json_str = fence_match.group(1)
        else:
            # Look for outermost curly braces
            brace_match = re.search(r"(\{.*\})", text, re.DOTALL)
            if brace_match:
                json_str = brace_match.group(1)
            else:
                json_str = text

        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            heuristic = self._try_heuristic_plan(goal, session_id, turn_id)
            if heuristic is not None:
                logger.info(f"Model output non-JSON. Successfully decomposed goal via deterministic heuristic planner.")
                return heuristic
            raise PlanValidationError(f"Model output is not valid JSON: {e}\nRaw output: {raw_output[:200]}")

        if not isinstance(data, dict):
            raise PlanValidationError("Model output JSON root must be an object")

        # Populate defaults if missing
        if "plan_id" not in data or not data["plan_id"]:
            data["plan_id"] = f"plan_{uuid.uuid4().hex[:8]}"
        data["session_id"] = session_id
        data["turn_id"] = turn_id
        if "goal" not in data or not data["goal"]:
            data["goal"] = goal

        return PlannerOutput.from_dict(data)

    def _try_heuristic_plan(self, goal: str, session_id: str, turn_id: str) -> Optional[PlannerOutput]:
        """Decomposes compound sentences (e.g. 'X and Y', 'X and then Y') into subtasks if model is offline/non-JSON."""
        from core.coordinator.router import FAST_ACTION_PATTERNS
        patterns = [*FAST_ACTION_PATTERNS,
                    (r"^(?:open|launch|start)\s+([\w .-]+)$", "desktop.open_app",
                     lambda match: {"app_name": match.group(1).strip()})]
        splitters = [
            (" and then ", True),
            (" then ", True),
            (" after that ", True),
            (" and ", False),
        ]
        lower_goal = goal.strip().lower()
        parts = None
        has_dependency = False
        for sep, dep in splitters:
            if sep in lower_goal:
                idx = lower_goal.find(sep)
                part1 = goal[:idx].strip()
                part2 = goal[idx + len(sep):].strip()
                if part1 and part2:
                    parts = (part1, part2)
                    has_dependency = dep
                    break

        if not parts:
            for pattern, tool_name, args_factory in patterns:
                match = re.fullmatch(pattern, goal.strip(), re.IGNORECASE)
                if match:
                    arguments = args_factory(match) if callable(args_factory) else dict(args_factory)
                    return PlannerOutput(plan_id=f"plan_{uuid.uuid4().hex[:8]}", session_id=session_id,
                        turn_id=turn_id, goal=goal, tasks=[PlannedTask(task_id="step_1", goal=goal,
                                                                    tool_name=tool_name, tool_args=arguments)])
            return None

        def _match_pattern(text: str):
            clean = text.strip()
            for pattern, tool_name, args_factory in patterns:
                m = re.match(pattern, clean, re.IGNORECASE)
                if m:
                    if callable(args_factory):
                        args = args_factory(m)
                    else:
                        args = dict(args_factory)
                    return tool_name, args
            return None, None

        t1_tool, t1_args = _match_pattern(parts[0])
        t2_tool, t2_args = _match_pattern(parts[1])

        if not t1_tool or not t2_tool:
            return None

        tasks = [
            PlannedTask(
                task_id="task_step_1",
                goal=parts[0],
                tool_name=t1_tool,
                tool_args=t1_args,
                dependencies=[],
                priority=50,
            ),
            PlannedTask(
                task_id="task_step_2",
                goal=parts[1],
                tool_name=t2_tool,
                tool_args=t2_args,
                dependencies=["task_step_1"] if has_dependency else [],
                priority=50,
            ),
        ]

        return PlannerOutput(
            plan_id=f"plan_{uuid.uuid4().hex[:8]}",
            session_id=session_id,
            turn_id=turn_id,
            goal=goal,
            explanation=f"Deterministic decomposition of '{parts[0]}' and '{parts[1]}'",
            tasks=tasks,
        )
