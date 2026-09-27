"""
Cross-App Workflows Package for Sam V2.
Canonical cross-application workflow compilation, data bindings, and execution state machine.
Consolidated during Phase E8.
"""

from workflows.cross_app.bindings import (
    CrossAppDataBinding,
    BindingValidator,
)
from workflows.cross_app.compiler import (
    CrossAppWorkflowCompiler,
)
from workflows.cross_app.workflow import (
    CrossAppWorkflow,
)

__all__ = [
    "CrossAppDataBinding",
    "BindingValidator",
    "CrossAppWorkflowCompiler",
    "CrossAppWorkflow",
]
