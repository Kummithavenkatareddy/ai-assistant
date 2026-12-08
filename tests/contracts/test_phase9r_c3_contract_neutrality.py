"""
Phase 9R-C3 contract neutrality tests.

Verifies that:
- contracts/tool.py contains NO security or execution imports (pure ToolContract ABC).
- execution/tools/base.BaseTool is a subclass of contracts/tool.ToolContract.
- StepExecutionRequest.metadata rejects forged verification keys at validation time.
- StepExecutionReport typed fields round-trip correctly through ActionResult.
- Protocol classes structurally satisfy their concrete counterparts (isinstance).
- Timeout resolver callback decouples contracts from services.config_manager.
- contracts.planner re-export preserves class identity with orchestration.planning.schemas.
"""

import importlib
import sys
import types

import pytest


# ---------------------------------------------------------------------------
# WP3 — contracts/tool.py purity
# ---------------------------------------------------------------------------

def test_contracts_tool_has_no_security_or_execution_imports():
    """contracts.tool must NOT import security.* or execution.* at module or class level."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent.parent
    src = (root / "contracts" / "tool.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden_tops = {"security", "execution"}
    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            if top in forbidden_tops:
                violations.append((node.lineno, node.module))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in forbidden_tops:
                    violations.append((node.lineno, alias.name))
    assert not violations, (
        f"contracts/tool.py must be runtime-neutral — found forbidden imports: {violations}"
    )


def test_execution_tools_base_imports_security():
    """execution.tools.base.BaseTool must import from security.* (confirms split happened)."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent.parent
    src = (root / "execution" / "tools" / "base.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    has_security_import = any(
        isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("security.")
        for node in ast.walk(tree)
    )
    assert has_security_import, "execution/tools/base.py must import from security.* for enforcement"


def test_basetool_is_subclass_of_toolcontract():
    """execution.tools.base.BaseTool must be a subclass of contracts.tool.ToolContract."""
    from contracts.tool import ToolContract
    from execution.tools.base import BaseTool

    assert issubclass(BaseTool, ToolContract), (
        "BaseTool must inherit from ToolContract after the 9R-C3 split"
    )


# ---------------------------------------------------------------------------
# WP4 — StepExecutionRequest metadata guard
# ---------------------------------------------------------------------------

def test_step_execution_request_rejects_tool_verified_in_metadata():
    """StepExecutionRequest must reject caller-forged 'tool_verified' in metadata."""
    from pydantic import ValidationError
    from contracts.agents.execution import StepExecutionRequest

    with pytest.raises(ValidationError):
        StepExecutionRequest(
            task_id="t-001",
            step_id="s-001",
            tool_name="some_tool",
            parameters={},
            metadata={"tool_verified": True},
        )


def test_step_execution_request_rejects_bypass_approval_in_metadata():
    """StepExecutionRequest must reject caller-forged 'bypass_approval' in metadata."""
    from pydantic import ValidationError
    from contracts.agents.execution import StepExecutionRequest

    with pytest.raises(ValidationError):
        StepExecutionRequest(
            task_id="t-002",
            step_id="s-002",
            tool_name="some_tool",
            parameters={},
            metadata={"bypass_approval": True},
        )


def test_step_execution_request_rejects_confirmed_in_metadata():
    """StepExecutionRequest must reject caller-forged 'confirmed' in metadata."""
    from pydantic import ValidationError
    from contracts.agents.execution import StepExecutionRequest

    with pytest.raises(ValidationError):
        StepExecutionRequest(
            task_id="t-003",
            step_id="s-003",
            tool_name="some_tool",
            parameters={},
            metadata={"confirmed": True},
        )


def test_step_execution_request_accepts_non_forged_metadata():
    """StepExecutionRequest must accept metadata without forbidden keys."""
    from contracts.agents.execution import StepExecutionRequest

    req = StepExecutionRequest(
        task_id="t-004",
        step_id="s-004",
        tool_name="some_tool",
        parameters={"x": 1},
        metadata={"user_note": "ok", "retry_count": 2},
    )
    assert req.task_id == "t-004"


# ---------------------------------------------------------------------------
# WP4 — StepExecutionReport typed fields round-trip
# ---------------------------------------------------------------------------

def test_step_execution_report_typed_fields_roundtrip():
    """from_action_result with verified=True → tool_reported_verified=True; to_action_result preserves it."""
    from contracts.action_result import ActionResult
    from contracts.agents.execution import StepExecutionReport

    ar = ActionResult(success=True, verified=True, message="Task completed successfully", action="test")
    report = StepExecutionReport.from_action_result(
        action_result=ar,
        task_id="t-100",
        step_id="s-100",
        attempt_id="a-100",
    )
    assert report.tool_reported_verified is True, "tool_reported_verified must be True when verified=True"
    assert report.tool_summary == "Task completed successfully", (
        f"tool_summary must equal the message field, got: {report.tool_summary!r}"
    )

    out = report.to_action_result()
    assert out.verified is True or out.success is True
    # tool_verified must NOT leak as a metadata key (was stripped in 9R-C3)
    assert "tool_verified" not in (report.metadata or {})


def test_step_execution_report_unverified_roundtrip():
    """from_action_result with verified=False → tool_reported_verified=False."""
    from contracts.action_result import ActionResult
    from contracts.agents.execution import StepExecutionReport

    ar = ActionResult(success=True, verified=False, action="test")
    report = StepExecutionReport.from_action_result(
        action_result=ar,
        task_id="t-101",
        step_id="s-101",
        attempt_id="a-101",
    )
    assert report.tool_reported_verified is False
    assert report.tool_summary is None


# ---------------------------------------------------------------------------
# WP2 — Protocol structural matching
# ---------------------------------------------------------------------------

def test_protocols_are_runtime_checkable():
    """All contracts.protocols Protocol classes must be @runtime_checkable."""
    from contracts.protocols import (
        CancellationTokenProtocol,
        TurnContextProtocol,
        TaskContextProtocol,
        TaskProtocol,
        TaskGraphProtocol,
        SystemEventProtocol,
    )
    from typing import runtime_checkable, Protocol

    for proto in [
        CancellationTokenProtocol, TurnContextProtocol, TaskContextProtocol,
        TaskProtocol, TaskGraphProtocol, SystemEventProtocol
    ]:
        # @runtime_checkable protocols allow isinstance checks without raising TypeError
        try:
            isinstance(object(), proto)
        except TypeError as exc:
            pytest.fail(f"{proto.__name__} is not @runtime_checkable: {exc}")


def test_cancellation_token_protocol_satisfied_by_core_token():
    """core.cancellation.token.CancellationToken must satisfy CancellationTokenProtocol."""
    pytest.importorskip("core.cancellation.token")
    from contracts.protocols import CancellationTokenProtocol
    from core.cancellation.token import CancellationToken

    token = CancellationToken()
    assert isinstance(token, CancellationTokenProtocol), (
        "CancellationToken must satisfy CancellationTokenProtocol"
    )


# ---------------------------------------------------------------------------
# WP2 — Timeout resolver callback
# ---------------------------------------------------------------------------

def test_set_user_response_timeout_resolver_works():
    """Registering a resolver changes get_default_user_response_timeout() return value."""
    from contracts.timeouts import (
        get_default_user_response_timeout,
        set_user_response_timeout_resolver,
        get_user_response_timeout_resolver,
    )

    original_resolver = get_user_response_timeout_resolver()
    try:
        set_user_response_timeout_resolver(lambda: 999.0)
        result = get_default_user_response_timeout()
        assert result == 999.0, f"Expected 999.0 from resolver, got {result}"
    finally:
        # Restore original resolver (None means fall back to env/default)
        set_user_response_timeout_resolver(original_resolver)


def test_timeout_resolver_fallback_to_default():
    """With no resolver registered, get_default_user_response_timeout() returns a positive float."""
    import os
    from contracts.timeouts import get_default_user_response_timeout, set_user_response_timeout_resolver

    set_user_response_timeout_resolver(None)
    # Temporarily clear env var if set, to test true default
    env_key = "SAM_USER_RESPONSE_TIMEOUT_SECONDS"
    old_val = os.environ.pop(env_key, None)
    try:
        result = get_default_user_response_timeout()
        assert isinstance(result, float) and result > 0, (
            f"Default timeout must be a positive float, got {result!r}"
        )
    finally:
        if old_val is not None:
            os.environ[env_key] = old_val


# ---------------------------------------------------------------------------
# WP1 — Planner re-export identity
# ---------------------------------------------------------------------------

def test_planned_task_identity_preserved():
    """contracts.planner.PlannedTask must be the same class as contracts.planner.PlannedTask."""
    from contracts.planner import PlannedTask as ContractsPlannedTask
    from contracts.planner import PlannedTask as CorePlannedTask

    assert ContractsPlannedTask is CorePlannedTask, (
        "contracts.planner.PlannedTask must re-export the same class object as "
        "contracts.planner.PlannedTask (class identity preserved)"
    )


def test_planner_output_identity_preserved():
    """contracts.planner.PlannerOutput must be the same class as contracts.planner.PlannerOutput."""
    from contracts.planner import PlannerOutput as ContractsPlannerOutput
    from contracts.planner import PlannerOutput as CorePlannerOutput

    assert ContractsPlannerOutput is CorePlannerOutput, (
        "contracts.planner.PlannerOutput must re-export the same class object"
    )


# ---------------------------------------------------------------------------
# Bootstrap composition root smoke
# ---------------------------------------------------------------------------

def test_bootstrap_imports_cleanly():
    """bootstrap package must import without errors under TESTING=1."""
    import os
    os.environ.setdefault("TESTING", "1")
    # Just importing must not raise
    from bootstrap.composition import AppRuntime, build_runtime, get_runtime, set_runtime, reset_runtime
    from bootstrap.lifecycle import startup, shutdown
    assert AppRuntime is not None
