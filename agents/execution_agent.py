"""
Execution Agent implementation for Sam V2 Multi-Agent Architecture.
execution/agents/execution_agent.py

Phase 5: Executor Agent Architecture, Reliable Tool Execution & PydanticAI Integration.
Conforms strictly to contracts.agents.executor.IExecutionAgent while integrating
Phase 1 versioned execution contracts (StepExecutionRequest, StepExecutionReport, ExecutionOutcome)
and Phase 3 PydanticAI structured output reasoning.

Core Responsibilities:
1. Receives validated StepExecutionRequest from Orchestrator / Scheduler.
2. Validates execution request integrity (task_id, step_id, attempt_id, plan version, deadlines, cancellation).
3. Inspects scoped context (ExecutorContext) and available registered tools from ToolRegistry.
4. Selects appropriate registered tool via deterministic matching or bounded PydanticAI reasoning.
5. Deterministically validates tool parameters against tool input schema before execution.
6. Dispatches actions strictly through ToolCallingLayer and AgentHarness.
7. Respects permissions, approvals, capabilities, and resource locks.
8. Distinguishes SUCCEEDED, FAILED, and OUTCOME_UNKNOWN (never blind retries OUTCOME_UNKNOWN).
9. Records traceable execution evidence for independent read-only verification by VerifierAgent.
10. Emits standardized EXECUTOR_* system events for telemetry and UI observability.

Architectural Invariant:
The Executor is an execution worker, NOT an independent autonomous authority.
Operates with is_authorization = False; never directly mutates OS/hardware without passing
through the canonical ToolCallingLayer and ApprovalManager boundary.
"""

from __future__ import annotations

import copy
import hashlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Set, Tuple, Callable

from pydantic import BaseModel, Field, field_validator

from logs.logger import logger
from contracts.agents.executor import IExecutionAgent
from contracts.agents.execution import (
    StepExecutionRequest,
    StepExecutionReport,
    ExecutionOutcome,
)
from contracts.action_result import ActionResult, ExecutionStatus
from contracts.task_state import FailureClassification
from execution.tools.base import BaseTool
from contracts.action_schema import (
    UnknownToolError,
    UnknownOperationError,
    MalformedArgumentsError,
    StaleObservationError,
    TaskMismatchError,
    PermissionDeniedError,
)
from orchestration.task_graph.task import Task
from interaction.sessions.context import TaskContext
from core.cancellation.token import CancellationToken, CancellationError
from agents._concurrency import AgentCapacityExceededError, get_agent_call_runner
from events.state import emit_event
from core.system_events.event_types import SystemEventType
from core.system_events.event import SystemEvent
from execution.tools.registry import ToolRegistry, get_tool_registry
from execution.tools.calling_layer import ToolCallingLayer, validate_caller_security
from providers.llm.pydantic_ai_adapter import SamGatewayModel, sanitize_planner_error


# ==============================================================================
# 1. Scoped Execution Context & Prompts
# ==============================================================================

@dataclass
class ExecutorContext:
    """
    Scoped execution context package for an assigned plan step.
    Contains ONLY information required for execution:
    - Step and plan constraints
    - Prerequisite step results
    - Verified observations
    - Registered tool catalogue
    - Deadline and cancellation state
    Does NOT contain full conversation history or unverified instructions.
    """
    task_id: str
    step_id: str
    attempt_id: str = ""
    plan_id: str = "plan_default"
    plan_version: str = "1.0.0"
    assigned_step: Dict[str, Any] = field(default_factory=dict)
    registered_tools: List[Dict[str, Any]] = field(default_factory=list)
    prerequisite_outputs: Dict[str, Any] = field(default_factory=dict)
    verified_observations: List[Dict[str, Any]] = field(default_factory=list)
    context_boundaries: Dict[str, Any] = field(default_factory=dict)
    deadline: Optional[float] = None
    cancellation_token: Optional[CancellationToken] = None
    session_id: str = "default_session"
    correlation_id: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


class ToolSelectionProposal(BaseModel):
    """
    Typed structured proposal produced by model-assisted tool selection.
    Must pass deterministic validation against ToolRegistry before invocation.
    """
    tool_name: str = Field(..., description="Authoritative registered tool identifier")
    operation: str = Field(default="", description="Specific tool operation if applicable")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Tool input arguments")
    reasoning: str = Field(default="", description="Technical rationale for selection")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Selection confidence")
    missing_information: Optional[str] = Field(default=None, description="Missing parameters if blocked")

    model_config = {
        "extra": "forbid",
        "frozen": False,
    }

    @field_validator("arguments")
    @classmethod
    def reject_untrusted_caller_flags(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        """SECURITY INVARIANT: Recursively rejects caller/model-supplied approval bypass flags."""
        from contracts.agents.execution import _FORBIDDEN_CALLER_FLAGS, _find_forbidden_key

        hit = _find_forbidden_key(v, _FORBIDDEN_CALLER_FLAGS)
        if hit:
            raise ValueError(
                f"Security violation: Model or caller supplied forbidden parameter '{hit}'. "
                "Approvals must be issued solely by ApprovalManager."
            )
        return v


EXECUTOR_SYSTEM_PROMPT = """You are SAM's Executor Agent (v1.0.0).
Your sole purpose is to interpret assigned plan steps, select appropriate registered tools,
and prepare validated structured parameters for execution.

CRITICAL ARCHITECTURAL CONSTRAINTS:
1. You are an execution worker, NOT an independent autonomous authority.
2. You operate strictly with is_authorization = False. You CANNOT authorize actions, issue capabilities, or bypass approvals.
3. You can ONLY select tools from the provided registered tools catalogue. NEVER invent tool names or operations.
4. You must format arguments to match the tool's input schema exactly.
5. You must NEVER supply approval or confirmation bypass flags (such as confirmed=True, bypass_approval=True).
6. If required information is missing or the assigned step cannot be satisfied by registered tools, state it clearly in missing_information.
"""


# ==============================================================================
# 2. Hardened Executor Agent Implementation
# ==============================================================================

class PydanticAIExecutionAgent(IExecutionAgent):
    """
    Authoritative Executor Agent combining PydanticAI bounded reasoning with
    deterministic validation, ToolRegistry catalog lookup, and ToolCallingLayer execution.
    """

    def __init__(
        self,
        agent_id: str = "ExecutionAgent",
        registry: Optional[ToolRegistry] = None,
        calling_layer: Optional[ToolCallingLayer] = None,
        model_manager: Optional[Any] = None,
        event_sink: Optional[Callable[[SystemEvent], None]] = None,
        mock_inference: Optional[Callable] = None,
        model: Optional[Any] = None,
        call_runner: Optional[Any] = None,
    ) -> None:
        self.agent_id = agent_id
        self._registry = registry
        self._calling_layer = calling_layer
        self.event_sink = event_sink
        self.mock_inference = mock_inference
        self._call_runner = call_runner

        # Wire PydanticAI gateway model (allow optional TestModel/FunctionModel override)
        from providers.llm.gateway import RoutingRole  # noqa: PLC0415
        self._gateway_model = SamGatewayModel(
            model_manager=model_manager,
            model_name="sam_gateway_executor",
            mock_inference=mock_inference,
            routing_role=RoutingRole.EXECUTION_STEP,
        )
        self._model = model or self._gateway_model

    @property
    def model(self) -> Any:
        return self._model

    @property
    def registry(self) -> ToolRegistry:
        if self._registry is None:
            self._registry = get_tool_registry()
        return self._registry

    @property
    def calling_layer(self) -> ToolCallingLayer:
        if self._calling_layer is None:
            self._calling_layer = ToolCallingLayer(registry=self.registry)
        return self._calling_layer

    def _emit_event(
        self,
        event_type: SystemEventType,
        payload: Dict[str, Any],
        task_id: Optional[str] = None,
        step_id: Optional[str] = None,
        attempt_id: Optional[str] = None,
        session_id: str = "default_session",
        correlation_id: Optional[str] = None,
    ) -> None:
        """Emits structured observability events to EventBus and optional event_sink."""
        full_payload = {
            "agent": self.agent_id,
            "task_id": task_id,
            "step_id": step_id,
            "attempt_id": attempt_id,
            "timestamp": time.time(),
            **payload,
        }
        try:
            emit_event(event_type.value, full_payload)
        except Exception as e:
            logger.debug(f"[ExecutionAgent] emit_event exception: {e}")

        if self.event_sink is not None:
            try:
                evt = SystemEvent.create(
                    event_type=event_type,
                    payload=full_payload,
                    session_id=session_id,
                    task_id=task_id,
                    correlation_id=correlation_id,
                    source=self.agent_id,
                )
                self.event_sink(evt)
            except Exception as e:
                logger.debug(f"[ExecutionAgent] event_sink exception: {e}")

    # --------------------------------------------------------------------------
    # Request Validation
    # --------------------------------------------------------------------------

    def validate_execution_request(
        self,
        request: StepExecutionRequest,
        context: Optional[ExecutorContext] = None,
        current_task_id: Optional[str] = None,
        known_plan_versions: Optional[Set[str]] = None,
    ) -> None:
        """
        Validates request bindings and safety invariants:
        - Non-empty task_id, step_id, attempt_id
        - Rejection of cross-task execution
        - Rejection of stale plan versions
        - Rejection of expired execution deadlines
        - Rejection of untrusted caller-supplied authorization flags
        - Freshness check for observation references
        """
        if not request.task_id or not str(request.task_id).strip():
            raise ValueError("Execution request missing canonical task_id.")

        if not request.step_id or not str(request.step_id).strip():
            raise ValueError("Execution request missing target step_id.")

        if not request.attempt_id or not str(request.attempt_id).strip():
            raise ValueError("Execution request missing attempt_id.")

        # Cross-task execution rejection
        expected_tid = current_task_id or (context.task_id if context else None)
        if expected_tid and request.task_id != expected_tid:
            raise TaskMismatchError(action_task_id=request.task_id, active_task_id=expected_tid)

        # Stale plan version rejection
        if known_plan_versions and request.plan_version not in known_plan_versions:
            raise ValueError(
                f"Stale plan version '{request.plan_version}' rejected. Active versions: {known_plan_versions}"
            )

        # Persisted parent / plan identity verification (WP0)
        parent_id = (request.metadata or {}).get("parent_task_id") or (context.metadata.get("parent_task_id") if context else None)
        if parent_id:
            try:
                from persistence.task_state_store import TaskStateStore
                store = TaskStateStore.get_instance()
                parent_state = store.get_canonical_task(str(parent_id))
                if parent_state is not None:
                    if parent_state.status in ("CANCELLED", "FAILED", "COMPLETED", "EXPIRED", "PARTIALLY_COMPLETED"):
                        raise ValueError(
                            f"Cannot execute step for non-active parent task '{parent_id}' (status={parent_state.status})."
                        )
                    if request.session_id and parent_state.session_id and request.session_id != parent_state.session_id:
                        raise ValueError(
                            f"Session mismatch between parent task '{parent_id}' ({parent_state.session_id}) and step ({request.session_id})."
                        )
                latest_plan = store.get_latest_task_plan(str(parent_id))
                if latest_plan is not None:
                    if request.plan_id and str(latest_plan.get("plan_id")) != str(request.plan_id):
                        raise ValueError(
                            f"Plan mismatch: step plan_id='{request.plan_id}' != latest '{latest_plan.get('plan_id')}'."
                        )
                    if request.plan_version and str(latest_plan.get("version")) != str(request.plan_version):
                        raise ValueError(
                            f"Plan version mismatch: step plan_version='{request.plan_version}' != latest '{latest_plan.get('version')}'."
                        )
            except ValueError:
                raise
            except Exception as id_err:
                logger.debug(f"[ExecutionAgent] Persisted identity lookup note: {id_err}")

        # Execution deadline check
        eff_deadline = request.cancellation_deadline or (context.deadline if context else None)
        if eff_deadline is not None and time.time() > eff_deadline:
            raise TimeoutError(
                f"Execution deadline has expired for task '{request.task_id}' step '{request.step_id}'."
            )

        # Fail-closed caller authorization flag validation
        validate_caller_security(
            arguments=request.parameters,
            action_metadata=request.metadata,
            context_metadata=context.metadata if context else None,
        )

        # Observation reference freshness check
        if request.observation_ref and context and context.verified_observations:
            valid_obs_ids = {
                o.get("observation_id") for o in context.verified_observations
                if isinstance(o, dict) and o.get("observation_id")
            }
            if valid_obs_ids and request.observation_ref not in valid_obs_ids:
                latest_obs = list(valid_obs_ids)[-1]
                raise StaleObservationError(
                    action_obs_ref=request.observation_ref,
                    active_obs_ref=latest_obs,
                )

    # --------------------------------------------------------------------------
    # Tool Selection & Argument Validation
    # --------------------------------------------------------------------------

    def select_and_prepare_tool(
        self,
        request: StepExecutionRequest,
        context: Optional[ExecutorContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Tuple[BaseTool, str, Dict[str, Any]]:
        """
        Resolves the appropriate registered tool from ToolRegistry and validates arguments.
        Tries deterministic matching first; falls back to bounded model selection if ambiguous.
        Never permits the model to invent an unregistered tool.
        """
        target_name = (request.tool_name or "").strip()
        reg = self.registry

        # 1. Direct registry lookup
        tool = reg.get(target_name)
        resolved_op = ""

        # 2. Direct alias lookup if not directly registered
        if tool is None:
            alias_target = reg.ALIAS_MAP.get(target_name)
            if alias_target:
                tool = reg.get(alias_target)

        # 3. Check for compound notation (e.g. spotify.search)
        if tool is None and "." in target_name:
            domain, op = target_name.split(".", 1)
            mapped_alias = reg.ALIAS_MAP.get(f"{domain}.{op}") or reg.ALIAS_MAP.get(op)
            if mapped_alias:
                tool = reg.get(mapped_alias)
                resolved_op = op
            else:
                # Check whether domain exists in registry
                family = [t for t in reg.list_tools() if t.name == domain or t.name.startswith(f"{domain}.")]
                if family:
                    raise UnknownOperationError(
                        tool_name=domain,
                        operation=op,
                        supported=[t.name for t in family],
                    )

        # 4. Model-assisted tool selection if tool not directly matched
        if tool is None:
            tool, resolved_op = self._select_tool_via_model(request, context, cancellation_token=cancellation_token)

        if tool is None:
            raise UnknownToolError(tool_name=target_name)

        # 5. Parameter resolution from prerequisite context
        merged_params = dict(request.parameters)
        if context is not None and context.prerequisite_outputs:
            for k, v in list(merged_params.items()):
                if isinstance(v, str) and v.startswith("{{") and v.endswith("}}"):
                    var_name = v[2:-2].strip()
                    if var_name in context.prerequisite_outputs:
                        merged_params[k] = context.prerequisite_outputs[var_name]

        # 6. Validate arguments against schema
        clean_args = self.validate_tool_arguments(tool, merged_params)

        return tool, resolved_op, clean_args

    def _select_tool_via_model(
        self,
        request: StepExecutionRequest,
        context: Optional[ExecutorContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Tuple[Optional[BaseTool], str]:
        """
        Uses PydanticAI to reason over registered tool descriptions when deterministic matching is ambiguous.
        Uses BoundedAgentCallRunner with cooperative cancellation and strict timeout/late-result discard.
        The selected tool must still pass deterministic verification against ToolRegistry.
        """
        eff_token = cancellation_token or (context.cancellation_token if context else None)
        if eff_token is not None and getattr(eff_token, "is_cancelled", False):
            raise CancellationError("Tool selection aborted: cancellation requested prior to model call")

        reg = self.registry
        sel_goal = getattr(request, "step_goal", None) or request.tool_name
        if hasattr(reg, "select_relevant_tools"):
            available_tools = reg.select_relevant_tools(sel_goal)
        elif hasattr(reg, "list_executable_tools"):
            available_tools = reg.list_executable_tools()
        else:
            available_tools = reg.list_tools()
        tools_summary = []
        for t in available_tools:
            schema = getattr(t, "input_schema", None)
            params = {}
            if schema and hasattr(schema, "parameters") and isinstance(schema.parameters, dict):
                params = {
                    pn: {
                        "type": getattr(pdef, "type", None) or getattr(pdef, "type_name", "string"),
                        "required": bool(getattr(pdef, "required", False)),
                        "enum_values": list(getattr(pdef, "enum_values", None) or []),
                    }
                    for pn, pdef in schema.parameters.items()
                }
            tools_summary.append({
                "name": t.name,
                "description": t.description,
                "permission_level": str(t.permission_level),
                "parameters": params,
            })

        # Build prompt for bounded selection
        prompt = (
            f"Select the appropriate registered tool for the assigned step:\n"
            f"Step ID: {request.step_id}\n"
            f"Requested Tool / Goal: {request.tool_name}\n"
            f"Provided Arguments: {request.parameters}\n"
            f"Available Registered Tools:\n{tools_summary}\n"
        )

        try:
            from pydantic_ai import Agent

            agent = Agent(
                model=getattr(self, "_model", None) or self._gateway_model,
                output_type=ToolSelectionProposal,
                system_prompt=EXECUTOR_SYSTEM_PROMPT,
            )
            timeout_s = max(0.05, float(getattr(request, "timeout_seconds", 30.0) or 30.0))
            if getattr(request, "cancellation_deadline", None) is not None:
                rem = float(request.cancellation_deadline) - time.time()
                if rem <= 0:
                    raise TimeoutError(f"Tool selection deadline expired before model call for '{request.tool_name}'")
                timeout_s = min(timeout_s, max(0.05, rem))

            runner = self._call_runner or get_agent_call_runner()
            res = runner.run_sync(
                lambda: agent.run_sync(prompt),
                timeout_s=timeout_s,
                cancellation_token=eff_token,
                operation_name=f"ExecutionAgent.select_tool({request.tool_name})",
            )

            if eff_token is not None and getattr(eff_token, "is_cancelled", False):
                raise CancellationError("Tool selection completed after cancellation; discarding result")

            proposal = res.output

            if not reg.contains(proposal.tool_name):
                raise UnknownToolError(tool_name=proposal.tool_name)

            chosen_tool = reg.get(proposal.tool_name)
            return chosen_tool, proposal.operation

        except (UnknownToolError, CancellationError, TimeoutError, AgentCapacityExceededError):
            raise
        except Exception as exc:
            logger.warning(f"[ExecutionAgent] Model-assisted tool selection failed: {exc}")
            # Final fallback only on non-cancelled, non-timed-out lookup failure
            mapped = reg.get(request.tool_name)
            if mapped:
                return mapped, ""
            raise UnknownToolError(tool_name=request.tool_name)

    def validate_tool_arguments(self, tool: BaseTool, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """
        Deterministically validates parameters against the tool's input schema:
        - Required parameters present
        - Types match expected types
        - Enum values respected
        - Caller-supplied authorization flags strictly rejected
        """
        validate_caller_security(arguments)

        clean_args: Dict[str, Any] = {}
        for k, v in arguments.items():
            if isinstance(v, str):
                clean_args[k] = v.strip()
            else:
                clean_args[k] = v

        schema = getattr(tool, "input_schema", None)
        if schema and hasattr(schema, "parameters") and schema.parameters:
            for param_name, param_obj in schema.parameters.items():
                is_req = getattr(param_obj, "required", False)
                default_val = getattr(param_obj, "default", None)

                # 1. Missing required field
                if is_req and param_name not in clean_args and default_val is None:
                    raise MalformedArgumentsError(
                        tool_name=tool.name,
                        operation="",
                        reason=f"Missing required parameter '{param_name}'",
                        parameters=clean_args,
                    )

                # 2. Value checks if present
                if param_name in clean_args and clean_args[param_name] is not None:
                    val = clean_args[param_name]
                    type_name = getattr(param_obj, "type_name", "").lower()
                    enum_vals = getattr(param_obj, "enum_values", None)

                    if enum_vals and val not in enum_vals:
                        raise MalformedArgumentsError(
                            tool_name=tool.name,
                            operation="",
                            reason=f"Value '{val}' for parameter '{param_name}' not in allowed enum values {enum_vals}",
                            parameters=clean_args,
                        )

                    # Type checking
                    if type_name == "string" and not isinstance(val, str):
                        raise MalformedArgumentsError(
                            tool_name=tool.name,
                            operation="",
                            reason=f"Expected string for '{param_name}', got {type(val).__name__}",
                            parameters=clean_args,
                        )
                    elif type_name in ("integer", "int") and (not isinstance(val, int) or isinstance(val, bool)):
                        raise MalformedArgumentsError(
                            tool_name=tool.name,
                            operation="",
                            reason=f"Expected integer for '{param_name}', got {type(val).__name__}",
                            parameters=clean_args,
                        )
                    elif type_name in ("boolean", "bool") and not isinstance(val, bool):
                        raise MalformedArgumentsError(
                            tool_name=tool.name,
                            operation="",
                            reason=f"Expected boolean for '{param_name}', got {type(val).__name__}",
                            parameters=clean_args,
                        )

        return clean_args

    # --------------------------------------------------------------------------
    # Authoritative Step Execution
    # --------------------------------------------------------------------------

    def execute_step(
        self,
        request: StepExecutionRequest,
        context: Optional[ExecutorContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
        calling_layer: Optional[ToolCallingLayer] = None,
        current_task_id: Optional[str] = None,
        known_plan_versions: Optional[Set[str]] = None,
    ) -> StepExecutionReport:
        """
        Executes an assigned plan step through the hardened deterministic pipeline:
        1. Emits EXECUTOR_STEP_RECEIVED
        2. Validates request integrity (emits EXECUTOR_VALIDATION_STARTED/FAILED)
        3. Evaluates cooperative cancellation
        4. Selects registered tool & validates arguments (emits EXECUTOR_TOOL_SELECTED)
        5. Emits EXECUTOR_RESOURCE_WAITING / ACQUIRED
        6. Dispatches to ToolCallingLayer (emits EXECUTOR_TOOL_DISPATCHED)
        7. Evaluates approvals (emits EXECUTOR_APPROVAL_REQUIRED)
        8. Distinguishes SUCCEEDED, FAILED, and OUTCOME_UNKNOWN
        9. Records evidence and returns authoritative StepExecutionReport
        """
        eff_token = cancellation_token or (context.cancellation_token if context else None)
        session_id = request.session_id or (context.session_id if context else "default_session")
        corr_id = request.correlation_id or (context.correlation_id if context else request.task_id)

        # 1. Step Received
        self._emit_event(
            SystemEventType.EXECUTOR_STEP_RECEIVED,
            {"tool": request.tool_name, "plan_id": request.plan_id},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
            session_id=session_id,
            correlation_id=corr_id,
        )

        # 2. Validation
        self._emit_event(
            SystemEventType.EXECUTOR_VALIDATION_STARTED,
            {},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
            session_id=session_id,
            correlation_id=corr_id,
        )

        try:
            self.validate_execution_request(
                request=request,
                context=context,
                current_task_id=current_task_id,
                known_plan_versions=known_plan_versions,
            )
        except Exception as val_err:
            err_msg = str(val_err)
            self._emit_event(
                SystemEventType.EXECUTOR_VALIDATION_FAILED,
                {"error": err_msg},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=request.tool_name,
                outcome=ExecutionOutcome.FAILED,
                error_message=err_msg,
                error_code="VALIDATION_FAILED",
                error_classification=FailureClassification.INVALID_ACTION,
                duration_seconds=0.0,
                evidence_references=[],
            )

        # 3. Cancellation Check Before Dispatch
        if eff_token is not None and eff_token.is_cancelled:
            token_reason = getattr(eff_token, "cancellation_reason", None) or getattr(eff_token, "reason", "User requested cancellation")
            cancel_msg = f"Task cancelled before dispatch: {token_reason}"
            self._emit_event(
                SystemEventType.EXECUTOR_STEP_CANCELLED,
                {"reason": cancel_msg},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=request.tool_name,
                outcome=ExecutionOutcome.FAILED,
                error_message=cancel_msg,
                error_code="CANCELLED",
                error_classification=FailureClassification.TERMINAL_GOAL_FAILURE,
                duration_seconds=0.0,
                evidence_references=[],
            )

        # 4. Tool Selection & Argument Preparation
        try:
            tool, op, clean_args = self.select_and_prepare_tool(request, context, cancellation_token=eff_token)
            self._emit_event(
                SystemEventType.EXECUTOR_TOOL_SELECTED,
                {"tool": tool.name, "operation": op},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
        except CancellationError as cxl_err:
            cancel_msg = str(cxl_err)
            self._emit_event(
                SystemEventType.EXECUTOR_STEP_CANCELLED,
                {"reason": cancel_msg},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=request.tool_name,
                outcome=ExecutionOutcome.FAILED,
                error_message=cancel_msg,
                error_code="CANCELLED",
                error_classification=FailureClassification.TERMINAL_GOAL_FAILURE,
                duration_seconds=0.0,
                evidence_references=[],
            )
        except TimeoutError as to_err:
            to_msg = str(to_err)
            self._emit_event(
                SystemEventType.EXECUTOR_STEP_FAILED,
                {"error": to_msg, "error_code": "MODEL_SELECTION_TIMEOUT"},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=request.tool_name,
                outcome=ExecutionOutcome.FAILED,
                error_message=to_msg,
                error_code="TIMEOUT",
                error_classification=FailureClassification.ENVIRONMENT_FAILURE,
                duration_seconds=0.0,
                evidence_references=[],
            )
        except Exception as sel_err:
            err_msg = str(sel_err)
            self._emit_event(
                SystemEventType.EXECUTOR_STEP_FAILED,
                {"error": err_msg},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=request.tool_name,
                outcome=ExecutionOutcome.FAILED,
                error_message=err_msg,
                error_code="TOOL_SELECTION_FAILED",
                error_classification=FailureClassification.INVALID_ACTION,
                duration_seconds=0.0,
                evidence_references=[],
            )

        # Post-selection cooperative cancellation & deadline re-check before tool dispatch
        if eff_token is not None and eff_token.is_cancelled:
            cancel_msg = "Task cancelled after tool selection; refusing dispatch"
            self._emit_event(
                SystemEventType.EXECUTOR_STEP_CANCELLED,
                {"reason": cancel_msg},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=tool.name,
                outcome=ExecutionOutcome.FAILED,
                error_message=cancel_msg,
                error_code="CANCELLED",
                error_classification=FailureClassification.TERMINAL_GOAL_FAILURE,
                duration_seconds=0.0,
                evidence_references=[],
            )
        if getattr(request, "cancellation_deadline", None) is not None and time.time() >= float(request.cancellation_deadline):
            to_msg = "Cancellation deadline elapsed before tool dispatch"
            self._emit_event(
                SystemEventType.EXECUTOR_STEP_FAILED,
                {"error": to_msg, "error_code": "DEADLINE_EXPIRED"},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=tool.name,
                outcome=ExecutionOutcome.FAILED,
                error_message=to_msg,
                error_code="TIMEOUT",
                error_classification=FailureClassification.ENVIRONMENT_FAILURE,
                duration_seconds=0.0,
                evidence_references=[],
            )

        # 5. Resource Locks Observability
        req_resources = request.required_resources or getattr(tool, "required_resources", [])
        if req_resources:
            self._emit_event(
                SystemEventType.EXECUTOR_RESOURCE_WAITING,
                {"resources": req_resources},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            self._emit_event(
                SystemEventType.EXECUTOR_RESOURCE_ACQUIRED,
                {"resources": req_resources},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )

        # 6. Tool Calling Layer Dispatch
        eff_calling = calling_layer or self.calling_layer
        self._emit_event(
            SystemEventType.EXECUTOR_TOOL_DISPATCHED,
            {"tool": tool.name, "attempt_id": request.attempt_id},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
            session_id=session_id,
            correlation_id=corr_id,
        )

        t_start = time.monotonic()
        tool_call_req = request.to_tool_call_request()
        tool_call_req.tool_name = tool.name
        tool_call_req.arguments = clean_args
        merged_req_meta = {
            "correlation_id": corr_id,
            "attempt_id": request.attempt_id,
            "step_id": request.step_id,
            "plan_id": request.plan_id,
            "plan_version": request.plan_version,
            "session_id": session_id,
            **(request.metadata or {}),
        }
        tool_call_req.metadata.update(merged_req_meta)
        if "capability" in request.metadata:
            tool_call_req.metadata["capability"] = request.metadata["capability"]
        if eff_token is not None:
            tool_call_req.cancellation_token = eff_token

        task_ctx = TaskContext(
            task_id=request.task_id,
            session_id=session_id,
            turn_id=str(merged_req_meta.get("turn_id") or "turn_0"),
            parameters=clean_args,
            metadata=merged_req_meta,
        )
        if "capability" in request.metadata:
            setattr(task_ctx, "capability", request.metadata["capability"])

        try:
            from execution.harness import AgentHarness
            assigned = request.model_copy(update={"tool_name": tool.name, "parameters": clean_args})
            raw_result = AgentHarness(tool_calling_layer=eff_calling).execute_assigned_step(
                assigned, task_ctx, eff_calling, eff_token,
            )
            duration_s = max(0.0, time.monotonic() - t_start)
        except Exception as exec_err:
            duration_s = max(0.0, time.monotonic() - t_start)
            raw_result = ActionResult.execution_failure(
                action=tool.name,
                error=str(exec_err),
                error_type=type(exec_err).__name__,
                task_id=request.task_id,
            )
            if "unknown" in str(exec_err).lower() or "timeout" in type(exec_err).__name__.lower():
                raw_result["execution_status"] = ExecutionStatus.OUTCOME_UNKNOWN.value

        # 7. Check if Approval is Required
        if raw_result.get("requires_confirmation") or raw_result.get("requires_approval"):
            self._emit_event(
                SystemEventType.EXECUTOR_APPROVAL_REQUIRED,
                {"tool": tool.name, "action": raw_result.action},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )

        # 8. Assemble Traceable Execution Evidence
        param_digest = hashlib.sha256(str(sorted(clean_args.items())).encode("utf-8")).hexdigest()[:16]
        evidence = [
            {
                "type": "attempt_record",
                "task_id": request.task_id,
                "step_id": request.step_id,
                "attempt_id": request.attempt_id,
                "tool_name": tool.name,
                "parameter_digest": param_digest,
                "timestamp_utc": time.time(),
                "duration_seconds": duration_s,
            }
        ]
        if raw_result.get("data"):
            evidence.append({
                "type": "output_digest",
                "keys": list(raw_result.get("data", {}).keys()),
            })

        # Extract effective result payload
        res_data = raw_result.get("data") if raw_result.get("data") else raw_result.get("result")
        if not isinstance(res_data, dict) and res_data is not None:
            res_data = {"result": res_data}

        # 9. Evaluate Outcome (Preserving OUTCOME_UNKNOWN strictly)
        is_unknown = (
            getattr(raw_result, "is_outcome_unknown", False)
            or raw_result.get("execution_status") == ExecutionStatus.OUTCOME_UNKNOWN
            or "OUTCOME_UNKNOWN" in str(raw_result.get("execution_status"))
        )

        if is_unknown:
            self._emit_event(
                SystemEventType.EXECUTOR_OUTCOME_UNKNOWN,
                {"tool": tool.name, "attempt_id": request.attempt_id},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            self._emit_event(
                SystemEventType.EXECUTOR_EVIDENCE_RECORDED,
                {"evidence_count": len(evidence)},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=tool.name,
                outcome=ExecutionOutcome.OUTCOME_UNKNOWN,
                result_data=res_data or {},
                error_message=raw_result.get("error") or "External execution outcome unknown; blind retry prohibited.",
                error_code=raw_result.get("error_code") or "OUTCOME_UNKNOWN",
                error_classification=FailureClassification.ENVIRONMENT_FAILURE,
                duration_seconds=duration_s,
                evidence_references=evidence,
                metadata=dict(raw_result.get("metadata") or {}),
            )

        raw_status_val = raw_result.get("execution_status") or raw_result.get("status")
        if hasattr(raw_status_val, "value"):
            raw_status_val = raw_status_val.value
        raw_status_upper = str(raw_status_val or "").upper()
        is_waiting_confirmation = (
            raw_status_upper in ("WAITING_FOR_CONFIRMATION", "WAITING_USER")
            or str(raw_result.get("error_code") or "").upper() == "CONFIRMATION_REQUIRED"
        )

        if is_waiting_confirmation:
            approval_meta = dict(raw_result.get("metadata") or {})
            if isinstance(res_data, dict):
                for k in ("approval_id", "confirmation_id", "risk_level", "canonical_resource_id", "canonical_arg_digest"):
                    if k in res_data and k not in approval_meta:
                        approval_meta[k] = res_data[k]
            self._emit_event(
                SystemEventType.EXECUTOR_APPROVAL_REQUIRED,
                {
                    "tool": tool.name,
                    "attempt_id": request.attempt_id,
                    "approval_id": approval_meta.get("approval_id"),
                    "confirmation_id": approval_meta.get("confirmation_id"),
                },
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=tool.name,
                outcome=ExecutionOutcome.WAITING_FOR_CONFIRMATION,
                result_data=res_data or {},
                error_message=raw_result.get("message") or raw_result.get("error") or "Awaiting human approval",
                error_code=raw_result.get("error_code") or "CONFIRMATION_REQUIRED",
                error_classification=FailureClassification.USER_INPUT_REQUIRED,
                duration_seconds=duration_s,
                evidence_references=evidence,
                metadata=approval_meta,
            )

        if raw_result.success:
            self._emit_event(
                SystemEventType.EXECUTOR_STEP_SUCCEEDED,
                {"tool": tool.name, "attempt_id": request.attempt_id},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            self._emit_event(
                SystemEventType.EXECUTOR_EVIDENCE_RECORDED,
                {"evidence_count": len(evidence)},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )
            success_meta = {
                k: v
                for k, v in dict(raw_result.get("metadata") or {}).items()
                if k not in ("tool_verified", "tool_reported_verified", "tool_message")
            }
            raw_msg = raw_result.get("message")
            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=tool.name,
                outcome=ExecutionOutcome.SUCCEEDED,
                result_data=res_data or {},
                duration_seconds=duration_s,
                evidence_references=evidence,
                tool_reported_verified=bool(raw_result.get("verified", False)),
                tool_summary=str(raw_msg) if raw_msg else None,
                metadata=success_meta,
            )
        else:
            if eff_token is not None and eff_token.is_cancelled:
                self._emit_event(
                    SystemEventType.EXECUTOR_STEP_CANCELLED,
                    {"tool": tool.name, "attempt_id": request.attempt_id},
                    task_id=request.task_id,
                    step_id=request.step_id,
                    attempt_id=request.attempt_id,
                    session_id=session_id,
                    correlation_id=corr_id,
                )
            else:
                self._emit_event(
                    SystemEventType.EXECUTOR_STEP_FAILED,
                    {"tool": tool.name, "attempt_id": request.attempt_id, "error": raw_result.get("error")},
                    task_id=request.task_id,
                    step_id=request.step_id,
                    attempt_id=request.attempt_id,
                    session_id=session_id,
                    correlation_id=corr_id,
                )

            self._emit_event(
                SystemEventType.EXECUTOR_EVIDENCE_RECORDED,
                {"evidence_count": len(evidence)},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                session_id=session_id,
                correlation_id=corr_id,
            )

            # Classify error
            err_type = raw_result.get("error_type") or "ExecutionError"
            if err_type in ("SecurityViolationError", "SecurityPermissionDenied", "InvalidArgumentsError"):
                err_class = FailureClassification.PERMISSION_REQUIRED
            elif err_type in ("CancelledError",):
                err_class = FailureClassification.TERMINAL_GOAL_FAILURE
            else:
                err_class = FailureClassification.RECOVERABLE

            fail_meta = dict(raw_result.get("metadata") or {})
            fail_meta["error_type"] = err_type
            if "retryable" in raw_result:
                fail_meta["retryable"] = bool(raw_result.get("retryable"))

            return StepExecutionReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                tool_name=tool.name,
                outcome=ExecutionOutcome.FAILED,
                result_data=res_data or {},
                error_message=raw_result.get("error"),
                error_code=raw_result.get("error_code") or err_type,
                error_classification=err_class,
                duration_seconds=duration_s,
                evidence_references=evidence,
                metadata=fail_meta,
            )

    # --------------------------------------------------------------------------
    # Backward Compatibility Implementation (IExecutionAgent)
    # --------------------------------------------------------------------------

    def prepare_execution(
        self,
        task: Task,
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Dict[str, Any]:
        """
        Derives tool invocation parameters from task state and context.
        Conforms strictly to IExecutionAgent.
        """
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()

        logger.debug(f"[ExecutionAgent] Preparing execution for task '{task.task_id}' (tool: '{task.tool_name}')")

        params = copy.deepcopy(task.tool_arguments or {})

        if context is not None:
            params_ctx = getattr(context, "parameters", {}) or {}
            prereq_ctx = getattr(context, "prerequisite_outputs", {}) or {}
            meta_ctx = getattr(context, "metadata", {}) or {}
            input_ctx = getattr(context, "input_context", {}) or {}

            lookup_ctx = {}
            lookup_ctx.update(meta_ctx)
            lookup_ctx.update(prereq_ctx)
            lookup_ctx.update(params_ctx)
            lookup_ctx.update(input_ctx)

            for k, v in list(params.items()):
                if isinstance(v, str) and v.startswith("{{") and v.endswith("}}"):
                    var_name = v[2:-2].strip()
                    if var_name in lookup_ctx:
                        params[k] = lookup_ctx[var_name]

            overrides = getattr(context, "parameter_overrides", {}) or {}
            for ok, ov in overrides.items():
                params[ok] = ov

        cleaned_params: Dict[str, Any] = {}
        for k, v in params.items():
            if isinstance(v, str):
                cleaned_params[k] = v.strip()
            else:
                cleaned_params[k] = v

        return cleaned_params

    def prepare_execution_request(
        self,
        task: Task,
        context: Optional[TaskContext] = None,
        plan_id: str = "plan_default",
        attempt_id: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> StepExecutionRequest:
        """
        Constructs a strongly-typed StepExecutionRequest contract for a task step.
        """
        cleaned_params = self.prepare_execution(task, context, cancellation_token)
        eff_attempt_id = attempt_id or f"exec_{task.task_id}_{int(time.time()*1000)%1000000}"

        session_id = getattr(context, "session_id", "default_session") if context else "default_session"
        correlation_id = getattr(context, "correlation_id", task.task_id) if context else task.task_id

        return StepExecutionRequest(
            task_id=task.task_id,
            step_id=task.task_id,
            attempt_id=eff_attempt_id,
            plan_id=plan_id,
            plan_version="1.0.0",
            tool_name=task.tool_name or task.goal,
            parameters=cleaned_params,
            prerequisite_outputs=getattr(context, "prerequisite_outputs", {}) if context else {},
            context_boundaries={"timeout": task.timeout, "priority": getattr(task, "priority", 50)},
            required_resources=list(task.required_resources) if hasattr(task, "required_resources") and task.required_resources else [],
            timeout_seconds=float(task.timeout) if task.timeout else 30.0,
            session_id=session_id,
            correlation_id=correlation_id,
            metadata={
                "turn_id": getattr(context, "turn_id", None) if context else None,
                "idempotency_key": task.idempotency_key,
                "assigned_agent": self.agent_id,
            },
        )

    def evaluate_result(
        self,
        task: Task,
        raw_result: ActionResult,
        context: Optional[TaskContext] = None,
    ) -> ActionResult:
        """
        Evaluates raw ActionResult and augments metadata before verification.
        Conforms strictly to IExecutionAgent.
        """
        logger.debug(
            f"[ExecutionAgent] Evaluating result for task '{task.task_id}': "
            f"success={raw_result.get('success')}, error={raw_result.get('error')}"
        )

        meta = dict(raw_result.get("metadata") or {})
        meta["evaluated_by"] = self.agent_id
        meta["task_id"] = task.task_id
        meta["tool_name"] = task.tool_name

        requires_conf = raw_result.get("requires_confirmation") or raw_result.get("requires_approval")
        if requires_conf:
            meta["confirmation_required"] = True
            task.confirmation_state = "PENDING"

        raw_result["metadata"] = meta
        task.result = raw_result

        return raw_result

    def evaluate_execution_report(
        self,
        request: StepExecutionRequest,
        raw_result: ActionResult,
        duration_seconds: float = 0.0,
    ) -> StepExecutionReport:
        """
        Evaluates raw ActionResult and produces a versioned StepExecutionReport.
        Strictly distinguishes SUCCEEDED, FAILED, and OUTCOME_UNKNOWN.
        """
        return StepExecutionReport.from_action_result(
            action_result=raw_result,
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
            duration_seconds=duration_seconds,
        )


# Canonical alias preserving full backward compatibility
class ExecutionAgent(PydanticAIExecutionAgent):
    """Authoritative Execution Agent for Sam V2."""
    pass


# Global singleton accessors
_GLOBAL_EXECUTION_AGENT: Optional[ExecutionAgent] = None


def get_execution_agent() -> ExecutionAgent:
    """Returns the process-wide ExecutionAgent instance."""
    global _GLOBAL_EXECUTION_AGENT
    if _GLOBAL_EXECUTION_AGENT is None:
        _GLOBAL_EXECUTION_AGENT = ExecutionAgent()
    return _GLOBAL_EXECUTION_AGENT


def set_execution_agent(agent: ExecutionAgent) -> None:
    """Sets the process-wide ExecutionAgent instance."""
    global _GLOBAL_EXECUTION_AGENT
    _GLOBAL_EXECUTION_AGENT = agent


__all__ = [
    "ExecutorContext",
    "ToolSelectionProposal",
    "EXECUTOR_SYSTEM_PROMPT",
    "PydanticAIExecutionAgent",
    "ExecutionAgent",
    "get_execution_agent",
    "set_execution_agent",
]
