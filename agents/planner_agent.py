"""
PydanticAI-powered Planner Agent for Sam V2.
execution/agents/planner_agent.py

Responsibilities:
- Converts accepted user goals and context into structured, dependency-aware PlanProposalContract proposals.
- Enforces scoped context dependency injection via PlannerContext (zero raw credential leaks).
- Integrates with ToolRegistry to provide grounded tool catalogue to the LLM.
- Validates proposed DAG structures (cycle detection, unique step IDs, valid dependency references).
- Enforces strict architectural boundaries: The Planner NEVER executes tools, claims locks,
  authorizes actions, or mutates task state.
"""

from __future__ import annotations

import asyncio
import json
import uuid
import time
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Union

from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel

from contracts.agents.planning import PlanProposalContract, StepPlanContract
from core.cancellation.token import CancellationToken, CancellationError
from orchestration.planning.validator import PlanValidationError
from execution.tools.registry import ToolRegistry
from providers.llm.pydantic_ai_adapter import SamGatewayModel
from logs.logger import logger


# ---------------------------------------------------------------------------
# Scoped Dependency Injection Context
# ---------------------------------------------------------------------------

@dataclass
class PlannerContext:
    """
    Scoped contextual dependency injected into the PydanticAI Planner Agent.
    Strictly excludes raw provider credentials, database handles, and internal secrets.
    """
    task_id: str
    goal: str
    session_id: str = "default_session"
    turn_id: str = "default_turn"
    tool_catalogue: Optional[List[Dict[str, Any]]] = None
    capability_catalogue: Optional[List[Dict[str, Any]]] = None
    completed_steps: Optional[List[Dict[str, Any]]] = None
    constraints: Optional[Dict[str, Any]] = None
    clarification_response: Optional[str] = None
    previous_plan: Optional[Dict[str, Any]] = None
    reconciled_steps: Optional[List[Dict[str, Any]]] = None
    uncertain_steps: Optional[List[Dict[str, Any]]] = None
    observations: Optional[List[Dict[str, Any]]] = None
    remaining_work: Optional[List[Dict[str, Any]]] = None
    modification_context: Optional[Dict[str, Any]] = None
    privacy_restricted: bool = False
    max_iterations: int = 12
    priority: int = 50
    timeout: float = 30.0

    def get_tool_catalogue_summary(self) -> str:
        """Formats registered tool & capability schemas into a concise grounded description."""
        if not self.tool_catalogue:
            return "No registered tools explicitly available."
        lines = []
        for t in self.tool_catalogue:
            name = t.get("name", "")
            desc = t.get("description", "")
            domain = t.get("capability_domain")
            params = t.get("parameters", [])
            param_schemas = t.get("parameter_schemas")
            perm = t.get("permission_level", "SAFE")
            idem = t.get("idempotency_mode", "UNKNOWN")
            domain_tag = f", domain={domain}" if domain else ""
            if isinstance(param_schemas, dict) and param_schemas:
                sig_parts = []
                for pn, ps in param_schemas.items():
                    req_tag = "required" if ps.get("required") else "optional"
                    ptype = ps.get("type", "any")
                    enum_vals = ps.get("enum_values")
                    enum_str = f", enum={enum_vals}" if enum_vals else ""
                    sig_parts.append(f"{pn}: {ptype} ({req_tag}{enum_str})")
                lines.append(f"- {name} [{perm}, idem={idem}{domain_tag}]: {desc} | params: {', '.join(sig_parts)}")
            elif params:
                lines.append(f"- {name} [{perm}{domain_tag}]: {desc} (parameters: {params})")
            elif desc:
                lines.append(f"- {name} [{perm}{domain_tag}]: {desc}")
            else:
                lines.append(f"- {name} [{perm}{domain_tag}]")
        if self.capability_catalogue:
            cap_names = [f"{c.get('app_id')}({','.join(c.get('actions', [])[:6])})" for c in self.capability_catalogue]
            lines.append("Available App Capabilities: " + "; ".join(cap_names))
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Planner Agent Prompt Architecture
# ---------------------------------------------------------------------------

PLANNER_SYSTEM_INSTRUCTION = """You are SAM's Planner Agent.
Your objective is to decompose an accepted user task into a structured, dependency-aware execution proposal conforming strictly to PlanProposalContract.

REQUIRED OUTPUT CONTRACT (PlanProposalContract, extra fields forbidden):
- task_id (required string): Must match the provided Task ID.
- session_id (optional string): Session identifier if provided.
- goal (required string): Concise statement of the user goal.
- plan_id (optional string): Plan identifier.
- explanation (optional string): Brief rationale for the plan.
- steps (array of StepPlanContract objects; NEVER use "tasks" or "plan" as wrapper keys):
  Each StepPlanContract object (extra fields forbidden) contains:
  - step_id (required non-empty unique string, e.g. "step_1", "step_2")
  - goal (required non-empty string describing this step)
  - tool_name (optional string; MUST come strictly from the Registered Tool Catalogue)
  - tool_args (object mapping tool parameter names to values; empty {} if none)
  - dependencies (array of prerequisite step_id strings within this plan; empty [] for parallel independent steps)
  - expected_postconditions (array of observable post-condition strings for VerifierAgent)
- clarification_requirements (optional string or null): Populate ONLY when essential details are missing, ambiguous, or contradictory.
- Do NOT include undeclared fields or approval bypass flags (confirmed, bypass_approval, etc.).

CRITICAL ARCHITECTURAL CONSTRAINTS:
1. You are a planning agent ONLY. You NEVER execute tools, claim resource locks, authorize operations, or modify task state.
2. Every proposed step MUST have a unique non-empty step_id (e.g. 'step_1', 'step_2').
3. Dependencies must only reference preceding step_ids within this plan. Never create dependency cycles or reference non-existent steps.
4. Independent operations MUST have NO dependency between them so the scheduler can run them concurrently.
5. Only propose tools from the provided Registered Tools catalogue. Never fabricate tool names.
   To open or focus a desktop app (including WhatsApp, Spotify, Notepad, Calculator, Word, Excel, PowerPoint, Paint, VSCode), ALWAYS use 'desktop.open_app' with {"app_name": "<app>"} — NEVER '<app>.open' or bare '<app>'.
6. For each step, define explicit 'expected_postconditions' so that VerifierAgent can independently verify the effect.
7. If the request is ambiguous, contradictory, or lacks necessary information that cannot be safely inferred, populate 'clarification_requirements' and leave steps empty or non-mutating.
8. Output a single valid PlanProposalContract JSON object matching the schema.
"""


# ---------------------------------------------------------------------------
# PydanticAI Planner Agent Implementation
# ---------------------------------------------------------------------------

class PydanticAIPlannerAgent:
    """
    Canonical Planner Agent utilizing PydanticAI for typed agent execution,
    structured output validation, and scoped dependency injection.
    """

    agent_id: str = "PlannerAgent"

    def __init__(
        self,
        model: Optional[Model] = None,
        tool_registry: Optional[ToolRegistry] = None,
        max_retries: int = 2,
        call_runner: Optional[Any] = None,
    ):
        if model is None:
            from providers.llm.gateway import RoutingRole  # noqa: PLC0415
            self.model = SamGatewayModel(routing_role=RoutingRole.TASK_PLANNING)
        else:
            self.model = model
        self.tool_registry = tool_registry
        self.max_retries = max_retries
        self._call_runner = call_runner

        # Initialize PydanticAI Agent
        self.agent = Agent(
            self.model,
            system_prompt=PLANNER_SYSTEM_INSTRUCTION,
            deps_type=PlannerContext,
            output_type=PlanProposalContract,
            retries=self.max_retries,
        )

        # Wire Scoped Dependency Injection
        @self.agent.system_prompt
        def dynamic_context_prompt(ctx: RunContext[PlannerContext]) -> str:
            deps = ctx.deps
            sections = [
                f"Task ID: {deps.task_id}",
                f"Session ID: {deps.session_id}",
                f"Target Goal: {deps.goal}",
                f"\nRegistered Tool Catalogue:\n{deps.get_tool_catalogue_summary()}",
            ]
            if deps.completed_steps:
                sections.append(
                    f"\nPreviously Completed Verified Steps (Reuse/preserve unchanged work; do NOT repeat side effects):\n{json.dumps(deps.completed_steps, indent=2, default=str)}"
                )
            if deps.previous_plan:
                sections.append(
                    f"\nPrevious Validated Plan:\n{json.dumps(deps.previous_plan, indent=2, default=str)}"
                )
            if deps.reconciled_steps:
                sections.append(
                    f"\nStep Reconciliation Dispositions:\n{json.dumps(deps.reconciled_steps, indent=2, default=str)}"
                )
            if deps.uncertain_steps:
                sections.append(
                    f"\nUncertain Attempts (NEVER auto-repeat uncertain operations):\n{json.dumps(deps.uncertain_steps, indent=2, default=str)}"
                )
            if deps.observations:
                sections.append(
                    f"\nVerified Environmental Observations:\n{json.dumps(deps.observations, indent=2, default=str)}"
                )
            if deps.remaining_work:
                sections.append(
                    f"\nRemaining Work From Prior Plan:\n{json.dumps(deps.remaining_work, indent=2, default=str)}"
                )
            if deps.modification_context:
                sections.append(
                    f"\nModification Request Context:\n{json.dumps(deps.modification_context, indent=2, default=str)}"
                )
            if deps.constraints:
                sections.append(f"\nExecution Constraints:\n{json.dumps(deps.constraints, indent=2, default=str)}")
            if deps.clarification_response:
                sections.append(f"\nUser Clarification Response:\n{deps.clarification_response}")
            return "\n".join(sections)

    def build_tool_catalogue(self, goal: Optional[str] = None) -> List[Dict[str, Any]]:
        """Constructs a typed, unprivileged tool catalogue summary from ToolRegistry.

        Excludes unavailable tools and, when a goal is provided, prunes the
        catalogue via ToolRegistry.select_relevant_tools() to keep planner context tight.
        """
        if not self.tool_registry:
            return []
        if goal and hasattr(self.tool_registry, "select_relevant_tools"):
            candidate_tools = self.tool_registry.select_relevant_tools(goal)
        elif hasattr(self.tool_registry, "list_executable_tools"):
            candidate_tools = self.tool_registry.list_executable_tools()
        else:
            candidate_tools = self.tool_registry.list_tools()

        tools: List[Dict[str, Any]] = []
        for tool in candidate_tools:
            if hasattr(tool, "to_catalogue_entry") and callable(tool.to_catalogue_entry):
                entry = tool.to_catalogue_entry()
                if isinstance(entry, dict):
                    tools.append(entry)
                    continue
            name = getattr(tool, "name", str(tool))
            desc = getattr(tool, "description", "")
            schema = getattr(tool, "input_schema", None)
            params: List[str] = []
            param_schemas: Dict[str, Dict[str, Any]] = {}
            if schema and hasattr(schema, "parameters") and isinstance(schema.parameters, dict):
                params = list(schema.parameters.keys())
                for pn, pdef in schema.parameters.items():
                    param_schemas[pn] = {
                        "type": getattr(pdef, "type", None) or getattr(pdef, "type_name", "string"),
                        "required": bool(getattr(pdef, "required", False)),
                        "enum_values": list(getattr(pdef, "enum_values", None) or []),
                        "default": getattr(pdef, "default", None),
                    }
            perm_raw = getattr(tool, "permission_level", "SAFE")
            perm = getattr(perm_raw, "value", str(perm_raw))
            idem_raw = getattr(tool, "idempotency_mode", "UNKNOWN")
            idem = getattr(idem_raw, "value", str(idem_raw))
            tools.append({
                "name": name,
                "description": desc,
                "parameters": params,
                "parameter_schemas": param_schemas,
                "permission_level": perm,
                "idempotency_mode": idem,
                "required_resources": list(getattr(tool, "required_resources", None) or []),
            })
        return tools

    def expand_tool_catalogue(self) -> List[Dict[str, Any]]:
        """Returns the full currently-executable tool catalogue when pruned discovery needs expansion."""
        return self.build_tool_catalogue(goal=None)

    @staticmethod
    def build_capability_catalogue() -> List[Dict[str, Any]]:
        """Reads registered application capabilities read-only from CapabilityRegistry."""
        try:
            from capabilities.registry import get_capability_registry  # noqa: PLC0415
            reg = get_capability_registry()
            caps = reg.list_capabilities() if hasattr(reg, "list_capabilities") else []
            out: List[Dict[str, Any]] = []
            for cap in caps:
                app_id = getattr(cap, "app_name", "") or getattr(cap, "app_id", "") or getattr(cap, "display_name", "")
                raw_actions = getattr(cap, "actions", None) or getattr(cap, "supported_actions", None) or {}
                actions = list(raw_actions.keys()) if isinstance(raw_actions, dict) else list(raw_actions)
                if app_id:
                    out.append({"app_id": str(app_id), "actions": [str(a) for a in actions]})
            return out
        except Exception:
            return []

    async def plan(
        self,
        context: PlannerContext,
        cancellation_token: Optional[CancellationToken] = None,
        timeout: Optional[float] = None,
    ) -> PlanProposalContract:
        """
        Asynchronously produces a validated PlanProposalContract proposal.
        """
        if cancellation_token:
            cancellation_token.throw_if_cancelled()

        # Populate tool & capability catalogues if not already set (fall back to full executable catalogue if pruned empty!)
        if self.tool_registry and not context.tool_catalogue:
            pruned = self.build_tool_catalogue(goal=context.goal)
            context.tool_catalogue = pruned if pruned else self.expand_tool_catalogue()
        if not context.capability_catalogue:
            context.capability_catalogue = self.build_capability_catalogue()

        timeout_s = timeout or context.timeout or 30.0
        user_prompt = f"Decompose this goal into a structured execution plan: '{context.goal}'"

        logger.info(
            f"[PlannerAgent] Planning goal for task '{context.task_id}': '{context.goal}' "
            f"(tools={len(context.tool_catalogue or [])}, capabilities={len(context.capability_catalogue or [])})"
        )

        try:
            run_task = self.agent.run(user_prompt, deps=context)
            result = await asyncio.wait_for(run_task, timeout=timeout_s)

            plan = result.output
            if not isinstance(plan, PlanProposalContract):
                raise PlanValidationError(f"Expected PlanProposalContract, got {type(plan).__name__}")

            # Enforce authoritative identity linkage
            plan.task_id = context.task_id
            plan.session_id = context.session_id

            # Deterministic DAG Invariant Validation
            valid, dag_errors = plan.validate_dag()
            if not valid:
                err_msg = f"Plan proposal violates DAG invariants: {'; '.join(dag_errors)}"
                logger.warning(f"[PlannerAgent] {err_msg}")
                raise PlanValidationError(err_msg)

            # Enforce registry grounding on all model-proposed tool names before returning
            if self.tool_registry is not None:
                for st in plan.steps:
                    if st.tool_name:
                        # Normalize common capability-action alias '<app>.open' -> 'desktop.open_app' when registered.
                        raw_tn = str(st.tool_name).strip().lower()
                        if raw_tn.endswith(".open") and raw_tn != "browser.open":
                            app_cand = raw_tn[:-5].strip()
                            if app_cand in (
                                "whatsapp", "spotify", "notepad", "calculator", "vscode",
                                "word", "excel", "powerpoint", "paint", "cmd", "powershell", "file_explorer",
                            ):
                                _open_tool = (
                                    self.tool_registry.get("desktop.open_app")
                                    if hasattr(self.tool_registry, "get")
                                    else None
                                )
                                if _open_tool is not None:
                                    st.tool_name = "desktop.open_app"
                                    if not isinstance(st.tool_args, dict):
                                        st.tool_args = {}
                                    st.tool_args.setdefault("app_name", app_cand)
                        resolved = None
                        if hasattr(self.tool_registry, "get"):
                            resolved = self.tool_registry.get(st.tool_name)
                        if resolved is None and hasattr(self.tool_registry, "resolve"):
                            resolved = self.tool_registry.resolve(st.tool_name)
                        if resolved is None and not (hasattr(self.tool_registry, "contains") and self.tool_registry.contains(st.tool_name)):
                            raise PlanValidationError(
                                f"Planner proposed unregistered tool '{st.tool_name}' in step '{st.step_id}'."
                            )
                    # Reject/strip fabricated placeholder repository paths so steps bind verified dependency outputs.
                    if st.tool_name == "terminal.git_inspect" and isinstance(st.tool_args, dict):
                        rp = str(st.tool_args.get("repo_path") or "").strip().lower()
                        if rp and (
                            "path/to/" in rp
                            or rp.startswith("<")
                            or "your_project" in rp
                            or "example" in rp
                        ):
                            if st.dependencies:
                                st.tool_args.pop("repo_path", None)
                            else:
                                raise PlanValidationError(
                                    f"Planner proposed fabricated placeholder repo_path '{st.tool_args.get('repo_path')}' in step '{st.step_id}'."
                                )

            logger.info(
                f"[PlannerAgent] Plan '{plan.plan_id}' generated successfully with {len(plan.steps)} steps."
            )
            return plan

        except asyncio.TimeoutError:
            err_msg = f"Planner timed out after {timeout_s}s"
            logger.error(f"[PlannerAgent] {err_msg}")
            raise TimeoutError(err_msg)
        except CancellationError:
            logger.info(f"[PlannerAgent] Planning cancelled for task '{context.task_id}'")
            raise
        except PlanValidationError:
            raise
        except Exception as exc:
            logger.error(f"[PlannerAgent] Planning execution exception: {exc}")
            raise

    def plan_sync(
        self,
        context: PlannerContext,
        cancellation_token: Optional[CancellationToken] = None,
        timeout: Optional[float] = None,
    ) -> PlanProposalContract:
        """
        Synchronous execution bridge for thread-based orchestration callers
        backed by BoundedAgentCallRunner with cooperative cancellation and timeout.
        """
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", False):
            raise CancellationError("PlannerAgent planning cancelled before invocation")
        from agents._concurrency import get_agent_call_runner  # noqa: PLC0415

        runner = self._call_runner or get_agent_call_runner()
        timeout_s = float(timeout or getattr(context, "timeout", 30.0) or 30.0)
        return runner.run_coro_sync(
            lambda: self.plan(context, cancellation_token, timeout),
            timeout_s=timeout_s,
            cancellation_token=cancellation_token,
            operation_name="PlannerAgent.plan_sync",
        )


# Backward compatibility alias
PlannerAgent = PydanticAIPlannerAgent

_GLOBAL_PLANNER_AGENT: Optional[PydanticAIPlannerAgent] = None


def get_planner_agent() -> PydanticAIPlannerAgent:
    """Returns the process-level PlannerAgent singleton."""
    global _GLOBAL_PLANNER_AGENT
    if _GLOBAL_PLANNER_AGENT is None:
        _GLOBAL_PLANNER_AGENT = PydanticAIPlannerAgent()
    return _GLOBAL_PLANNER_AGENT


def set_planner_agent(agent: Optional[PydanticAIPlannerAgent]) -> None:
    """Sets or clears the process-level PlannerAgent singleton."""
    global _GLOBAL_PLANNER_AGENT
    _GLOBAL_PLANNER_AGENT = agent


def reset_planner_agent() -> None:
    """Clears the process-level PlannerAgent singleton (for test isolation)."""
    global _GLOBAL_PLANNER_AGENT
    _GLOBAL_PLANNER_AGENT = None


__all__ = [
    "PlannerContext",
    "PydanticAIPlannerAgent",
    "PlannerAgent",
    "PLANNER_SYSTEM_INSTRUCTION",
    "get_planner_agent",
    "set_planner_agent",
    "reset_planner_agent",
]

