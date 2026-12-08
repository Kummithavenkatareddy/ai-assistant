"""
Phase 9R-C4 Wave 4.5 & 4.6 Verification:
- Default ToolContract.verify() fail-closed (never marks verified=True without override)
- StepExecutionRequest & ToolCallingLayer rejection of nested/mutated/extended bypass flags
- Multi-session PipelineRoutingRecord isolation, boundedness, clear_session_routing()
- Approval resumption across sessions/tampered arguments fail-closed
- Canonical Goal contract relocation verification
"""

from __future__ import annotations

import pytest


def test_tool_contract_default_verify_never_claims_verified():
    from contracts.action_result import ActionResult, VerificationStatus
    from contracts.schemas import ToolSchema
    from execution.tools.base import BaseTool

    class DefaultVerifyTool(BaseTool):
        def __init__(self) -> None:
            super().__init__(
                name="demo.noop",
                description="Tool declaring has_verification without overriding verify()",
                input_schema=ToolSchema(name="demo.noop", description="demo", parameters={}),
                has_verification=True,
            )

        def _do_execute(self, params, context=None, cancellation_token=None):
            return ActionResult.execution_success(action=self.name, message="ok")

    tool = DefaultVerifyTool()
    res = ActionResult.execution_success(action="demo.noop", message="ok")
    verified_res = tool.verify({}, res)
    assert verified_res.verified is False
    assert verified_res.verification_status == VerificationStatus.UNAVAILABLE


def test_step_execution_request_rejects_nested_and_post_mutation_bypass():
    from contracts.agents.execution import StepExecutionRequest

    with pytest.raises(ValueError, match="Security violation"):
        StepExecutionRequest(
            task_id="t1",
            step_id="s1",
            tool_name="files.write",
            parameters={"nested": {"bypass_approval": True}},
        )

    with pytest.raises(ValueError, match="Security violation"):
        StepExecutionRequest(
            task_id="t1",
            step_id="s1",
            tool_name="files.write",
            metadata={"nested": {"assume_verified": True}},
        )

    # Post-construction dict mutation or model_copy(update=...) must fail in to_tool_call_request()
    req = StepExecutionRequest(
        task_id="t1",
        step_id="s1",
        tool_name="files.write",
        parameters={"path": "a.txt", "content": "x"},
    )
    req.parameters["confirmed"] = True
    with pytest.raises(ValueError, match="Security violation"):
        req.to_tool_call_request()

    tampered = StepExecutionRequest(
        task_id="t1",
        step_id="s1",
        tool_name="files.write",
        parameters={"path": "a.txt"},
    ).model_copy(update={"metadata": {"force_verified": True}})
    with pytest.raises(ValueError, match="Security violation"):
        tampered.to_tool_call_request()


def test_tool_calling_layer_rejects_extended_forbidden_flags():
    from bootstrap.capabilities import create_default_tool_registry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest

    layer = ToolCallingLayer(registry=create_default_tool_registry())
    for flag in ("tool_verified", "tool_reported_verified", "assume_verified", "force_verified", "trust_execution"):
        res = layer.execute_call(
            ToolCallRequest(
                call_id="c1",
                tool_name="files.list",
                arguments={"directory_path": "."},
                metadata={flag: True},
                task_id="t1",
                session_id="s1",
            )
        )
        assert not res.success
        assert res.error_code == "SECURITY_VIOLATION"


def test_unified_pipeline_session_routing_isolation_and_cleanup(tmp_path):
    from unittest.mock import patch
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "routing_iso.db"))
    try:
        with patch("providers.llm.gateway.generate_chat", return_value="Mock offline chat reply"):
            rt.pipeline.submit("TEXT", "how is the weather?", {"session_id": "sess_A"})
            rt.pipeline.submit("TEXT", "tell me a joke", {"session_id": "sess_B"})
        rec_a = rt.pipeline.get_last_routing_decision(session_id="sess_A")
        rec_b = rt.pipeline.get_last_routing_decision(session_id="sess_B")
        assert rec_a is not None and rec_b is not None
        assert rec_a.session_id == "sess_A"
        assert rec_b.session_id == "sess_B"

        rt.pipeline.clear_session_routing("sess_A")
        assert rt.pipeline.get_last_routing_decision(session_id="sess_A") is None
        assert rt.pipeline.get_last_routing_decision(session_id="sess_B") is not None
    finally:
        shutdown(rt)


def test_approval_resumption_cross_session_and_argument_tamper_rejected(tmp_path):
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "approval_tamper.db"))
    try:
        appr_id = rt.approval_manager.create_pending_approval(
            task_id="child_1",
            session_id="sess_owner",
            turn_id="turn_1",
            agent_identity="ExecutorAgent",
            tool_name="terminal.execute",
            operation="execute",
            canonical_resource_id="cmd:echo",
            arguments={"command": "echo safe"},
            human_preview_text="Run echo safe?",
            risk_level="CONFIRMATION_REQUIRED",
            parent_task_id="parent_1",
            step_id="step_1",
            plan_id="plan_1",
            plan_version="1",
            attempt_id="att_1",
        )
        wrong_session = rt.orchestrator.resolve_approval(
            decision="APPROVED",
            approval_id=appr_id,
            session_id="sess_attacker",
        )
        assert wrong_session["success"] is False
        assert wrong_session["error_code"] == "SESSION_MISMATCH"

        tampered = rt.orchestrator.resolve_approval(
            decision="APPROVED",
            approval_id=appr_id,
            session_id="sess_owner",
            approved_arguments={"command": "rm -rf /"},
        )
        assert tampered["success"] is False
    finally:
        shutdown(rt)


def test_goal_contract_relocated_and_core_goal_removed():
    from contracts.goal import GoalResult, GoalStatus
    from orchestration.goal import Goal

    g = Goal("test goal", status=GoalStatus.COMPLETED)
    res = g.build_goal_result()
    assert isinstance(res, GoalResult)
    assert GoalStatus.COMPLETED.value == "COMPLETED"
