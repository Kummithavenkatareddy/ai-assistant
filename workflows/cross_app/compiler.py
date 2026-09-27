"""
Cross-App Workflow Compiler for Sam V2.
Migrated to workflows/cross_app/compiler.py during Phase E8.

Specialized compiler for multi-application, cross-domain workflow topologies.
"""

from __future__ import annotations

import uuid
from typing import Dict, List, Optional, Any, Set

from logs.logger import logger
from core.capability_registry import CapabilityRegistry
from workflows.base.compiler import (
    WorkflowCompiler,
    CompiledWorkflow,
    CompiledStep,
    DataBinding,
    WorkflowCompilationStatus,
)
from workflows.cross_app.bindings import CrossAppDataBinding, BindingValidator


class CrossAppWorkflowCompiler(WorkflowCompiler):
    """
    Compiler specializing in multi-application workflows with cross-domain data dependencies.
    Ensures:
    1. Cross-app capability and tool resolution
    2. Explicit DataBinding flow between different application boundaries
    3. DAG acyclicity across application nodes
    4. Confirmation preservation for sensitive cross-app operations
    """

    def __init__(self, capability_registry: Optional[CapabilityRegistry] = None) -> None:
        super().__init__(capability_registry=capability_registry)

    def compile_cross_app_workflow(
        self,
        goal: str,
        raw_steps: List[Dict[str, Any]],
        context_data: Optional[Dict[str, Any]] = None,
        workflow_id: Optional[str] = None,
    ) -> CompiledWorkflow:
        """
        Compiles a cross-application workflow and validates multi-app integrity.
        """
        # 1. Perform canonical base compilation
        compiled_wf = self.compile_workflow(
            goal=goal,
            raw_steps=raw_steps,
            context_data=context_data,
            workflow_id=workflow_id,
        )

        if compiled_wf.status != WorkflowCompilationStatus.COMPILED:
            return compiled_wf

        # 2. Validate Cross-App Data Binding Integrity
        step_outputs = {s.step_id: s.output_fields for s in compiled_wf.steps}
        all_bindings: List[DataBinding] = []
        for s in compiled_wf.steps:
            all_bindings.extend(s.input_bindings)

        valid_bindings, bind_err = BindingValidator.validate_bindings(all_bindings, step_outputs)
        if not valid_bindings:
            return CompiledWorkflow(
                workflow_id=compiled_wf.workflow_id,
                goal=goal,
                status=WorkflowCompilationStatus.VALIDATION_FAILED,
                error_reason=f"Cross-app data binding validation failed: {bind_err}",
                is_multi_app=compiled_wf.is_multi_app,
                requires_confirmation=compiled_wf.requires_confirmation,
            )

        logger.info(
            f"[CrossAppWorkflowCompiler] Successfully compiled cross-app workflow '{compiled_wf.workflow_id}' "
            f"spanning {len(set(s.application for s in compiled_wf.steps))} applications."
        )
        return compiled_wf


__all__ = [
    "CrossAppWorkflowCompiler",
]
