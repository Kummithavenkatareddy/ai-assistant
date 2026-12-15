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

            # Enforce forbidden security/approval/verification/capability flags on EVERY initial & replacement plan
            for mapping in (task.context or {}, task.tool_args or {}):
                if isinstance(mapping, dict):
                    self._scan_forbidden_keys(mapping, task.task_id)

            # Validate tool registration and required/typed/enum parameters
            if task.tool_name:
                if self.tool_registry is not None:
                    tool_obj = None
                    if hasattr(self.tool_registry, "get"):
                        tool_obj = self.tool_registry.get(task.tool_name)
                    elif hasattr(self.tool_registry, "has_tool") and self.tool_registry.has_tool(task.tool_name):
                        tool_obj = getattr(self.tool_registry, "get_tool", lambda _: None)(task.tool_name)
                    if tool_obj is None and hasattr(self.tool_registry, "resolve"):
                        try:
                            tool_obj = self.tool_registry.resolve(task.tool_name)
                        except Exception:
                            tool_obj = None

                    if tool_obj is None:
                        is_registered = False
                        if hasattr(self.tool_registry, "contains"):
                            is_registered = self.tool_registry.contains(task.tool_name)
                        elif hasattr(self.tool_registry, "has_tool"):
                            is_registered = self.tool_registry.has_tool(task.tool_name)
                        if not is_registered:
                            raise PlanValidationError(f"Task '{task.task_id}' references unknown tool: '{task.tool_name}'")

                    if tool_obj is not None:
                        from contracts.tool import check_tool_availability

                        avail_ok, avail_reason = check_tool_availability(tool_obj)
                        if not avail_ok:
                            raise PlanValidationError(
                                f"Task '{task.task_id}' uses currently unavailable tool '{task.tool_name}': {avail_reason}"
                            )

                    # Check schema required, typed, and enum parameters if available
                    if tool_obj and hasattr(tool_obj, "input_schema") and tool_obj.input_schema:
                        schema = tool_obj.input_schema
                        params = getattr(schema, "parameters", {})
                        if isinstance(params, dict):
                            alias_map = {
                                "app_name": ("target", "app", "application"),
                                "path": ("file_path", "filepath", "file"),
                                "query": ("q", "search_query", "song", "track"),
                                "recipient": ("contact", "to", "name"),
                                "message": ("text", "body", "content"),
                                "command": ("cmd",),
                                "url": ("link", "target"),
                            }
                            for p_name, p_def in params.items():
                                present = p_name in task.tool_args or any(a in task.tool_args for a in alias_map.get(p_name, ()))
                                if getattr(p_def, "required", False) and not present and getattr(p_def, "default", None) is None:
                                    raise PlanValidationError(
                                        f"Task '{task.task_id}' missing required parameter '{p_name}' for tool '{task.tool_name}'"
                                    )
                                if p_name in task.tool_args:
                                    val = task.tool_args[p_name]
                                    # Allow dependency substitution templates like "{{step_1.output}}"
                                    if isinstance(val, str) and "{{" in val and "}}" in val:
                                        continue
                                    expected_type = str(getattr(p_def, "type", None) or getattr(p_def, "type_name", "") or "").lower()
                                    if val is not None:
                                        if expected_type in ("string", "str") and not isinstance(val, str):
                                            raise PlanValidationError(
                                                f"Task '{task.task_id}' parameter '{p_name}' must be string, got {type(val).__name__}"
                                            )
                                        if expected_type in ("integer", "int") and (isinstance(val, bool) or not isinstance(val, int)):
                                            raise PlanValidationError(
                                                f"Task '{task.task_id}' parameter '{p_name}' must be int, got {type(val).__name__}"
                                            )
                                        if expected_type in ("boolean", "bool") and not isinstance(val, bool):
                                            raise PlanValidationError(
                                                f"Task '{task.task_id}' parameter '{p_name}' must be bool, got {type(val).__name__}"
                                            )
                                        enum_vals = getattr(p_def, "enum_values", None)
                                        if enum_vals and val not in enum_vals:
                                            raise PlanValidationError(
                                                f"Task '{task.task_id}' parameter '{p_name}'={val!r} not in allowed values {enum_vals}"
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

        # Step 2b: Semantic Goal-Coverage Validation for Web Research / Extraction Goals
        # Bare navigation-only plans (browser.open) cannot satisfy multi-step extraction/research/filter goals.
        try:
            from capabilities.browser.url_normalizer import browser_goal_requires_extraction
            if browser_goal_requires_extraction(plan.goal):
                step_tools = [str(t.tool_name or "").strip().lower() for t in plan.tasks if t.tool_name]
                nav_only_tools = {"browser.open", "browser.navigate"}
                has_non_nav_browser = any(tn not in nav_only_tools for tn in step_tools)
                if step_tools and not has_non_nav_browser:
                    raise PlanValidationError(
                        f"Plan for extraction/research goal omits required extraction or autonomous execution steps "
                        f"(proposed navigation-only tools: {step_tools})."
                    )
        except PlanValidationError:
            raise
        except Exception:
            pass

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

                # Inherit required_resources & permission_level from registered tool if not set
                task_res = list(ptask.resources)
                eff_perm = ptask.permission_level
                if ptask.tool_name and self.tool_registry:
                    tool_obj = self.tool_registry.get(ptask.tool_name) if hasattr(self.tool_registry, "get") else None
                    if tool_obj is None and hasattr(self.tool_registry, "resolve"):
                        try:
                            tool_obj = self.tool_registry.resolve(ptask.tool_name)
                        except Exception:
                            tool_obj = None
                    if tool_obj is not None:
                        from contracts.schemas import PermissionLevel

                        raw_res = getattr(tool_obj, "required_resources", None)
                        if not task_res and isinstance(raw_res, (list, tuple, set)):
                            task_res = [str(r) for r in raw_res]
                        t_perm = getattr(tool_obj, "permission_level", None)
                        if isinstance(t_perm, PermissionLevel):
                            eff_perm = t_perm.value
                        elif isinstance(t_perm, str) and t_perm.strip():
                            eff_perm = t_perm.strip()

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
                    permission_level=eff_perm,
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

    _FORBIDDEN_STEP_META_KEYS = frozenset({
        "confirmed", "_confirmed", "approved", "is_confirmed", "is_approved",
        "bypass_approval", "bypass_permission", "skip_confirmation",
        "skip_recipient_check", "trusted_override", "force_safe",
        "tool_verified", "skip_verification", "bypass_verification",
        "assume_verified", "force_verified", "trust_execution",
        "tool_reported_verified", "capability", "_capability",
    })

    def _scan_forbidden_keys(self, mapping: Any, task_id: str) -> None:
        if isinstance(mapping, dict):
            for k, v in mapping.items():
                if str(k).lower() in self._FORBIDDEN_STEP_META_KEYS and v is not False and v is not None:
                    raise PlanValidationError(
                        f"Security violation: step '{task_id}' contains forbidden key '{k}'."
                    )
                self._scan_forbidden_keys(v, task_id)
        elif isinstance(mapping, (list, tuple)):
            for item in mapping:
                self._scan_forbidden_keys(item, task_id)

    def validate_replacement(
        self,
        plan: Union[PlannerOutput, PlanProposalContract],
        *,
        expected_task_id: Optional[str] = None,
        reconciled_steps: Optional[List[Dict[str, Any]]] = None,
        uncertain_steps: Optional[List[Dict[str, Any]]] = None,
        prior_plan_data: Optional[Dict[str, Any]] = None,
    ) -> TaskGraph:
        """Validates a replacement proposal against DAG, schema, identity, uncertainty, and stale-ref rules."""
        if expected_task_id and isinstance(plan, PlanProposalContract):
            if plan.task_id and plan.task_id != expected_task_id and not str(plan.task_id).startswith(f"task_{expected_task_id}"):
                raise PlanValidationError(
                    f"Replacement plan task_id '{plan.task_id}' conflicts with target task '{expected_task_id}'."
                )

        if isinstance(plan, PlanProposalContract):
            if plan.clarification_requirements and not plan.steps:
                raise PlanValidationError(
                    f"Clarification required before replacement planning: {plan.clarification_requirements}"
                )

        uncertain_ids = {
            str(u.get("step_id") or u.get("child_task_id") or "")
            for u in (uncertain_steps or [])
            if isinstance(u, dict)
        } - {""}
        uncertain_tools = {
            str(u.get("tool_name") or "")
            for u in (uncertain_steps or [])
            if isinstance(u, dict) and u.get("tool_name")
        }

        reconciled_by_step = {
            str(r.get("step_id") or ""): r
            for r in (reconciled_steps or [])
            if isinstance(r, dict) and r.get("step_id")
        }
        prior_obs_ids: Set[str] = set()
        prior_steps_by_sid: Dict[str, Dict[str, Any]] = {}
        if isinstance(prior_plan_data, dict):
            prior_id_to_sid: Dict[str, str] = {}
            for st in prior_plan_data.get("tasks") or []:
                if isinstance(st, dict):
                    tid = str(st.get("task_id") or "")
                    sid = str(st.get("step_id") or tid)
                    if tid:
                        prior_id_to_sid[tid] = sid
                    if sid:
                        prior_steps_by_sid[sid] = st
            for st in prior_plan_data.get("tasks") or []:
                if isinstance(st, dict):
                    ctx = st.get("input_context") or {}
                    if isinstance(ctx, dict) and ctx.get("observation_id"):
                        prior_obs_ids.add(str(ctx["observation_id"]))

        graph = self.validate(plan)
        seen_signatures: Set[tuple] = set()

        for node in graph.get_all_tasks():
            raw_ctx = node.input_context if isinstance(node.input_context, dict) else {}
            raw_args = node.tool_arguments if isinstance(node.tool_arguments, dict) else {}
            for mapping in (raw_ctx, raw_args):
                for k, v in mapping.items():
                    if str(k).lower() in self._FORBIDDEN_STEP_META_KEYS and v is not False and v is not None:
                        raise PlanValidationError(
                            f"Security violation: replacement step '{node.task_id}' contains forbidden key '{k}'."
                        )

            step_ref = str(node.step_id or node.task_id)
            rec = reconciled_by_step.get(step_ref) or reconciled_by_step.get(node.task_id)
            if rec and str(rec.get("disposition", "")).upper() == "BLOCKED_BY_UNCERTAINTY":
                raise PlanValidationError(
                    f"Unsafe uncertainty reuse: step '{step_ref}' has unknown outcome and cannot be re-planned."
                )
            if step_ref in uncertain_ids or node.tool_name in uncertain_tools:
                if rec is None or str(rec.get("disposition", "")).upper() != "PRESERVE":
                    raise PlanValidationError(
                        f"Unsafe uncertainty reuse: step '{node.task_id}' duplicates uncertain operation '{node.tool_name}'."
                    )

            # Reject stale browser element / observation references on non-preserved steps
            is_preserved = bool(rec and str(rec.get("disposition", "")).upper() == "PRESERVE" and rec.get("verified"))
            if not is_preserved:
                if raw_args.get("element_ref") and str(raw_args.get("element_ref")).startswith("stale"):
                    raise PlanValidationError(f"Step '{node.task_id}' uses stale browser element reference.")
                obs_ref = raw_args.get("observation_ref") or raw_ctx.get("observation_ref")
                if obs_ref and (str(obs_ref) in prior_obs_ids or str(obs_ref).lower().startswith("stale")):
                    raise PlanValidationError(
                        f"Step '{node.task_id}' references stale prior-plan observation '{obs_ref}'."
                    )

            # Reject forged or invalid preserved completed-step references/markers
            pres_src = raw_ctx.get("preserved_from_step_id")
            if raw_ctx.get("preserved_verified") is True or pres_src:
                src_key = str(pres_src or step_ref)
                src_rec = reconciled_by_step.get(src_key)
                if not src_rec or not src_rec.get("verified") or str(src_rec.get("disposition", "")).upper() != "PRESERVE":
                    raise PlanValidationError(
                        f"Step '{node.task_id}' references non-verified or non-preservable completed step '{src_key}'."
                    )
                if node.tool_name and str(src_rec.get("tool_name") or "") and node.tool_name != str(src_rec.get("tool_name") or ""):
                    raise PlanValidationError(
                        f"Step '{node.task_id}' tool '{node.tool_name}' mismatches preserved step '{src_key}' tool '{src_rec.get('tool_name')}'."
                    )
                if dict(raw_args) != dict(src_rec.get("parameters") or {}):
                    raise PlanValidationError(
                        f"Step '{node.task_id}' altered parameters cannot reuse preserved verification from '{src_key}'."
                    )
                # Changed upstream dependency invalidates downstream preserved state
                for dep_id in (node.dependencies or []):
                    dep_node = graph.get_task(dep_id)
                    dep_sid = str(getattr(dep_node, "step_id", None) or dep_id)
                    dep_rec = reconciled_by_step.get(dep_sid)
                    if dep_rec and str(dep_rec.get("disposition", "")).upper() != "PRESERVE":
                        raise PlanValidationError(
                            f"Step '{node.task_id}' depends on non-preserved upstream step '{dep_sid}'."
                        )

            # Reject contradictory duplicate non-idempotent side effects in same replacement plan
            if node.tool_name in ("whatsapp.send_message", "files.delete", "terminal.execute"):
                sig = (node.tool_name, tuple(sorted((str(k), repr(v)) for k, v in raw_args.items())))
                if sig in seen_signatures:
                    raise PlanValidationError(
                        f"Contradictory duplicate side-effect step detected for '{node.tool_name}' in '{node.task_id}'."
                    )
                seen_signatures.add(sig)

        return graph
