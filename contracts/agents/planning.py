"""
Planner Agent Proposal Contracts and DAG Invariant Validation for Sam V2 Multi-Agent Architecture.
contracts/agents/planning.py

Defines the declarative execution plan proposed by the Planner Agent.
Invariants:
- Planner outputs proposals only; it NEVER executes tools or mutates authoritative task state.
- Every plan must be a valid Directed Acyclic Graph (DAG) with zero cycles, zero missing dependencies,
  and zero duplicate step IDs.
- Preserves 100% bidirectional compatibility with core.planner.schemas (PlannerOutput, PlannedTask)
  and contracts.task_graph.TaskGraphContract.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Set, Tuple, TYPE_CHECKING
from pydantic import BaseModel, Field, field_validator, model_validator

if TYPE_CHECKING:
    from core.planner.schemas import PlannerOutput, PlannedTask
from contracts.task_graph import TaskGraphContract, TaskNode, TaskDependency, WorkflowType, TaskStatus


class StepPlanContract(BaseModel):
    """Declarative specification for a single execution step within a proposed plan."""
    step_id: str = Field(..., description="Unique identifier for this step within the plan")
    goal: str = Field(..., description="Target objective or operation intent for this step")
    tool_name: str = Field(default="", description="Target tool name to invoke (e.g. 'spotify.play')")
    tool_args: Dict[str, Any] = Field(default_factory=dict, description="Structured arguments for the tool")
    dependencies: List[str] = Field(default_factory=list, description="List of step_ids that must complete first")
    priority: int = Field(default=50, description="Execution priority (lower number = higher priority)")
    assigned_agent: str = Field(default="ExecutorAgent", description="Logical agent responsible for execution")
    timeout: float = Field(default=30.0, ge=1.0, description="Step execution timeout in seconds")
    retry_policy: Dict[str, Any] = Field(
        default_factory=lambda: {"max_retries": 1, "backoff_s": 1.0},
        description="Retry policy specification"
    )
    expected_postconditions: List[str] = Field(default_factory=list, description="Expected state after step success")
    verification_requirements: Dict[str, Any] = Field(default_factory=dict, description="Verification criteria")
    resources: List[str] = Field(default_factory=list, description="Required system or hardware resources")
    context: Dict[str, Any] = Field(default_factory=dict, description="Contextual parameters passed to executor")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @field_validator("step_id", "goal")
    @classmethod
    def validate_non_empty(cls, v: str, info) -> str:
        if not v or not isinstance(v, str) or not v.strip():
            raise ValueError(f"Step field '{info.field_name}' must be a non-empty string.")
        return v.strip()


class PlanProposalContract(BaseModel):
    """
    Authoritative declarative plan proposed by the Planner Agent.
    Must be validated by PlanValidator and authorized before execution.
    """
    plan_id: str = Field(default_factory=lambda: f"plan_{uuid.uuid4().hex[:12]}", description="Unique plan ID")
    task_id: str = Field(..., description="Canonical task ID this plan fulfills")
    session_id: str = Field(default="default_session", description="Runtime session ID")
    goal: str = Field(..., description="Overall goal or objective of this plan")
    explanation: str = Field(default="", description="Concise rationale or explanation of the decomposition")
    steps: List[StepPlanContract] = Field(default_factory=list, description="Ordered/DAG-connected execution steps")
    priority: int = Field(default=50, description="Plan priority")
    clarification_requirements: Optional[str] = Field(
        default=None,
        description="Clarification request if goal cannot be safely planned"
    )
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Additional planning metadata")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @property
    def is_executed(self) -> bool:
        """PLANNER INVARIANT: A plan is a proposal, NEVER an executed result."""
        return False

    def validate_dag(self) -> Tuple[bool, List[str]]:
        """
        Validates DAG constraints:
        1. No duplicate step_ids.
        2. No missing dependency references.
        3. No dependency cycles (using topological sorting).
        """
        errors: List[str] = []
        step_ids: Set[str] = set()

        # 1. Check for duplicates
        for step in self.steps:
            if step.step_id in step_ids:
                errors.append(f"Duplicate step_id detected: '{step.step_id}'")
            step_ids.add(step.step_id)

        # 2. Check for missing dependencies and self-dependencies
        for step in self.steps:
            for dep in step.dependencies:
                if dep == step.step_id:
                    errors.append(f"Step '{step.step_id}' depends on itself")
                elif dep not in step_ids:
                    errors.append(f"Step '{step.step_id}' has missing dependency: '{dep}'")

        # 3. Check for cycles via topological sort (in-degree count)
        if not errors:
            in_degree: Dict[str, int] = {s.step_id: 0 for s in self.steps}
            adj: Dict[str, List[str]] = {s.step_id: [] for s in self.steps}
            for step in self.steps:
                for dep in step.dependencies:
                    adj[dep].append(step.step_id)
                    in_degree[step.step_id] += 1

            queue = [sid for sid, deg in in_degree.items() if deg == 0]
            visited = 0
            while queue:
                curr = queue.pop(0)
                visited += 1
                for neighbor in adj[curr]:
                    in_degree[neighbor] -= 1
                    if in_degree[neighbor] == 0:
                        queue.append(neighbor)

            if visited < len(self.steps):
                errors.append("Cyclic dependency detected in proposed plan DAG")

        return len(errors) == 0, errors

    def to_dict(self) -> Dict[str, Any]:
        """Serializes proposal contract to a dictionary."""
        return self.model_dump(mode="json", exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> PlanProposalContract:
        """Constructs proposal contract from dictionary."""
        return cls.model_validate(data)

    def to_planner_output(self) -> PlannerOutput:
        """Adapts to legacy core.planner.schemas.PlannerOutput."""
        from core.planner.schemas import PlannerOutput, PlannedTask

        tasks: List[PlannedTask] = []
        for s in self.steps:
            ctx = dict(s.context)
            if s.expected_postconditions:
                ctx["expected_postconditions"] = s.expected_postconditions
            if s.verification_requirements:
                ctx["verification_requirements"] = s.verification_requirements

            pt = PlannedTask(
                task_id=s.step_id,
                goal=s.goal,
                tool_name=s.tool_name,
                tool_args=s.tool_args,
                dependencies=list(s.dependencies),
                priority=s.priority,
                assigned_agent=s.assigned_agent,
                resources=list(s.resources),
                timeout=s.timeout,
                retry_policy=s.retry_policy,
                context=ctx,
            )
            tasks.append(pt)

        meta = dict(self.metadata)
        if self.clarification_requirements:
            meta["clarification_requirements"] = self.clarification_requirements

        return PlannerOutput(
            plan_id=self.plan_id,
            session_id=self.session_id,
            turn_id=self.metadata.get("turn_id", "default_turn"),
            goal=self.goal,
            tasks=tasks,
            explanation=self.explanation,
            metadata=meta,
        )

    @classmethod
    def from_planner_output(
        cls,
        output: PlannerOutput,
        task_id: str = "",
    ) -> PlanProposalContract:
        """Adapts a legacy core.planner.schemas.PlannerOutput into PlanProposalContract."""
        steps: List[StepPlanContract] = []
        for t in output.tasks:
            ctx = dict(t.context) if t.context else {}
            postconditions = ctx.pop("expected_postconditions", [])
            verif_req = ctx.pop("verification_requirements", {})

            steps.append(
                StepPlanContract(
                    step_id=t.task_id,
                    goal=t.goal,
                    tool_name=t.tool_name,
                    tool_args=t.tool_args,
                    dependencies=list(t.dependencies),
                    priority=t.priority,
                    assigned_agent=t.assigned_agent,
                    timeout=t.timeout,
                    retry_policy=t.retry_policy,
                    expected_postconditions=postconditions,
                    verification_requirements=verif_req,
                    resources=list(t.resources),
                    context=ctx,
                )
            )

        meta = dict(output.metadata) if output.metadata else {}
        clarification = meta.pop("clarification_requirements", None)
        effective_task_id = task_id or meta.get("task_id", f"task_{output.plan_id}")

        return cls(
            plan_id=output.plan_id,
            task_id=effective_task_id,
            session_id=output.session_id,
            goal=output.goal,
            explanation=output.explanation,
            steps=steps,
            clarification_requirements=clarification,
            metadata=meta,
        )

    def to_task_graph_contract(self) -> TaskGraphContract:
        """Adapts proposal to contracts.task_graph.TaskGraphContract."""
        task_nodes: List[TaskNode] = []
        for s in self.steps:
            deps = [TaskDependency(task_id=d) for d in s.dependencies]
            node = TaskNode(
                task_id=s.step_id,
                goal_id=self.task_id,
                workflow_type=WorkflowType.GENERIC,
                operation=s.tool_name,
                description=s.goal,
                inputs=dict(s.tool_args),
                dependencies=deps,
                required_resources=list(s.resources),
                priority=s.priority,
                status=TaskStatus.READY if not deps else TaskStatus.WAITING_FOR_DEPENDENCY,
                retry_policy=s.retry_policy,
                session_id=self.session_id,
                assigned_agent=s.assigned_agent,
                metadata={
                    "expected_postconditions": s.expected_postconditions,
                    "verification_requirements": s.verification_requirements,
                    "timeout": s.timeout,
                    **s.context,
                },
            )
            task_nodes.append(node)

        return TaskGraphContract(
            graph_id=f"graph_{self.plan_id}",
            goal_id=self.task_id,
            session_id=self.session_id,
            summary=self.goal,
            tasks=task_nodes,
        )

    @classmethod
    def from_task_graph_contract(cls, tg: TaskGraphContract) -> PlanProposalContract:
        """Adapts a contracts.task_graph.TaskGraphContract into PlanProposalContract."""
        steps: List[StepPlanContract] = []
        for node in tg.tasks:
            meta = dict(node.metadata) if node.metadata else {}
            postconditions = meta.pop("expected_postconditions", [])
            verif_req = meta.pop("verification_requirements", {})
            timeout = meta.pop("timeout", 30.0)

            steps.append(
                StepPlanContract(
                    step_id=node.task_id,
                    goal=node.description or node.operation,
                    tool_name=node.operation,
                    tool_args=dict(node.inputs),
                    dependencies=[d.task_id for d in node.dependencies],
                    priority=node.priority,
                    assigned_agent=node.assigned_agent or "ExecutorAgent",
                    timeout=float(timeout),
                    retry_policy=dict(node.retry_policy),
                    expected_postconditions=postconditions,
                    verification_requirements=verif_req,
                    resources=list(node.required_resources),
                    context=meta,
                )
            )

        return cls(
            plan_id=tg.graph_id.replace("graph_", ""),
            task_id=tg.goal_id,
            session_id=tg.session_id,
            goal=tg.summary,
            steps=steps,
        )


__all__ = [
    "StepPlanContract",
    "PlanProposalContract",
]

