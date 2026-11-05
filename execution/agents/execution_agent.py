"""
Execution Agent implementation for Sam V2.
Conforms strictly to contracts.agents.executor.IExecutionAgent.

Responsibilities:
- Translates high-level task descriptions, tool arguments, and prior context
  into precise, schema-compliant parameter dictionaries for the ToolCallingLayer.
- Evaluates and augments raw tool execution results before passing to verifier or coordinator.

Architectural Invariant:
The Execution Agent NEVER directly executes OS automations or adapter mutations.
It produces structured parameter payloads executed exclusively by the deterministic Tool Calling Layer.
"""

from __future__ import annotations
import copy
from typing import Optional, Dict, Any

from logs.logger import logger
from contracts.agents.executor import IExecutionAgent
from contracts.action_result import ActionResult, ExecutionStatus
from core.task_graph.task import Task
from core.session.context import TaskContext
from core.cancellation.token import CancellationToken
from security.approval_manager import canonicalize_arguments


class ExecutionAgent(IExecutionAgent):
    """
    Authoritative Execution Agent for Sam V2.
    Prepares invocation parameters and evaluates tool results without performing side-effects.
    """

    def __init__(self, agent_id: str = "ExecutionAgent"):
        self.agent_id = agent_id

    def prepare_execution(
        self,
        task: Task,
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Dict[str, Any]:
        """
        Derives the exact tool invocation parameter dictionary from task state and execution context.
        Conforms strictly to IExecutionAgent.
        """
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()

        logger.debug(f"[ExecutionAgent] Preparing execution for task '{task.task_id}' (tool: '{task.tool_name}')")

        # Start with a deep copy of base tool arguments
        params = copy.deepcopy(task.tool_arguments or {})

        # Context-aware parameter resolution
        if context is not None:
            # Check all available context dicts
            params_ctx = getattr(context, "parameters", {}) or {}
            prereq_ctx = getattr(context, "prerequisite_outputs", {}) or {}
            meta_ctx = getattr(context, "metadata", {}) or {}
            input_ctx = getattr(context, "input_context", {}) or {}

            lookup_ctx = {}
            lookup_ctx.update(meta_ctx)
            lookup_ctx.update(prereq_ctx)
            lookup_ctx.update(params_ctx)
            lookup_ctx.update(input_ctx)

            # Resolve placeholders or missing keys from context
            for k, v in list(params.items()):
                if isinstance(v, str) and v.startswith("{{") and v.endswith("}}"):
                    var_name = v[2:-2].strip()
                    if var_name in lookup_ctx:
                        params[k] = lookup_ctx[var_name]

            # Merge any explicit parameter overrides passed in context
            overrides = getattr(context, "parameter_overrides", {}) or {}
            for ok, ov in overrides.items():
                params[ok] = ov

        # Normalize string values
        cleaned_params: Dict[str, Any] = {}
        for k, v in params.items():
            if isinstance(v, str):
                cleaned_params[k] = v.strip()
            else:
                cleaned_params[k] = v

        return cleaned_params

    def evaluate_result(
        self,
        task: Task,
        raw_result: ActionResult,
        context: Optional[TaskContext] = None,
    ) -> ActionResult:
        """
        Evaluates and augments the raw tool execution result before passing to verifier or coordinator.
        Conforms strictly to IExecutionAgent.
        """
        logger.debug(
            f"[ExecutionAgent] Evaluating result for task '{task.task_id}': "
            f"success={raw_result.get('success')}, error={raw_result.get('error')}"
        )

        # Clone metadata to avoid mutation issues
        meta = dict(raw_result.get("metadata") or {})
        meta["evaluated_by"] = self.agent_id
        meta["task_id"] = task.task_id
        meta["tool_name"] = task.tool_name

        # Augment requires_confirmation or confirmation state
        requires_conf = raw_result.get("requires_confirmation") or raw_result.get("requires_approval")
        if requires_conf:
            meta["confirmation_required"] = True
            task.confirmation_state = "PENDING"

        # Update task result reference
        raw_result["metadata"] = meta
        task.result = raw_result

        return raw_result


__all__ = ["ExecutionAgent"]
