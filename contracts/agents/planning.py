"""
Planner Agent Proposal Contracts and DAG Invariant Validation for Sam V2 Multi-Agent Architecture.
contracts/agents/planning.py

Defines the declarative execution plan proposed by the Planner Agent.
Invariants:
- Planner outputs proposals only; it NEVER executes tools or mutates authoritative task state.
- Every plan must be a valid Directed Acyclic Graph (DAG) with zero cycles, zero missing dependencies,
  and zero duplicate step IDs.
- Preserves 100% bidirectional compatibility with contracts.planner (PlannerOutput, PlannedTask)
  and contracts.task_graph.TaskGraphContract.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Set, Tuple
from pydantic import BaseModel, Field, field_validator, model_validator

from contracts.planner import PlannerOutput, PlannedTask
from contracts.task_graph import TaskGraphContract, TaskNode, TaskDependency, WorkflowType, TaskStatus


_FORBIDDEN_PLAN_META_KEYS = frozenset({
    "bypass_approval", "confirmed", "_confirmed", "approved", "is_confirmed",
    "is_approved", "bypass_permission", "skip_confirmation", "trusted_override",
    "force_safe", "tool_verified", "tool_reported_verified", "assume_verified",
    "force_verified", "trust_execution", "skip_verification", "bypass_verification",
    "capability", "_capability",
})


def _scan_forbidden_plan_flags(data: Any, path: str = "") -> None:
    if isinstance(data, dict):
        for k, v in data.items():
            kl = str(k).lower().strip()
            if kl in _FORBIDDEN_PLAN_META_KEYS and v is not False and v is not None:
                raise ValueError(f"Security violation: forbidden flag '{k}' in plan field '{path or k}'.")
            _scan_forbidden_plan_flags(v, f"{path}.{k}" if path else str(k))
    elif isinstance(data, (list, tuple)):
        for i, item in enumerate(data):
            _scan_forbidden_plan_flags(item, f"{path}[{i}]")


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
    preconditions: List[str] = Field(default_factory=list, description="Preconditions required before step invocation")
    expected_outputs: List[str] = Field(default_factory=list, description="Named outputs exposed to dependent steps")
    expected_postconditions: List[str] = Field(default_factory=list, description="Expected state after step success")
    verification_requirements: Dict[str, Any] = Field(default_factory=dict, description="Verification criteria")
    recovery_eligible: bool = Field(default=True, description="Whether transient/verification recovery may consider this step")
    resources: List[str] = Field(default_factory=list, description="Required system or hardware resources")
    context: Dict[str, Any] = Field(default_factory=dict, description="Contextual parameters passed to executor")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @field_validator("tool_args", "context")
    @classmethod
    def reject_forbidden_flags(cls, v: Dict[str, Any], info) -> Dict[str, Any]:
        _scan_forbidden_plan_flags(v, str(info.field_name))
        return v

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
    plan_version: int = Field(default=1, ge=1, description="Monotonic plan version")
    task_id: str = Field(..., description="Canonical task ID this plan fulfills")
    session_id: str = Field(default="default_session", description="Runtime session ID")
    goal: str = Field(..., description="Overall goal or objective of this plan")
    explanation: str = Field(default="", description="Concise rationale or explanation of the decomposition")
    steps: List[StepPlanContract] = Field(default_factory=list, description="Ordered/DAG-connected execution steps")
    priority: int = Field(default=50, description="Plan priority")
    constraints_preserved: List[str] = Field(default_factory=list, description="Explicit user constraints preserved in this plan")
    required_inputs: List[str] = Field(default_factory=list, description="Inputs required before execution can proceed")
    unresolved_ambiguities: List[str] = Field(default_factory=list, description="Unresolved ambiguities blocking safe execution")
    iteration_budget: int = Field(default=12, ge=1, le=50, description="Bounded recovery/iteration ceiling")
    termination_criteria: str = Field(default="", description="Explicit completion/termination criterion")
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
        """Adapts to declarative contracts.planner.PlannerOutput."""
        tasks: List[PlannedTask] = []
        for s in self.steps:
            ctx = dict(s.context)
            if s.expected_postconditions:
                ctx["expected_postconditions"] = s.expected_postconditions
            if s.verification_requirements:
                ctx["verification_requirements"] = s.verification_requirements
            if s.preconditions:
                ctx["preconditions"] = s.preconditions
            if s.expected_outputs:
                ctx["expected_outputs"] = s.expected_outputs
            ctx["recovery_eligible"] = bool(s.recovery_eligible)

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
        meta["plan_version"] = self.plan_version
        meta["iteration_budget"] = self.iteration_budget
        if self.termination_criteria:
            meta["termination_criteria"] = self.termination_criteria
        if self.constraints_preserved:
            meta["constraints_preserved"] = list(self.constraints_preserved)
        if self.required_inputs:
            meta["required_inputs"] = list(self.required_inputs)
        if self.unresolved_ambiguities:
            meta["unresolved_ambiguities"] = list(self.unresolved_ambiguities)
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
        """Adapts a legacy contracts.planner.PlannerOutput into PlanProposalContract."""
        steps: List[StepPlanContract] = []
        for t in output.tasks:
            ctx = dict(t.context) if t.context else {}
            postconditions = ctx.pop("expected_postconditions", [])
            verif_req = ctx.pop("verification_requirements", {})
            preconditions = ctx.pop("preconditions", [])
            expected_outputs = ctx.pop("expected_outputs", [])
            recovery_eligible = bool(ctx.pop("recovery_eligible", True))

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
                    preconditions=list(preconditions),
                    expected_outputs=list(expected_outputs),
                    expected_postconditions=postconditions,
                    verification_requirements=verif_req,
                    recovery_eligible=recovery_eligible,
                    resources=list(t.resources),
                    context=ctx,
                )
            )

        meta = dict(output.metadata) if output.metadata else {}
        clarification = meta.pop("clarification_requirements", None)
        plan_version = int(meta.pop("plan_version", 1) or 1)
        iteration_budget = int(meta.pop("iteration_budget", 12) or 12)
        raw_tc = meta.pop("termination_criteria", "")
        termination_criteria = str(raw_tc) if raw_tc is not None else ""
        constraints_preserved = list(meta.pop("constraints_preserved", []) or [])
        required_inputs = list(meta.pop("required_inputs", []) or [])
        unresolved_ambiguities = list(meta.pop("unresolved_ambiguities", []) or [])
        effective_task_id = task_id or meta.get("task_id", f"task_{output.plan_id}")

        return cls(
            plan_id=output.plan_id,
            plan_version=plan_version,
            task_id=effective_task_id,
            session_id=output.session_id,
            goal=output.goal,
            explanation=output.explanation,
            steps=steps,
            clarification_requirements=clarification,
            constraints_preserved=constraints_preserved,
            required_inputs=required_inputs,
            unresolved_ambiguities=unresolved_ambiguities,
            iteration_budget=iteration_budget,
            termination_criteria=termination_criteria,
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

