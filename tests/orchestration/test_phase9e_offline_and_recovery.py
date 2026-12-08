"""
Phase 9E WP9 (Deterministic Offline Planning & Provider Failure Modes) +
WP10 (Crash Recovery During Plan Modification / Supersession, including real
subprocess kill/restart) Tests.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

import pytest
from pydantic_ai.models.test import TestModel

from agents.planner_agent import PydanticAIPlannerAgent
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.action_result import ActionResult
from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.capability import ApplicationRegistrationType
from contracts.task_state import CanonicalTaskState
from contracts.schemas import PermissionLevel, ToolSchema
from execution.tools.base import BaseTool
from execution.tools.registry import ToolRegistry
from interaction.sessions.context import SessionContext, TurnContext
from orchestration.planning.planner import OfflinePlanningError, Planner
from orchestration.planning.validator import PlanValidationError, PlanValidator


# ---------------------------------------------------------------------------
# WP9: Deterministic Offline Planning & Provider Failure Mode Parity
# ---------------------------------------------------------------------------


class _FailingPlannerAgent:
    """Simulates provider errors (401, 403, 429, 503, timeout, bad JSON, crash)."""

    def __init__(self, exc: Exception):
        self._exc = exc
        self.calls = 0

    def plan_sync(self, context, cancellation_token=None, timeout=None):
        self.calls += 1
        raise self._exc


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("HTTP 401 Unauthorized: invalid API key"),
        RuntimeError("HTTP 403 Forbidden: billing or quota disabled"),
        RuntimeError("HTTP 429 Too Many Requests: rate limit exceeded"),
        RuntimeError("HTTP 503 Service Unavailable"),
        ConnectionError("Network connection refused"),
        TimeoutError("LLM request timed out after 30s"),
        ValueError("Empty or malformed JSON output from model"),
    ],
)
def test_wp9_offline_deterministic_fallback_handles_all_provider_failures(exc):
    from bootstrap.capabilities import create_default_tool_registry

    reg = create_default_tool_registry()
    agent = _FailingPlannerAgent(exc)
    planner = Planner(tool_registry=reg, validator=PlanValidator(tool_registry=reg), planner_agent=agent)
    sess = SessionContext(session_id="sess_off")
    turn = TurnContext(turn_id="turn_off", session_id="sess_off")

    proposal = planner.plan_replacement(
        sess,
        turn,
        task_id="t_off_1",
        updated_goal="Check the weather in Chennai",
        updated_parameters={"city": "Chennai"},
        previous_plan=None,
        reconciled_steps=[],
    )
    assert agent.calls == 1
    assert isinstance(proposal, PlanProposalContract)
    assert len(proposal.steps) == 1
    assert proposal.steps[0].tool_name == "weather.query"


def test_wp9_ambiguous_offline_modification_requires_clarification_not_crash():
    from bootstrap.capabilities import create_default_tool_registry

    reg = create_default_tool_registry()
    planner = Planner(
        tool_registry=reg,
        validator=PlanValidator(tool_registry=reg),
        planner_agent=_FailingPlannerAgent(ConnectionError("offline")),
    )
    with pytest.raises(OfflinePlanningError) as exc_info:
        planner.plan_replacement(
            SessionContext(session_id="sess_off"),
            TurnContext(turn_id="turn_clar", session_id="sess_off"),
            task_id="t_off_clar",
            updated_goal="Actually change it instead",
            updated_parameters={},
            previous_plan=None,
            reconciled_steps=[],
        )
    assert exc_info.value.error_code == "OFFLINE_CLARIFICATION_REQUIRED"
    assert exc_info.value.clarification_question


def test_wp9_orchestrator_offline_clarification_transitions_waiting_for_user(tmp_path):
    from contracts.agents.orchestration import OrchestrationRequest

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "wp9_clar.db"))
    try:
        req = OrchestrationRequest(
            task_id="t_wp9_clar",
            goal="Change destination to Chennai instead",
            session_id="sess_wp9",
            conversation_id="conv_wp9",
        )
        # Seed failing provider so initial offline planning triggers clarification
        with pytest.MonkeyPatch.context() as mp:
            from agents.planner_agent import PlannerAgent

            mp.setattr(PlannerAgent, "plan_sync", lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("offline")))
            res = rt.orchestrator.submit_task(req)
        task = rt.task_store.get_canonical_task("t_wp9_clar")
        assert task.status == "WAITING_FOR_USER"
        assert res.status == "WAITING_FOR_USER"
    finally:
        shutdown(rt)


class _DummySendTool(BaseTool):
    def __init__(self):
        super().__init__(
            name="whatsapp.send_message",
            description="Dummy send",
            input_schema=ToolSchema(name="whatsapp.send_message", description="Send", parameters={}),
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
        )

    def _do_execute(self, params, context=None, cancellation_token=None):
        return ActionResult(success=True, action=self.name, data={}, verified=True)


def test_wp9_validator_rejects_stale_refs_and_uncertain_reuse_and_duplicates():
    reg = ToolRegistry()
    reg.register(_DummySendTool())
    validator = PlanValidator(tool_registry=reg)

    stale_el = PlanProposalContract(
        task_id="t_val",
        goal="Click updated button",
        steps=[StepPlanContract(step_id="s1", goal="Click", tool_name="", tool_args={"element_ref": "stale_btn_9"})],
    )
    with pytest.raises(PlanValidationError, match="stale"):
        validator.validate_replacement(stale_el, expected_task_id="t_val")

    stale_obs = PlanProposalContract(
        task_id="t_val",
        goal="Use old observation",
        steps=[StepPlanContract(step_id="s1", goal="Use obs", tool_name="", tool_args={"observation_ref": "obs_old_1"})],
    )
    with pytest.raises(PlanValidationError, match="stale"):
        validator.validate_replacement(
            stale_obs,
            expected_task_id="t_val",
            prior_plan_data={"tasks": [{"task_id": "s0", "input_context": {"observation_id": "obs_old_1"}}]},
        )

    uncertain = PlanProposalContract(
        task_id="t_val",
        goal="Retry uncertain step",
        steps=[StepPlanContract(step_id="s1", goal="Re-run", tool_name="", tool_args={})],
    )
    with pytest.raises(PlanValidationError, match="uncertainty"):
        validator.validate_replacement(
            uncertain,
            expected_task_id="t_val",
            uncertain_steps=[{"step_id": "s1", "tool_name": "whatsapp.send_message"}],
        )

    dup_side_effect = PlanProposalContract(
        task_id="t_val",
        goal="Double send",
        steps=[
            StepPlanContract(step_id="s1", goal="Send 1", tool_name="whatsapp.send_message", tool_args={"recipient": "A", "message": "Hi"}),
            StepPlanContract(step_id="s2", goal="Send 2", tool_name="whatsapp.send_message", tool_args={"recipient": "A", "message": "Hi"}),
        ],
    )
    # Without registry check (ToolRegistry()), duplicate non-idempotent args trigger contradiction guard
    with pytest.raises(PlanValidationError, match="duplicate"):
        validator.validate_replacement(dup_side_effect, expected_task_id="t_val")


# ---------------------------------------------------------------------------
# WP10: Durable Crash Recovery During Plan Modification / Supersession
# ---------------------------------------------------------------------------


def test_wp10_recovery_after_crash_during_fencing_parks_safely_never_resurrects_v1(tmp_path):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "rec_fence.db"))
    try:
        store = rt.task_store
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="t_rec_fence",
                goal="Open notepad",
                session_id="sess_rec",
                status="RUNNING",
                active_plan_id="plan_t_rec_fence_v1",
                active_plan_version=1,
            )
        )
        store.persist_lifecycle_event(
            "t_rec_fence",
            "REQUEST_ACCEPTED",
            {"task_id": "t_rec_fence", "goal": "Open notepad", "session_id": "sess_rec", "conversation_id": "conv_rec", "metadata": {}},
        )
        store.save_task_plan(
            "plan_t_rec_fence_v1",
            "t_rec_fence",
            1,
            {"graph_id": "plan_t_rec_fence_v1", "tasks": [{"task_id": "t_rec_fence:v1:s1", "step_id": "s1", "parent_task_id": "t_rec_fence", "goal": "Open notepad", "tool_name": "desktop.open_app", "tool_arguments": {"app_name": "notepad"}, "dependencies": [], "input_context": {}, "required_resources": [], "timeout": 30.0}]},
            status="VALIDATED",
        )
        # Simulate fencing committed, crash happened before v2 was activated!
        adm = store.admit_modification_and_fence_tx(
            modification_request_id="mod_crash_1",
            parent_task_id="t_rec_fence",
            session_id="sess_rec",
            expected_plan_id="plan_t_rec_fence_v1",
            expected_plan_version=1,
        )
        assert adm["admitted"] is True
    finally:
        shutdown(rt)

    # New runtime recovers from same SQLite DB
    rt2 = build_runtime(isolated=True, db_path=str(tmp_path / "rec_fence.db"))
    try:
        summary = rt2.orchestrator.recover_durable_queue()
        actions = {t["task_id"]: t["action"] for t in summary["tasks"]}
        assert actions.get("t_rec_fence") == "INTERRUPTED_MODIFICATION_PARKED"
        recovered_task = rt2.task_store.get_canonical_task("t_rec_fence")
        assert recovered_task.status == "WAITING_FOR_USER"
        assert recovered_task.modification_pending is False
        # Crucially: obsolete fenced v1 is NEVER reactivated!
        assert rt2.task_store.get_active_task_plan("t_rec_fence") is None
        assert rt2.task_store.get_task_plan_by_id("plan_t_rec_fence_v1")["status"] == "FENCED"
    finally:
        shutdown(rt2)


def test_wp10_recovery_with_prior_unknown_attempt_preserves_outcome_unknown(tmp_path):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "rec_unk.db"))
    try:
        store = rt.task_store
        store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="t_rec_unk",
                goal="Send message",
                session_id="sess_rec",
                status="RUNNING",
                active_plan_id="plan_t_rec_unk_v1",
                active_plan_version=1,
            )
        )
        store.persist_lifecycle_event(
            "t_rec_unk",
            "REQUEST_ACCEPTED",
            {"task_id": "t_rec_unk", "goal": "Send message", "session_id": "sess_rec", "conversation_id": "conv_rec", "metadata": {}},
        )
        store.save_task_plan(
            "plan_t_rec_unk_v1",
            "t_rec_unk",
            1,
            {"graph_id": "plan_t_rec_unk_v1", "tasks": [{"task_id": "t_rec_unk:v1:s1", "step_id": "s1", "parent_task_id": "t_rec_unk", "goal": "Send", "tool_name": "whatsapp.send_message", "tool_arguments": {}, "dependencies": [], "input_context": {}, "required_resources": [], "timeout": 30.0}]},
            status="VALIDATED",
        )
        store.create_execution_attempt(
            attempt_id="att_crash_unk",
            task_id="t_rec_unk:v1:s1",
            tool_name="whatsapp.send_message",
            operation="send_message",
            canonical_resource_id="res_unk",
            canonical_arg_digest="dig_unk",
            status="INVOKING",
        )
        # Leave attempt INVOKING (crashed mid external call) + modification fence active
        store.admit_modification_and_fence_tx(
            modification_request_id="mod_crash_unk",
            parent_task_id="t_rec_unk",
            session_id="sess_rec",
            expected_plan_id="plan_t_rec_unk_v1",
            expected_plan_version=1,
        )
    finally:
        shutdown(rt)

    rt2 = build_runtime(isolated=True, db_path=str(tmp_path / "rec_unk.db"))
    try:
        summary = rt2.orchestrator.recover_durable_queue()
        actions = {t["task_id"]: t["action"] for t in summary["tasks"]}
        assert actions.get("t_rec_unk") == "PRESERVED_OUTCOME_UNKNOWN"
        assert rt2.task_store.get_canonical_task("t_rec_unk").status == "OUTCOME_UNKNOWN"
    finally:
        shutdown(rt2)


_SUBPROCESS_SCRIPT = r"""
import os, sys, time
from pathlib import Path
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.task_state import CanonicalTaskState
from contracts.schemas import PermissionLevel, ToolSchema
from contracts.action_result import ActionResult
from execution.tools.base import BaseTool
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.registry import VerificationRegistry
from agents.verifier_agent import VerifierAgent

db_path, calls_file, mode = sys.argv[1], Path(sys.argv[2]), sys.argv[3]

class SpyTool(BaseTool):
    def __init__(self):
        super().__init__(
            name="bus.search",
            description="Spy",
            input_schema=ToolSchema(name="bus.search", description="Spy", parameters={}),
            permission_level=PermissionLevel.READ_ONLY,
            has_verification=True,
        )
    def _do_execute(self, params, context=None, cancellation_token=None):
        with calls_file.open("a", encoding="utf-8") as f:
            f.write(f"{params.get('origin')}->{params.get('destination')}\n")
        return ActionResult(success=True, action=self.name, data=dict(params), verified=True, verification_status="VERIFIED", tool_name=self.name)
    def verify(self, params, result):
        result.verified = True
        return result

class PassV:
    def verify(self, params, result):
        result.verified = True
        return result

rt = build_runtime(isolated=True, db_path=db_path)
treg = ToolRegistry()
treg.register(SpyTool())
vreg = VerificationRegistry()
vreg.register_verifier("bus.search", PassV())
rt.scheduler.tool_calling_layer = ToolCallingLayer(treg)
rt.scheduler.verifier_agent = VerifierAgent(registry=vreg)

if mode == "seed_and_crash":
    st = rt.task_store
    st.create_canonical_task_once(CanonicalTaskState(task_id="t_sub", goal="BLR to HYD then CHN", session_id="sess_sub", status="RUNNING", active_plan_id="plan_t_sub_v1", active_plan_version=1))
    st.persist_lifecycle_event("t_sub", "REQUEST_ACCEPTED", {"task_id": "t_sub", "goal": "BLR to HYD then CHN", "session_id": "sess_sub", "conversation_id": "c_sub", "metadata": {}})
    v1 = {"graph_id": "plan_t_sub_v1", "session_id": "sess_sub", "tasks": [
        {"task_id": "t_sub:v1:s1", "step_id": "s1", "parent_task_id": "t_sub", "goal": "BLR->HYD", "tool_name": "bus.search", "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"}, "dependencies": [], "input_context": {"preserved_verified": True}, "required_resources": [], "timeout": 30.0},
        {"task_id": "t_sub:v1:s2", "step_id": "s2", "parent_task_id": "t_sub", "goal": "HYD->CHN", "tool_name": "bus.search", "tool_arguments": {"origin": "Hyderabad", "destination": "Chennai"}, "dependencies": ["t_sub:v1:s1"], "input_context": {}, "required_resources": [], "timeout": 30.0},
    ]}
    st.save_task_plan("plan_t_sub_v1", "t_sub", 1, v1, status="VALIDATED")
    st.admit_modification_and_fence_tx(modification_request_id="mod_sub", parent_task_id="t_sub", session_id="sess_sub", expected_plan_id="plan_t_sub_v1", expected_plan_version=1)
    v2 = {"graph_id": "plan_t_sub_v2", "session_id": "sess_sub", "tasks": [
        {"task_id": "t_sub:v2:s1", "step_id": "s1", "parent_task_id": "t_sub", "goal": "BLR->HYD", "tool_name": "bus.search", "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"}, "dependencies": [], "input_context": {"preserved_verified": True, "parent_task_id": "t_sub", "plan_id": "plan_t_sub_v2", "plan_version": "2", "step_id": "s1"}, "required_resources": [], "timeout": 30.0, "status": "COMPLETED"},
        {"task_id": "t_sub:v2:s2", "step_id": "s2", "parent_task_id": "t_sub", "goal": "HYD->PUNE", "tool_name": "bus.search", "tool_arguments": {"origin": "Hyderabad", "destination": "Pune"}, "dependencies": ["t_sub:v2:s1"], "input_context": {"parent_task_id": "t_sub", "plan_id": "plan_t_sub_v2", "plan_version": "2", "step_id": "s2"}, "required_resources": [], "timeout": 30.0},
    ]}
    st.activate_replacement_plan_tx(
        modification_request_id="mod_sub",
        parent_task_id="t_sub",
        prior_plan_id="plan_t_sub_v1",
        candidate_plan_id="plan_t_sub_v2",
        candidate_version=2,
        candidate_plan_data=v2,
        updated_goal="BLR to HYD then Pune",
        updated_variables={"destination": "Pune"},
        updated_constraints=[],
        next_parent_status="RUNNING",
    )
    os._exit(1)
else:
    summary = rt.orchestrator.recover_durable_queue()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        t = rt.task_store.get_canonical_task("t_sub")
        if t and t.status == "COMPLETED":
            break
        time.sleep(0.05)
    shutdown(rt)
"""


def test_wp10_real_subprocess_crash_after_activation_resumes_v2_without_reexecuting_preserved_step(tmp_path):
    db_file = tmp_path / "subproc_rec.db"
    calls_file = tmp_path / "calls.txt"
    script_file = tmp_path / "sub_driver.py"
    script_file.write_text(_SUBPROCESS_SCRIPT, encoding="utf-8")

    env = dict(os.environ)
    env["TESTING"] = "1"
    env["SAM_DB_PATH"] = str(db_file)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])

    p1 = subprocess.run(
        [sys.executable, str(script_file), str(db_file), str(calls_file), "seed_and_crash"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p1.returncode == 1
    assert not calls_file.exists()

    p2 = subprocess.run(
        [sys.executable, str(script_file), str(db_file), str(calls_file), "recover"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p2.returncode == 0, f"stderr={p2.stderr}"
    lines = calls_file.read_text(encoding="utf-8").strip().splitlines()
    # Preserved BLR->HYD did NOT re-execute; only HYD->Pune ran; obsolete HYD->Chennai NEVER ran!
    assert lines == ["Hyderabad->Pune"]
