"""
Plan Validator for Sam V2.

Validates untrusted declarative planner output against schema contracts,
ToolRegistry entries, dependency constraints, and cycle safety before
converting into an executable TaskGraph.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Set, Any

from core.planner.schemas import PlannedTask, PlannerOutput
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskPriority, TaskStatus
from core.task_graph.errors import (
    CyclicDependencyError,
    DuplicateTaskError,
    TaskNotFoundError,
)
from tools.contracts.registry import ToolRegistry

logger = logging.getLogger("SAM.V2.PlanValidator")


class PlanValidationError(Exception):
    """Raised when planner output violates structural, semantic, or safety contracts."""
    pass


class PlanValidator:
    """
    Validates Planner proposals and transforms them into authoritative TaskGraph instances.
    """

    def __init__(self, tool_registry: Optional[ToolRegistry] = None):
        self.tool_registry = tool_registry

    def validate(self, plan: PlannerOutput) -> TaskGraph:
        """
        Validates the PlannerOutput and returns an immutable TaskGraph on success.
        Raises PlanValidationError on any failure.
        """
        if not isinstance(plan, PlannerOutput):
            raise PlanValidationError(f"Expected PlannerOutput, got {type(plan).__name__}")

        if not plan.tasks:
            raise PlanValidationError("PlannerOutput must contain at least one task")

        task_ids: Set[str] = set()

        # Step 1: Structural & Field Validation
        for idx, task in enumerate(plan.tasks):
            if not isinstance(task, PlannedTask):
                raise PlanValidationError(f"Task at index {idx} is not a PlannedTask")

            if not task.task_id or not task.task_id.strip():
                raise PlanValidationError(f"Task at index {idx} has missing or empty task_id")

            if task.task_id in task_ids:
                raise PlanValidationError(f"Duplicate task_id detected: '{task.task_id}'")
            task_ids.add(task.task_id)

            if not task.goal or not task.goal.strip():
                raise PlanValidationError(f"Task '{task.task_id}' has empty goal")

            if not isinstance(task.tool_args, dict):
                raise PlanValidationError(f"Task '{task.task_id}' tool_args must be a dict, got {type(task.tool_args)}")

            if task.timeout <= 0:
                raise PlanValidationError(f"Task '{task.task_id}' timeout must be positive, got {task.timeout}")

            if not isinstance(task.retry_policy, dict):
                raise PlanValidationError(f"Task '{task.task_id}' retry_policy must be a dict")
            if task.retry_policy.get("max_retries", 0) < 0:
                raise PlanValidationError(f"Task '{task.task_id}' max_retries cannot be negative")

            # Validate tool registration
            if task.tool_name:
                if self.tool_registry is not None:
                    is_registered = False
                    if hasattr(self.tool_registry, "contains"):
                        is_registered = self.tool_registry.contains(task.tool_name)
                    elif hasattr(self.tool_registry, "has_tool"):
                        is_registered = self.tool_registry.has_tool(task.tool_name)
                    elif hasattr(self.tool_registry, "get"):
                        is_registered = self.tool_registry.get(task.tool_name) is not None
                    if not is_registered:
                        raise PlanValidationError(f"Task '{task.task_id}' references unknown tool: '{task.tool_name}'")

        # Step 2: Dependency References Validation
        for task in plan.tasks:
            for dep_id in task.dependencies:
                if dep_id == task.task_id:
                    raise PlanValidationError(f"Task '{task.task_id}' cannot depend on itself (self-cycle)")
                if dep_id not in task_ids:
                    raise PlanValidationError(
                        f"Task '{task.task_id}' references non-existent dependency: '{dep_id}'"
                    )

        # Step 3: Graph Construction & Cycle Detection via TaskGraph
        graph = TaskGraph(graph_id=plan.plan_id, session_id=plan.session_id)

        try:
            # First add all task nodes
            for ptask in plan.tasks:
                # Convert priority int to TaskPriority enum
                try:
                    priority_enum = TaskPriority(ptask.priority)
                except ValueError:
                    priority_enum = TaskPriority.USER_COMMAND

                # Inherit required_resources from tool if not explicitly specified
                task_res = list(ptask.resources)
                if not task_res and ptask.tool_name and self.tool_registry:
                    tool_obj = self.tool_registry.get(ptask.tool_name) if hasattr(self.tool_registry, "get") else None
                    if tool_obj and hasattr(tool_obj, "required_resources") and tool_obj.required_resources:
                        task_res = list(tool_obj.required_resources)

                task_node = Task(
                    task_id=ptask.task_id,
                    parent_task_id=ptask.parent_task_id,
                    session_id=plan.session_id,
                    turn_id=plan.turn_id,
                    goal=ptask.goal,
                    priority=priority_enum,
                    assigned_agent=ptask.assigned_agent,
                    tool_name=ptask.tool_name,
                    required_tools=[ptask.tool_name] if ptask.tool_name else [],
                    tool_arguments=ptask.tool_args,
                    required_resources=task_res,
                    permission_level=ptask.permission_level,
                    confirmation_state="PENDING" if ptask.confirmation_required else None,
                    timeout=ptask.timeout,
                    retry_policy=ptask.retry_policy,
                    idempotency_key=ptask.idempotency_key or f"idem_{ptask.task_id}",
                    input_context=ptask.context,
                )
                graph.add_task(task_node)

            # Then connect dependencies
            for ptask in plan.tasks:
                for dep_id in ptask.dependencies:
                    graph.add_dependency(dependent_id=ptask.task_id, prerequisite_id=dep_id)

        except DuplicateTaskError as e:
            raise PlanValidationError(f"Duplicate task error in graph: {e}") from e
        except CyclicDependencyError as e:
            raise PlanValidationError(f"Cyclic dependency detected: {e}") from e
        except TaskNotFoundError as e:
            raise PlanValidationError(f"Task not found during graph construction: {e}") from e
        except Exception as e:
            raise PlanValidationError(f"Graph construction failed: {e}") from e

        # Final verification of cycles
        cycle = graph.detect_cycles()
        if cycle:
            raise PlanValidationError(f"Cycle detected in task graph: {cycle}")

        return graph
