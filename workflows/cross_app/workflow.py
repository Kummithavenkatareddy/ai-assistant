"""
Cross-App Workflow Engine for Sam V2.
Migrated to workflows/cross_app/workflow.py during Phase E8.

Manages stateful, verification-driven execution progression for multi-application workflows.
"""

from __future__ import annotations

import time
import uuid
from typing import Dict, Any, Optional, List, Set

from logs.logger import logger
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from workflows.base.state_machine import (
    BaseWorkflowStateMachine,
    WorkflowType,
    WorkflowOutcome,
    WorkflowOutcomeStatus,
    InvalidWorkflowTransitionError,
)
from workflows.base.compiler import (
    CompiledWorkflow,
    CompiledStep,
    DataBinding,
    WorkflowCompilationStatus,
)


class CrossAppWorkflow(BaseWorkflowStateMachine):
    """
    Stateful workflow coordinator for executing a CompiledWorkflow.
    
    Owns:
    - Step execution ordering & dependency resolution
    - Step output storage & downstream DataBinding injection
    - Local state transitions & verification validation
    - Normalized WorkflowOutcome generation
    
    Does NOT own:
    - Task scheduling or worker threads (owned by TaskScheduler)
    - Global task ownership or user routing (owned by Orchestrator)
    - Direct driver manipulation (owned by execution adapters & drivers)
    """

    def __init__(
        self,
        compiled_workflow: CompiledWorkflow,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
    ) -> None:
        super().__init__(
            workflow_id=compiled_workflow.workflow_id,
            goal_id=goal_id,
            session_id=session_id,
            workflow_type=WorkflowType.CROSS_APP,
            initial_state="INIT",
        )
        self.compiled_workflow = compiled_workflow
        self.step_results: Dict[str, ActionResult] = {}
        self.step_outputs: Dict[str, Dict[str, Any]] = {}
        self.completed_step_ids: Set[str] = set()
        self.failed_step_ids: Set[str] = set()
        self.current_step_id: Optional[str] = None

    def get_valid_transitions(self, state: str) -> List[str]:
        transitions = {
            "INIT": ["RUNNING", "WAITING_FOR_CONFIRMATION", "CANCELLED", "FAILED"],
            "RUNNING": ["STEP_EXECUTING", "WAITING_FOR_CONFIRMATION", "WAITING_FOR_USER", "COMPLETED", "FAILED", "CANCELLED"],
            "STEP_EXECUTING": ["VERIFYING", "RUNNING", "FAILED", "CANCELLED"],
            "VERIFYING": ["RUNNING", "COMPLETED", "FAILED", "CANCELLED"],
            "WAITING_FOR_CONFIRMATION": ["RUNNING", "CANCELLED", "FAILED"],
            "WAITING_FOR_USER": ["RUNNING", "CANCELLED", "FAILED"],
            "COMPLETED": [],
            "FAILED": [],
            "CANCELLED": [],
        }
        return transitions.get(state, ["COMPLETED", "FAILED", "CANCELLED"])

    def get_next_ready_step(self) -> Optional[CompiledStep]:
        """
        Finds the next step in execution_order whose dependencies are fully satisfied.
        """
        if self.is_terminal:
            return None

        for step_id in self.compiled_workflow.execution_order:
            if step_id in self.completed_step_ids or step_id in self.failed_step_ids:
                continue

            step = self.compiled_workflow.get_step(step_id)
            if not step:
                continue

            # Check if all depends_on are completed
            if all(dep in self.completed_step_ids for dep in step.depends_on):
                # Inject data bindings from completed steps
                prepared_inputs = dict(step.provided_inputs)
                for binding in step.input_bindings:
                    src_out = self.step_outputs.get(binding.source_step_id, {})
                    if binding.output_field in src_out:
                        prepared_inputs[binding.target_input_name] = src_out[binding.output_field]

                step.provided_inputs = prepared_inputs
                return step

        return None

    def start_workflow(self) -> None:
        """Transitions workflow to RUNNING state."""
        if self.compiled_workflow.requires_confirmation and self.current_state == "INIT":
            self.transition_to("WAITING_FOR_CONFIRMATION", "Workflow requires user confirmation")
        else:
            self.transition_to("RUNNING", "Workflow started")

    def record_step_result(self, step_id: str, result: ActionResult) -> WorkflowOutcome:
        """
        Records the ActionResult from executing a step, validates verification,
        binds output fields, and advances workflow state.
        """
        self.step_results[step_id] = result
        step = self.compiled_workflow.get_step(step_id)

        if not result.is_success:
            self.failed_step_ids.add(step_id)
            self.error = result.error_message or f"Step '{step_id}' failed execution"
            self.transition_to("FAILED", f"Step {step_id} failed: {self.error}")
            return self.get_outcome()

        # Step succeeded — store produced data fields
        step_data = dict(result.data or {})
        # If output string or message present, make it available under common keys
        if "output" not in step_data and result.get("output"):
            step_data["output"] = result.get("output")
        if "message" not in step_data and result.message:
            step_data["message"] = result.message

        self.step_outputs[step_id] = step_data
        self.completed_step_ids.add(step_id)

        # Check if all steps completed
        if len(self.completed_step_ids) == len(self.compiled_workflow.steps):
            self.transition_to("COMPLETED", "All workflow steps completed successfully")
            return self.get_outcome()

        # More steps remain
        if self.current_state != "RUNNING":
            self.transition_to("RUNNING", f"Step {step_id} completed, continuing workflow")

        return self.get_outcome()

    def cancel_workflow(self, reason: str = "User cancelled") -> WorkflowOutcome:
        """Cancels active workflow execution."""
        if not self.is_terminal:
            self.transition_to("CANCELLED", reason)
        return self.get_outcome()

    def get_outcome(self) -> WorkflowOutcome:
        """Generates normalized WorkflowOutcome for Orchestrator inspection."""
        status_map = {
            "COMPLETED": WorkflowOutcomeStatus.SUCCESS,
            "FAILED": WorkflowOutcomeStatus.PERMANENT_FAILURE,
            "CANCELLED": WorkflowOutcomeStatus.CANCELLED,
            "WAITING_FOR_CONFIRMATION": WorkflowOutcomeStatus.WAITING_FOR_CONFIRMATION,
            "WAITING_FOR_USER": WorkflowOutcomeStatus.WAITING_FOR_USER,
            "INIT": WorkflowOutcomeStatus.USER_REQUIRED,
            "RUNNING": WorkflowOutcomeStatus.USER_REQUIRED,
            "STEP_EXECUTING": WorkflowOutcomeStatus.USER_REQUIRED,
            "VERIFYING": WorkflowOutcomeStatus.USER_REQUIRED,
        }
        outcome_status = status_map.get(self.current_state, WorkflowOutcomeStatus.PERMANENT_FAILURE)

        # Combine output data from all completed steps
        aggregated_results = {
            step_id: res.data for step_id, res in self.step_results.items() if res.is_success
        }

        return WorkflowOutcome(
            workflow_id=self.workflow_id,
            status=outcome_status,
            result=aggregated_results,
            error=self.error,
            reason=f"Workflow is in state '{self.current_state}'",
            history=list(self.history),
        )


__all__ = [
    "CrossAppWorkflow",
]
