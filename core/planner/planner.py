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
from typing import Optional, Dict, Any, List

from core.planner.interfaces import IPlanner
from core.planner.schemas import PlannedTask, PlannerOutput
from core.planner.validator import PlanValidator, PlanValidationError
from core.session.context import SessionContext, TurnContext
from execution.tools.registry import ToolRegistry
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRequest, ModelRole, ModelPriority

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
    Uses ModelResourceManager to request heavy model inference and produces validated plans.
    """

    def __init__(
        self,
        model_manager: IModelResourceManager,
        tool_registry: Optional[ToolRegistry] = None,
        validator: Optional[PlanValidator] = None,
    ):
        self.model_manager = model_manager
        self.tool_registry = tool_registry
        self.validator = validator or PlanValidator(tool_registry=tool_registry)

    def plan(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        goal: str,
        reasoning_context: Optional[Dict[str, Any]] = None,
    ) -> PlannerOutput:
        """
        Decomposes the goal into a structured PlannerOutput via ModelResourceManager.
        """
        # Step 1: Build prompt with tool knowledge and minimal context
        available_tools_desc = self._get_tool_descriptions()
        context_summary = session_context.build_reasoning_context(
            current_turn=turn,
            max_recent_turns=3,
        )

        user_prompt = (
            f"User Goal: {goal}\n\n"
            f"Available Tools:\n{available_tools_desc}\n\n"
            f"Session Context:\n{json.dumps(context_summary, indent=2)}\n\n"
            f"Produce the JSON plan:"
        )

        # Step 2: Request model inference through ModelResourceManager (HEAVY_LOCAL tier)
        request = ModelRequest(
            session_id=session_context.session_id,
            model_role=ModelRole.HEAVY_LOCAL,
            priority=ModelPriority.USER_ACTION,
            prompt=user_prompt,
            system_prompt=PLANNER_SYSTEM_PROMPT,
            timeout=30.0,
            metadata={"turn_id": turn.turn_id, "goal": goal},
        )

        model_result = self.model_manager.execute_request(request)

        if not model_result.success:
            logger.warning(f"Planner model inference failed: {model_result.error}")
            raise PlanValidationError(f"Planner model execution failed: {model_result.error}")

        # Step 3: Parse structured plan from output
        plan = self._parse_model_output(
            raw_output=model_result.output,
            session_id=session_context.session_id,
            turn_id=turn.turn_id,
            goal=goal,
        )

        return plan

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
        replan_prompt = (
            f"A previous task '{failed_task_id}' failed with error:\n{error}\n\n"
            f"Goal: {turn.user_input}\n"
            f"Please generate an alternative execution plan to achieve the goal, or return empty tasks if unrecoverable."
        )

        request = ModelRequest(
            session_id=session_context.session_id,
            model_role=ModelRole.HEAVY_LOCAL,
            priority=ModelPriority.USER_ACTION,
            prompt=replan_prompt,
            system_prompt=PLANNER_SYSTEM_PROMPT,
            timeout=30.0,
            metadata={"turn_id": turn.turn_id, "replan_for": failed_task_id},
        )

        model_result = self.model_manager.execute_request(request)
        if not model_result.success:
            return None

        try:
            return self._parse_model_output(
                raw_output=model_result.output,
                session_id=session_context.session_id,
                turn_id=turn.turn_id,
                goal=turn.user_input,
            )
        except Exception as e:
            logger.warning(f"Replanning parse failed: {e}")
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
            return None

        def _match_pattern(text: str):
            clean = text.strip()
            for pattern, tool_name, args_factory in FAST_ACTION_PATTERNS:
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
