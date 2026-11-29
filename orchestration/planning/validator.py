"""
Plan Validator for Sam V2.

Validates untrusted declarative planner output against schema contracts,
ToolRegistry entries, dependency constraints, and cycle safety before
converting into an executable TaskGraph.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Set, Any, Union

from contracts.planner import PlannedTask, PlannerOutput
from contracts.agents.planning import PlanProposalContract
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from orchestration.task_graph.states import TaskPriority, TaskStatus
from orchestration.task_graph.errors import (
    CyclicDependencyError,
    DuplicateTaskError,
    TaskNotFoundError,
)
from execution.tools.registry import ToolRegistry

logger = logging.getLogger("SAM.V2.PlanValidator")


class PlanValidationError(Exception):
    """Raised when planner output violates structural, semantic, or safety contracts."""
    pass


class PlanValidator:
    """
    Validates Planner proposals and transforms them into authoritative TaskGraph instances.
    Enforces Phase 3 deterministic DAG validation, tool parameter schemas, and complexity bounds.
    """

    MAX_PLAN_TASKS = 50

    def __init__(self, tool_registry: Optional[ToolRegistry] = None):
        self.tool_registry = tool_registry

    def validate(self, plan: Union[PlannerOutput, PlanProposalContract]) -> TaskGraph:
        """
        Validates the PlannerOutput or PlanProposalContract and returns an immutable TaskGraph on success.
        Raises PlanValidationError on any failure.
        """
        if isinstance(plan, PlanProposalContract):
            # Enforce contract DAG invariants
            valid, dag_errors = plan.validate_dag()
            if not valid:
                raise PlanValidationError(f"DAG invariant violation in PlanProposalContract: {'; '.join(dag_errors)}")
            # Adapt to canonical PlannerOutput for TaskGraph transformation
            plan = plan.to_planner_output()

        if not isinstance(plan, PlannerOutput):
            raise PlanValidationError(f"Expected PlannerOutput or PlanProposalContract, got {type(plan).__name__}")

        if not plan.tasks:
            raise PlanValidationError("PlannerOutput must contain at least one task")

        if len(plan.tasks) > self.MAX_PLAN_TASKS:
            raise PlanValidationError(
                f"Plan exceeds maximum allowed task complexity ({len(plan.tasks)} > {self.MAX_PLAN_TASKS})"
            )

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

            if task.timeout <= 0 or task.timeout > 600.0:
                raise PlanValidationError(
                    f"Task '{task.task_id}' timeout must be between 1.0s and 600.0s, got {task.timeout}"
                )

            if not isinstance(task.retry_policy, dict):
                raise PlanValidationError(f"Task '{task.task_id}' retry_policy must be a dict")
            if task.retry_policy.get("max_retries", 0) < 0:
                raise PlanValidationError(f"Task '{task.task_id}' max_retries cannot be negative")

            # Validate tool registration and required parameters
            if task.tool_name:
                if self.tool_registry is not None:
                    tool_obj = None
                    if hasattr(self.tool_registry, "get"):
                        tool_obj = self.tool_registry.get(task.tool_name)
                    elif hasattr(self.tool_registry, "has_tool") and self.tool_registry.has_tool(task.tool_name):
                        tool_obj = getattr(self.tool_registry, "get_tool", lambda _: None)(task.tool_name)

                    if tool_obj is None:
                        is_registered = False
                        if hasattr(self.tool_registry, "contains"):
                            is_registered = self.tool_registry.contains(task.tool_name)
                        elif hasattr(self.tool_registry, "has_tool"):
                            is_registered = self.tool_registry.has_tool(task.tool_name)
                        if not is_registered:
                            raise PlanValidationError(f"Task '{task.task_id}' references unknown tool: '{task.tool_name}'")

                    # Check schema required parameters if available
                    if tool_obj and hasattr(tool_obj, "input_schema") and tool_obj.input_schema:
                        schema = tool_obj.input_schema
                        params = getattr(schema, "parameters", {})
                        if isinstance(params, dict):
                            for p_name, p_def in params.items():
                                if getattr(p_def, "required", False) and p_name not in task.tool_args:
                                    raise PlanValidationError(
                                        f"Task '{task.task_id}' missing required parameter '{p_name}' for tool '{task.tool_name}'"
                                    )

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
