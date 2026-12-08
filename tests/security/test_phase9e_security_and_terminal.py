"""
Phase 9E Security, Terminal Verification Parity & REST/WS Control-Plane Tests.
Covers:
- WP13: terminal.execute has_verification=True, direct verify() via ToolCallingLayer,
  timeout/cancel failure preservation, scheduler VerifierAgent parity.
- WP6 / Security: forbidden bypass flag rejection across TaskModificationRequest,
  PlanValidator.validate_replacement, and POST /api/tasks/{task_id}/modify;
  cross-session isolation; REST/WS plan_history & MODIFY_TASK projection parity.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from contracts.action_result import ActionResult
from contracts.agents.orchestration import TaskModificationRequest
from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.task_state import CanonicalTaskState
from contracts.action_schema import ToolCallRequest
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.registry import VerificationRegistry


# ---------------------------------------------------------------------------
# WP13: terminal.execute Direct & Scheduler Verification Parity
# ---------------------------------------------------------------------------


def test_wp13_terminal_execute_has_verification_enabled():
    from capabilities.terminal.tools import TerminalExecuteTool

    tool = TerminalExecuteTool()
    assert tool.has_verification is True


def test_wp13_terminal_execute_direct_calling_layer_verifies_success(tmp_path):
    from capabilities.terminal.tools import TerminalExecuteTool

    reg = ToolRegistry()
    reg.register(TerminalExecuteTool())
    layer = ToolCallingLayer(reg)

    req = ToolCallRequest(
        tool_name="terminal.execute",
        arguments={"command": "echo hello-9e", "cwd": str(tmp_path)},
        requested_by="test_wp13",
        session_id="sess_term",
    )
    with patch("capabilities.terminal.tools.execute_command", return_value=(True, "hello-9e")):
        res = layer.execute(req)

    assert res.success is True
    assert res.verified is True
    assert res.verification_status == "VERIFIED"


def test_wp13_terminal_execute_nonzero_or_timeout_fails_closed(tmp_path):
    from capabilities.terminal.tools import TerminalExecuteTool

    reg = ToolRegistry()
    reg.register(TerminalExecuteTool())
    layer = ToolCallingLayer(reg)

    req = ToolCallRequest(
        tool_name="terminal.execute",
        arguments={"command": "echo slow-9e", "cwd": str(tmp_path)},
        requested_by="test_wp13",
        session_id="sess_term",
    )
    with patch("capabilities.terminal.tools.execute_command", return_value=(False, "Command timed out after 5s")):
        res = layer.execute(req)

    assert res.success is False
    assert res.verified is False
    assert res.error_type == "TimeoutError"


def test_wp13_scheduler_terminal_verifier_parity(tmp_path):
    from bootstrap.capabilities import create_default_tool_registry
    from capabilities.terminal.verification import TerminalVerifier
    from orchestration.scheduling.scheduler import DeterministicScheduler
    from orchestration.task_graph.task import Task

    vreg = VerificationRegistry()
    vreg.register_verifier("terminal.execute", TerminalVerifier())
    treg = create_default_tool_registry()
    sched = DeterministicScheduler(tool_calling_layer=ToolCallingLayer(treg))

    step = Task(
        task_id="step_term_1",
        goal="Run echo verification",
        tool_name="terminal.execute",
        tool_arguments={"command": "echo ok", "cwd": str(tmp_path)},
    )
    ok_res = ActionResult(
        success=True,
        action="terminal.execute",
        data={"returncode": 0, "stdout": "ok", "stderr": "", "cwd": str(tmp_path)},
        verified=True,
        verification_status="VERIFIED",
    )
    out = sched._verify_assigned_step(step, ok_res)
    assert out.verified is True

    bad_res = ActionResult(
        success=True,
        action="terminal.execute",
        data={"returncode": 2, "stdout": "", "stderr": "boom", "cwd": str(tmp_path)},
        verified=True,
        verification_status="VERIFIED",
    )
    bad_out = sched._verify_assigned_step(step, bad_res)
    assert bad_out.verified is False


# ---------------------------------------------------------------------------
# Security: Forbidden Bypass Keys, Cross-Session Rejection & REST/WS Parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "forbidden_key",
    [
        "bypass_approval",
        "confirmed",
        "skip_verification",
        "force_verified",
        "trusted_override",
        "tool_reported_verified",
    ],
)
def test_phase9e_forbids_control_flag_injection(forbidden_key):
    with pytest.raises(ValueError, match="forbidden"):
        TaskModificationRequest(
            parent_task_id="task_sec_1",
            session_id="sess_1",
            updated_parameters={forbidden_key: True},
        )

    from orchestration.planning.validator import PlanValidationError, PlanValidator

    validator = PlanValidator(tool_registry=ToolRegistry())
    with pytest.raises(ValueError, match="forbidden"):
        StepPlanContract(
            step_id="s1",
            goal="Run",
            tool_name="",
            tool_args={},
            context={forbidden_key: True},
        )

    # Also verify PlanValidator independently catches unvalidated / post-mutated forbidden keys
    raw_step = StepPlanContract.model_construct(
        step_id="s1",
        goal="Run",
        tool_name="",
        tool_args={},
        dependencies=[],
        context={forbidden_key: True},
        expected_outputs=[],
        expected_postconditions=[],
        recovery_eligible=True,
    )
    bad_plan = PlanProposalContract.model_construct(
        task_id="task_sec_1",
        session_id="sess_1",
        goal="Modified goal",
        steps=[raw_step],
        plan_id="plan_bad",
        plan_version=1,
    )
    with pytest.raises((PlanValidationError, Exception)):
        validator.validate_replacement(bad_plan, expected_task_id="task_sec_1")


def test_phase9e_rest_modify_and_plan_history_endpoints(tmp_path):
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown
    from capabilities.terminal.tools import TerminalExecuteTool
    from server.app import create_app
    from server.auth import verify_token

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "rest9e.db"))
    try:
        from bootstrap.capabilities import create_default_tool_registry
        from persistence.task_state_store import TaskStateStore
        from orchestration.orchestrator import set_orchestrator

        TaskStateStore.set_instance(rt.task_store)
        set_orchestrator(rt.orchestrator)

        treg = create_default_tool_registry()
        rt.scheduler.tool_calling_layer.registry = treg

        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="task_rest_1",
                goal="Open calculator",
                session_id="sess_rest",
                status="PAUSED",
            )
        )
        rt.task_store.save_task_plan(
            "plan_task_rest_1_v1",
            "task_rest_1",
            1,
            {"graph_id": "plan_task_rest_1_v1", "tasks": []},
            status="VALIDATED",
        )

        app = create_app()
        app.dependency_overrides[verify_token] = lambda: "test-token"
        client = TestClient(app)

        # Forbidden flag rejected 400
        bad = client.post(
            "/api/tasks/task_rest_1/modify",
            json={"updated_parameters": {"bypass_approval": True}, "session_id": "sess_rest"},
        )
        assert bad.status_code == 400

        # Cross-session modification rejected cleanly
        cross = client.post(
            "/api/tasks/task_rest_1/modify",
            json={
                "updated_goal": "Check weather in Pune",
                "updated_parameters": {"destination": "Pune"},
                "session_id": "sess_attacker",
            },
        )
        assert cross.status_code == 200
        assert cross.json()["accepted"] is False
        assert cross.json()["status"] == "REJECTED"

        # Authorized modification creates v2 cleanly & surfaces in detail plan_history
        ok = client.post(
            "/api/tasks/task_rest_1/modify",
            json={
                "updated_goal": "Check weather in Pune",
                "updated_parameters": {"city": "Pune"},
                "session_id": "sess_rest",
                "reason": "Change city to Pune",
            },
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["accepted"] is True
        assert body["active_plan_version"] == 2
        assert body["active_plan_id"] == "plan_task_rest_1_v2"

        detail = client.get("/api/tasks/task_rest_1").json()
        assert detail["active_plan_version"] == 2
        assert detail["active_plan_id"] == "plan_task_rest_1_v2"
        assert len(detail["plan_history"]) == 2
        assert detail["plan_history"][0]["status"] == "SUPERSEDED"
        assert detail["plan_history"][1]["is_active"] is True
    finally:
        shutdown(rt)


def test_phase9e_websocket_modify_task_handler(tmp_path):
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown
    from orchestration.orchestrator import set_orchestrator
    from persistence.task_state_store import TaskStateStore
    from server.ws import WebSocketConnectionManager

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "ws9e.db"))
    try:
        TaskStateStore.set_instance(rt.task_store)
        set_orchestrator(rt.orchestrator)

        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="task_ws_1",
                goal="Open notepad",
                session_id="sess_ws",
                status="PAUSED",
            )
        )
        rt.task_store.save_task_plan(
            "plan_task_ws_1_v1",
            "task_ws_1",
            1,
            {"graph_id": "plan_task_ws_1_v1", "tasks": []},
            status="VALIDATED",
        )

        sent = []

        class _FakeWS:
            async def send_text(self, text: str) -> None:
                sent.append(json.loads(text))

        ws_mgr = WebSocketConnectionManager()
        fake_ws = _FakeWS()
        ws_mgr._client_sessions[fake_ws] = "sess_ws"

        async def _run():
            ws_mgr._connection_locks[fake_ws] = asyncio.Lock()
            await ws_mgr.handle_client_message(
                fake_ws,
                json.dumps(
                    {
                        "type": "MODIFY_TASK",
                        "task_id": "task_ws_1",
                        "updated_goal": "Check weather in Mumbai",
                        "updated_parameters": {"city": "Mumbai"},
                        "reason": "WS update",
                    }
                ),
            )

        asyncio.run(_run())
        assert len(sent) == 1
        assert sent[0]["type"] == "MODIFY_TASK_RESULT"
        assert sent[0]["data"]["accepted"] is True
        assert sent[0]["data"]["active_plan_version"] == 2
    finally:
        shutdown(rt)
