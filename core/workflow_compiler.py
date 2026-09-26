"""
WorkflowCompiler — Pre-execution static compiler and validation engine for multi-application workflows.

Phase 13: Multi-App Workflow Compilation & Capability Resolution.

Key Invariants:
1. STRICT PRE-EXECUTION VALIDATION:
   - Capability contract check: All steps must map to registered/supported capabilities.
   - Slot & Data Dependency check: All required inputs must be satisfied statically or bound to predecessor outputs.
   - Dependency validation: All referenced depends_on steps must exist; no cycles allowed.
   - Executor & Verification check: Every step must have a defined executor and verification strategy.
   - Confirmation invariant: Sensitive actions (e.g., WhatsApp send) preserve confirmation requirements.
2. ZERO SIDE EFFECTS: Compilation strictly analyzes specs, graphs, and schemas without executing actions.
3. SEQUENTIAL EXECUTION ORDER: Produces a topologically sorted execution plan while maintaining explicit DAG dependencies.
"""

from __future__ import annotations

import uuid
from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Set, Tuple

from logs.logger import logger
from core.capability_registry import (
    CapabilityRegistry,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


class WorkflowCompilationStatus(str, Enum):
    """Compilation outcome status."""
    COMPILED = "COMPILED"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    UNSUPPORTED_CAPABILITY = "UNSUPPORTED_CAPABILITY"


@dataclass
class DataBinding:
    """Explicit data flow dependency between workflow steps."""
    source_step_id: str
    output_field: str
    target_input_name: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_step_id": self.source_step_id,
            "output_field": self.output_field,
            "target_input_name": self.target_input_name,
        }


@dataclass
class CompiledStep:
    """A statically validated and compiled step in a workflow."""
    step_id: str
    application: str
    action: str
    registration_type: ApplicationRegistrationType
    required_inputs: List[str] = field(default_factory=list)
    provided_inputs: Dict[str, Any] = field(default_factory=dict)
    input_bindings: List[DataBinding] = field(default_factory=list)
    output_fields: List[str] = field(default_factory=list)
    depends_on: List[str] = field(default_factory=list)
    executor_delegate: str = "SamHarness"
    verification_strategy: str = "process_window_check"
    requires_confirmation: bool = False
    is_critical: bool = True
    retry_policy: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "application": self.application,
            "action": self.action,
            "registration_type": self.registration_type.value,
            "required_inputs": self.required_inputs,
            "provided_inputs": self.provided_inputs,
            "input_bindings": [b.to_dict() for b in self.input_bindings],
            "output_fields": self.output_fields,
            "depends_on": self.depends_on,
            "executor_delegate": self.executor_delegate,
            "verification_strategy": self.verification_strategy,
            "requires_confirmation": self.requires_confirmation,
            "is_critical": self.is_critical,
            "retry_policy": self.retry_policy,
            "metadata": self.metadata,
        }


@dataclass
class CompiledWorkflow:
    """The immutable compiled workflow ready for execution engine or clarification."""
    workflow_id: str
    goal: str
    status: WorkflowCompilationStatus
    steps: List[CompiledStep] = field(default_factory=list)
    execution_order: List[str] = field(default_factory=list)
    missing_inputs: Dict[str, List[str]] = field(default_factory=dict)  # step_id -> missing slot names
    error_reason: Optional[str] = None
    is_multi_app: bool = False
    requires_confirmation: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def get_step(self, step_id: str) -> Optional[CompiledStep]:
        for step in self.steps:
            if step.step_id == step_id:
                return step
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "goal": self.goal,
            "status": self.status.value,
            "steps": [s.to_dict() for s in self.steps],
            "execution_order": self.execution_order,
            "missing_inputs": self.missing_inputs,
            "error_reason": self.error_reason,
            "is_multi_app": self.is_multi_app,
            "requires_confirmation": self.requires_confirmation,
            "metadata": self.metadata,
        }


class WorkflowCompiler:
    """
    Statically compiles and validates single-app and multi-app workflows.
    
    Zero Side-Effects Guarantee:
    WorkflowCompiler validates plans against CapabilityRegistry contracts and data
    flow topologies without executing actions, launching processes, or mutating state.
    """

    def __init__(self, capability_registry: Optional[CapabilityRegistry] = None) -> None:
        self.capability_registry = capability_registry or CapabilityRegistry.get_instance()

    def compile_workflow(
        self,
        goal: str,
        raw_steps: List[Dict[str, Any]],
        context_data: Optional[Dict[str, Any]] = None,
        workflow_id: Optional[str] = None
    ) -> CompiledWorkflow:
        """
        Compile and validate a raw step plan into a CompiledWorkflow.
        
        Args:
            goal: Natural language goal or user description
            raw_steps: List of dicts representing proposed steps:
                [
                    {
                        "step_id": "s1",
                        "application": "chrome",
                        "action": "search",
                        "inputs": {"query": "weather today"},
                        "depends_on": [],
                        "data_bindings": [...]
                    },
                    ...
                ]
            context_data: Optional existing session/task variables
            workflow_id: Optional unique identifier
            
        Returns:
            CompiledWorkflow with status COMPILED, CLARIFICATION_REQUIRED, or VALIDATION_FAILED
        """
        w_id = workflow_id or f"wf_{uuid.uuid4().hex[:8]}"
        context_data = context_data or {}
        
        if not raw_steps:
            return CompiledWorkflow(
                workflow_id=w_id,
                goal=goal,
                status=WorkflowCompilationStatus.VALIDATION_FAILED,
                error_reason="Cannot compile empty workflow with 0 steps."
            )

        compiled_steps: List[CompiledStep] = []
        step_id_map: Dict[str, CompiledStep] = {}
        missing_inputs_map: Dict[str, List[str]] = {}
        all_apps: Set[str] = set()
        any_confirmation_required = False

        # -------------------------------------------------------------
        # 1. Capability & Action Resolution for each step
        # -------------------------------------------------------------
        for idx, raw in enumerate(raw_steps):
            step_id = raw.get("step_id") or f"step_{idx + 1}"
            app_name = (raw.get("application") or raw.get("app") or "").strip().lower()
            action_name = (raw.get("action") or raw.get("type") or "").strip().lower()
            provided_inputs = dict(raw.get("inputs") or raw.get("params") or {})
            raw_bindings = raw.get("data_bindings") or raw.get("bindings") or []
            depends_on = list(raw.get("depends_on") or [])

            # Merge context_data if applicable
            for k, v in context_data.items():
                if k not in provided_inputs:
                    provided_inputs[k] = v

            if not app_name:
                return CompiledWorkflow(
                    workflow_id=w_id,
                    goal=goal,
                    status=WorkflowCompilationStatus.VALIDATION_FAILED,
                    error_reason=f"Step '{step_id}' is missing target application."
                )

            if not action_name:
                return CompiledWorkflow(
                    workflow_id=w_id,
                    goal=goal,
                    status=WorkflowCompilationStatus.VALIDATION_FAILED,
                    error_reason=f"Step '{step_id}' on application '{app_name}' is missing action."
                )

            # Resolve application capability
            reg_type, cap, canonical_app = self.capability_registry.resolve_application(app_name)
            if not cap:
                return CompiledWorkflow(
                    workflow_id=w_id,
                    goal=goal,
                    status=WorkflowCompilationStatus.UNSUPPORTED_CAPABILITY,
                    error_reason=f"Application '{app_name}' is unregistered and unsupported."
                )

            all_apps.add(canonical_app)

            # Validate action support
            if not cap.supports_action(action_name):
                if reg_type == ApplicationRegistrationType.UNREGISTERED_APPLICATION:
                    return CompiledWorkflow(
                        workflow_id=w_id,
                        goal=goal,
                        status=WorkflowCompilationStatus.UNSUPPORTED_CAPABILITY,
                        error_reason=f"Application '{app_name}' is UNREGISTERED. Action '{action_name}' is not supported."
                    )
                return CompiledWorkflow(
                    workflow_id=w_id,
                    goal=goal,
                    status=WorkflowCompilationStatus.UNSUPPORTED_CAPABILITY,
                    error_reason=f"Action '{action_name}' is unsupported on registered app '{canonical_app}'. Supported: {list(cap.actions.keys())}"
                )

            spec = cap.get_action(action_name)
            if not spec:
                return CompiledWorkflow(
                    workflow_id=w_id,
                    goal=goal,
                    status=WorkflowCompilationStatus.VALIDATION_FAILED,
                    error_reason=f"Specification for '{canonical_app}.{action_name}' not found."
                )

            # Parse data bindings
            data_bindings: List[DataBinding] = []
            for b in raw_bindings:
                if isinstance(b, dict):
                    data_bindings.append(DataBinding(
                        source_step_id=b["source_step_id"],
                        output_field=b["output_field"],
                        target_input_name=b["target_input_name"],
                    ))
                elif isinstance(b, DataBinding):
                    data_bindings.append(b)

            # Implicitly add data-binding sources to depends_on
            for db in data_bindings:
                if db.source_step_id not in depends_on:
                    depends_on.append(db.source_step_id)

            # Check required inputs
            missing = []
            bound_inputs = {db.target_input_name for db in data_bindings}
            for req in spec.required_inputs:
                if req not in provided_inputs or provided_inputs[req] in (None, ""):
                    if req not in bound_inputs:
                        missing.append(req)

            if missing:
                missing_inputs_map[step_id] = missing

            if spec.requires_confirmation:
                any_confirmation_required = True

            # Ensure executor delegate is defined
            executor = raw["executor_delegate"] if "executor_delegate" in raw else spec.executor_delegate
            if not executor:
                return CompiledWorkflow(
                    workflow_id=w_id,
                    goal=goal,
                    status=WorkflowCompilationStatus.VALIDATION_FAILED,
                    error_reason=f"Step '{step_id}' ({canonical_app}.{action_name}) lacks an executor delegate."
                )

            # Ensure verification strategy is defined for critical steps
            ver_strategy = raw["verification_strategy"] if "verification_strategy" in raw else spec.verification_strategy
            if spec.is_critical and not ver_strategy:
                return CompiledWorkflow(
                    workflow_id=w_id,
                    goal=goal,
                    status=WorkflowCompilationStatus.VALIDATION_FAILED,
                    error_reason=f"Critical step '{step_id}' ({canonical_app}.{action_name}) lacks a verification strategy."
                )

            step = CompiledStep(
                step_id=step_id,
                application=canonical_app,
                action=action_name,
                registration_type=reg_type,
                required_inputs=spec.required_inputs,
                provided_inputs=provided_inputs,
                input_bindings=data_bindings,
                output_fields=spec.output_fields,
                depends_on=depends_on,
                executor_delegate=executor,
                verification_strategy=ver_strategy,
                requires_confirmation=spec.requires_confirmation,
                is_critical=spec.is_critical,
                retry_policy=spec.retry_policy,
                metadata=raw.get("metadata", {}),
            )
            compiled_steps.append(step)
            step_id_map[step_id] = step

        # -------------------------------------------------------------
        # 2. Dependency & Data Flow Validation
        # -------------------------------------------------------------
        # Check all depends_on references exist
        for step in compiled_steps:
            for dep in step.depends_on:
                if dep not in step_id_map:
                    return CompiledWorkflow(
                        workflow_id=w_id,
                        goal=goal,
                        status=WorkflowCompilationStatus.VALIDATION_FAILED,
                        error_reason=f"Step '{step.step_id}' references non-existent dependency '{dep}'."
                    )

            # Check data binding source outputs exist
            for db in step.input_bindings:
                source_step = step_id_map.get(db.source_step_id)
                if not source_step:
                    return CompiledWorkflow(
                        workflow_id=w_id,
                        goal=goal,
                        status=WorkflowCompilationStatus.VALIDATION_FAILED,
                        error_reason=f"Step '{step.step_id}' binds data from non-existent step '{db.source_step_id}'."
                    )
                if db.output_field not in source_step.output_fields:
                    return CompiledWorkflow(
                        workflow_id=w_id,
                        goal=goal,
                        status=WorkflowCompilationStatus.VALIDATION_FAILED,
                        error_reason=(
                            f"Step '{step.step_id}' binds output field '{db.output_field}' which is not produced by "
                            f"source step '{source_step.step_id}' ({source_step.application}.{source_step.action}). "
                            f"Produced fields: {source_step.output_fields}"
                        )
                    )

        # -------------------------------------------------------------
        # 3. Cycle Detection & Topological Sort (Kahn's Algorithm)
        # -------------------------------------------------------------
        in_degree: Dict[str, int] = {s.step_id: len(s.depends_on) for s in compiled_steps}
        adj_list: Dict[str, List[str]] = {s.step_id: [] for s in compiled_steps}
        for s in compiled_steps:
            for dep in s.depends_on:
                adj_list[dep].append(s.step_id)

        queue = [s_id for s_id, deg in in_degree.items() if deg == 0]
        execution_order: List[str] = []

        while queue:
            curr = queue.pop(0)
            execution_order.append(curr)
            for neighbor in adj_list[curr]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        if len(execution_order) != len(compiled_steps):
            return CompiledWorkflow(
                workflow_id=w_id,
                goal=goal,
                status=WorkflowCompilationStatus.VALIDATION_FAILED,
                error_reason="Dependency cycle detected in workflow DAG. Cannot compile cyclic workflow."
            )

        # -------------------------------------------------------------
        # 4. Check for Missing Inputs (Clarification State)
        # -------------------------------------------------------------
        if missing_inputs_map:
            logger.info(f"[WorkflowCompiler] Workflow '{w_id}' requires clarification for missing inputs: {missing_inputs_map}")
            return CompiledWorkflow(
                workflow_id=w_id,
                goal=goal,
                status=WorkflowCompilationStatus.CLARIFICATION_REQUIRED,
                steps=compiled_steps,
                execution_order=execution_order,
                missing_inputs=missing_inputs_map,
                error_reason="Missing required inputs for one or more steps.",
                is_multi_app=len(all_apps) > 1,
                requires_confirmation=any_confirmation_required,
            )

        # -------------------------------------------------------------
        # 5. Successful Compilation
        # -------------------------------------------------------------
        is_multi_app = len(all_apps) > 1
        logger.info(
            f"[WorkflowCompiler] Successfully compiled workflow '{w_id}' with {len(compiled_steps)} step(s). "
            f"Multi-app={is_multi_app}. Execution order={execution_order}. RequiresConfirmation={any_confirmation_required}"
        )

        return CompiledWorkflow(
            workflow_id=w_id,
            goal=goal,
            status=WorkflowCompilationStatus.COMPILED,
            steps=compiled_steps,
            execution_order=execution_order,
            missing_inputs={},
            error_reason=None,
            is_multi_app=is_multi_app,
            requires_confirmation=any_confirmation_required,
        )
