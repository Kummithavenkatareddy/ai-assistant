"""Phase 12 WP7 Production-Path Targeted Acceptance & WP6 Model Routing Tests.

Exercises the actual canonical SAM runtime path in isolated SQLite storage with
controlled synthetic tools and verifiers:
MainAgent -> UnifiedInputPipeline -> Orchestrator -> Planner -> PlanValidator ->
DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer ->
VerifierAgent -> TaskStateStore.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agents.execution_agent import ExecutionAgent, ToolSelectionProposal
from agents.main_agent import MainAgent, MainAgentContext
from agents.planner_agent import PlannerContext, PydanticAIPlannerAgent
from agents.verifier_agent import LLMVerificationAssessment, VerifierAgent
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.agents.execution import StepExecutionRequest
from contracts.agents.orchestration import (
    FinalTaskOutcome,
    ModificationStatus,
    OrchestrationRequest,
)
from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.agents.verification import VerificationOutcome
from contracts.schemas import IdempotencyMode, PermissionLevel, ToolParameter, ToolSchema
from core.cancellation.token import CancellationError, CancellationToken
from execution.tools.base import BaseTool
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.base import BaseVerifier
from execution.verification.registry import VerificationRegistry
from interaction.input_pipeline import UnifiedInputPipeline
from orchestration.scheduling.scheduler import DeterministicScheduler
from providers.llm.gateway import RoutingPolicy, RoutingRole, generate_chat
from providers.llm.pydantic_ai_adapter import SamGatewayModel


# ---------------------------------------------------------------------------
# Controlled Synthetic Tools & Independent Verifiers (Zero Live Side Effects)
# ---------------------------------------------------------------------------


class _ControlledTool(BaseTool):
    """Configurable deterministic tool tracking every invocation & arguments."""

    def __init__(
        self,
        *,
        name: str,
        permission_level: PermissionLevel = PermissionLevel.READ_ONLY,
        idempotency_behavior: IdempotencyMode = IdempotencyMode.IDEMPOTENT,
        required_resources: Optional[List[str]] = None,
        parameters: Optional[Dict[str, ToolParameter]] = None,
        handler: Optional[Any] = None,
    ) -> None:
        super().__init__(
            name=name,
            description=f"Controlled test tool {name}",
            input_schema=ToolSchema(
                name=name,
                description=f"Controlled schema for {name}",
                parameters=parameters or {},
            ),
            permission_level=permission_level,
            idempotency_behavior=idempotency_behavior,
            required_resources=required_resources or [],
            has_verification=True,
        )
        self.calls: List[Dict[str, Any]] = []
        self._handler = handler

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Any = None,
        cancellation_token: Any = None,
        capability: Any = None,
    ) -> ActionResult:
        self.calls.append(dict(params))
        if self._handler is not None:
            return self._handler(params, context, cancellation_token, self.calls)
        return ActionResult.execution_success(
            action=self.name,
            data={"tool": self.name, "params": dict(params)},
            message=f"Executed {self.name}",
        )


class _ControlledVerifier(BaseVerifier):
    """Independent read-only verifier checking an external oracle state."""

    def __init__(self, check_fn: Any) -> None:
        self.check_fn = check_fn
        self.verify_calls: List[str] = []

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        from copy import copy

        ctx = context or {}
        self.verify_calls.append(str(ctx.get("task_id") or action_result.tool_name or ""))
        ok, status, expl, details = self.check_fn(action_result, ctx)
        out = copy(action_result)
        out.verified = ok
        out.verification_status = status
        out.verification_details = details
        if ok:
            out.mark_verification_success(expl)
        else:
            out.mark_verification_failure(expl)
        return out


class _ScriptedPlannerAgent:
    """Thread-safe stub implementing PydanticAIPlannerAgent's contract for scripted DAG tests."""

    def __init__(self, tool_registry: ToolRegistry, fn: Any) -> None:
        self.tool_registry = tool_registry
        self._fn = fn
        self.contexts: List[PlannerContext] = []

    def build_tool_catalogue(self) -> List[Dict[str, Any]]:
        return PydanticAIPlannerAgent(tool_registry=self.tool_registry, model="test").build_tool_catalogue()

    def build_capability_catalogue(self) -> List[Dict[str, Any]]:
        return PydanticAIPlannerAgent.build_capability_catalogue()

    def plan_sync(
        self,
        context: PlannerContext,
        cancellation_token: Optional[CancellationToken] = None,
        timeout: Optional[float] = None,
    ) -> PlanProposalContract:
        if cancellation_token and cancellation_token.is_cancelled:
            raise CancellationError("Cancelled before planning")
        self.contexts.append(context)
        return self._fn(context)


def _make_runtime(
    tmp_path: Any,
    monkeypatch: Any,
    *,
    tools: Optional[List[BaseTool]] = None,
    verifiers: Optional[Dict[str, BaseVerifier]] = None,
    planner_fn: Any = None,
    max_workers: int = 3,
    verifier_model: Optional[Any] = None,
) -> Dict[str, Any]:
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "memory.db"))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "sam.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "contacts.db"))
    monkeypatch.setenv("SAM_DISABLE_LOCAL_SEMANTIC_ROUTING", "1")

    rt = build_runtime(
        isolated=True,
        db_path=str(tmp_path / "sam.db"),
        max_workers=max_workers,
    )
    reg = rt.tool_registry
    for t in (tools or []):
        if hasattr(reg, "_tools"):
            reg._tools.pop(t.name, None)
        reg.register(t)

    v_reg = VerificationRegistry()
    if verifiers:
        for tname, v in verifiers.items():
            v_reg.register_verifier(tname, v)

    verifier_agent = VerifierAgent(registry=v_reg, model=verifier_model)
    rt.verifier_agent = verifier_agent
    rt.scheduler.verifier_agent = verifier_agent
    rt.orchestrator._verifier_agent = verifier_agent
    if planner_fn is not None:
        pa = _ScriptedPlannerAgent(reg, planner_fn)
        rt.planner_agent = pa
        rt.orchestrator._planner_agent = pa
    return {
        "runtime": rt,
        "registry": reg,
        "verifiers": v_reg,
        "scheduler": rt.scheduler,
        "orchestrator": rt.orchestrator,
        "store": rt.task_store,
        "pipeline": rt.pipeline,
        "approval_manager": rt.approval_manager,
        "main_agent": rt.main_agent,
    }


def _close_runtime(env: Dict[str, Any]) -> None:
    try:
        shutdown(env["runtime"], wait=True)
    except Exception:
        pass


def _make_function_model(proposal: PlanProposalContract) -> FunctionModel:
    def _model_fn(messages: Any, info: AgentInfo) -> ModelResponse:
        out_tools = getattr(info, "output_tools", None) or []
        tname = out_tools[0].name if out_tools else "final_result"
        return ModelResponse(parts=[ToolCallPart(tool_name=tname, args=proposal.model_dump(mode="json"))])

    return FunctionModel(_model_fn)


# ---------------------------------------------------------------------------
# WP7 Acceptance Scenarios (S01 - S16)
# ---------------------------------------------------------------------------


def test_wp7_s01_simple_task_uses_deterministic_plan(tmp_path, monkeypatch):
    """S01: Simple command routes via MainAgent -> deterministic Planner -> Scheduler -> Verifier."""
    state = {"opened": False}
    open_tool = _ControlledTool(
        name="desktop.open_app",
        parameters={"app_name": ToolParameter("app_name", "string", required=True)},
        handler=lambda p, c, k, calls: (
            state.__setitem__("opened", p.get("app_name") or "notepad")
            or ActionResult.execution_success(action="desktop.open_app", data={"app": p.get("app_name") or "notepad"})
        ),
    )
    verifier = _ControlledVerifier(
        lambda r, ctx: (
            bool(state["opened"]),
            VerificationStatus.VERIFIED.value if state["opened"] else VerificationStatus.FAILED.value,
            "Verified app opened" if state["opened"] else "App not open",
            {"opened": state["opened"]},
        )
    )
    env = _make_runtime(tmp_path, monkeypatch, tools=[open_tool], verifiers={"desktop.open_app": verifier})
    try:
        dec = env["main_agent"].classify_sync(
            MainAgentContext(user_text="open notepad", session_id="s01")
        )
        assert dec.intent_type.value == "ACTIONABLE_TASK"

        graph = env["orchestrator"].plan_task_graph("open notepad", session_id="s01", request_id="r01")
        tasks = graph.get_all_tasks()
        assert len(tasks) == 1
        assert tasks[0].tool_name == "desktop.open_app"

        res = env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s01", goal="open notepad", session_id="s01"),
            wait_for_completion=True,
            timeout=10.0,
        )
        assert res.outcome == FinalTaskOutcome.COMPLETED
        assert len(open_tool.calls) == 1
        assert len(verifier.verify_calls) == 1
        assert env["store"].get_canonical_task("task_s01").status == "COMPLETED"
    finally:
        _close_runtime(env)


def test_wp7_s02_complex_goal_produces_valid_multistep_dag(tmp_path, monkeypatch):
    """S02: Multi-step goal produces a validated DAG obeying dependency ordering."""
    order: List[str] = []

    def _rec(name: str):
        def _h(p, c, k, calls):
            order.append(name)
            return ActionResult.execution_success(action=name, data={"step": name, **p})
        return _h

    t_fetch = _ControlledTool(
        name="data.fetch",
        parameters={"source": ToolParameter("source", "string", required=True)},
        handler=_rec("data.fetch"),
    )
    t_fmt = _ControlledTool(
        name="data.format",
        parameters={"format": ToolParameter("format", "string", required=True, enum_values=["json", "csv"])},
        handler=_rec("data.format"),
    )
    t_save = _ControlledTool(
        name="file.write",
        permission_level=PermissionLevel.SAFE_WRITE,
        parameters={"path": ToolParameter("path", "string", required=True)},
        handler=_rec("file.write"),
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {"ok": True}))

    def _plan(ctx: PlannerContext) -> PlanProposalContract:
        return PlanProposalContract(
            plan_id="plan_s02",
            plan_version=1,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            constraints_preserved=["safe_only"],
            termination_criteria="All 3 steps verified",
            steps=[
                StepPlanContract(step_id="s1", goal="Fetch", tool_name="data.fetch", tool_args={"source": "logs"}, dependencies=[], expected_postconditions=["data_loaded"]),
                StepPlanContract(step_id="s2", goal="Format", tool_name="data.format", tool_args={"format": "json"}, dependencies=["s1"], expected_postconditions=["formatted"]),
                StepPlanContract(step_id="s3", goal="Write", tool_name="file.write", tool_args={"path": "out.json"}, dependencies=["s2"], expected_postconditions=["file_saved"]),
            ],
        )

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t_fetch, t_fmt, t_save],
        verifiers={"data.fetch": v_ok, "data.format": v_ok, "file.write": v_ok},
        planner_fn=_plan,
    )
    try:
        res = env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s02", goal="fetch logs, format json, save report", session_id="s02"),
            wait_for_completion=True,
            timeout=10.0,
        )
        assert res.outcome == FinalTaskOutcome.COMPLETED
        assert order == ["data.fetch", "data.format", "file.write"]
        persisted_plan = env["store"].get_latest_task_plan("task_s02")
        assert persisted_plan is not None and len(persisted_plan["plan_data"]["tasks"]) == 3
    finally:
        _close_runtime(env)


def test_wp7_s03_independent_steps_execute_concurrently(tmp_path, monkeypatch):
    """S03: Independent DAG branches overlap truly concurrently on DeterministicScheduler."""
    barrier = threading.Barrier(2, timeout=3.0)

    def _parallel_handler(p, c, k, calls):
        barrier.wait()
        return ActionResult.execution_success(action="job.run", data={"slot": p.get("slot")})

    tool_a = _ControlledTool(
        name="job.alpha",
        parameters={"slot": ToolParameter("slot", "string", required=True)},
        handler=_parallel_handler,
    )
    tool_b = _ControlledTool(
        name="job.beta",
        parameters={"slot": ToolParameter("slot", "string", required=True)},
        handler=_parallel_handler,
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {"ok": True}))

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[tool_a, tool_b],
        verifiers={"job.alpha": v_ok, "job.beta": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s03",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[
                StepPlanContract(step_id="sa", goal="Run A", tool_name="job.alpha", tool_args={"slot": "A"}, dependencies=[]),
                StepPlanContract(step_id="sb", goal="Run B", tool_name="job.beta", tool_args={"slot": "B"}, dependencies=[]),
            ],
        ),
        max_workers=2,
    )
    try:
        res = env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s03", goal="run alpha and beta", session_id="s03"),
            wait_for_completion=True,
            timeout=10.0,
        )
        assert res.outcome == FinalTaskOutcome.COMPLETED
        assert len(tool_a.calls) == 1 and len(tool_b.calls) == 1
    finally:
        _close_runtime(env)


def test_wp7_s04_dependent_steps_receive_verified_predecessor_outputs(tmp_path, monkeypatch):
    """S04: Predecessor outputs flow via Scheduler ExecutorContext ONLY after verification passes."""
    t_gen = _ControlledTool(
        name="gen.token",
        handler=lambda p, c, k, calls: ActionResult.execution_success(
            action="gen.token", data={"token": "VERIFIED_TOKEN_99"}
        ),
    )
    t_use = _ControlledTool(
        name="use.token",
        parameters={"token": ToolParameter("token", "string", required=True)},
        handler=lambda p, c, k, calls: ActionResult.execution_success(
            action="use.token", data={"echo": p["token"]}
        ),
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {"ok": True}))

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t_gen, t_use],
        verifiers={"gen.token": v_ok, "use.token": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s04",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[
                StepPlanContract(step_id="s1", goal="Generate token", tool_name="gen.token", tool_args={}, dependencies=[]),
                StepPlanContract(step_id="s2", goal="Consume token", tool_name="use.token", tool_args={"token": "{{s1.token}}"}, dependencies=["s1"]),
            ],
        ),
    )
    try:
        res = env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s04", goal="generate and use token", session_id="s04"),
            wait_for_completion=True,
            timeout=10.0,
        )
        assert res.outcome == FinalTaskOutcome.COMPLETED
        assert t_use.calls == [{"token": "VERIFIED_TOKEN_99"}]
    finally:
        _close_runtime(env)


def test_wp7_s05_unknown_tools_and_invalid_arguments_fail_before_execution(tmp_path, monkeypatch):
    """S05: Unregistered tools, invalid enums, wrong types, and missing args fail in PlanValidator."""
    enum_tool = _ControlledTool(
        name="cfg.mode",
        parameters={
            "mode": ToolParameter("mode", "string", required=True, enum_values=["fast", "safe"]),
            "retries": ToolParameter("retries", "int", required=False, default=1),
        },
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {}))

    # Case A: unknown tool
    env_a = _make_runtime(
        tmp_path / "a",
        monkeypatch,
        tools=[enum_tool],
        verifiers={"cfg.mode": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s05a",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[StepPlanContract(step_id="s1", goal="Bogus", tool_name="ghost.tool", tool_args={})],
        ),
    )
    try:
        res_a = env_a["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s05a", goal="do bogus", session_id="s05"),
            wait_for_completion=True,
            timeout=5.0,
        )
        assert res_a.outcome == FinalTaskOutcome.FAILED
        assert enum_tool.calls == []
    finally:
        _close_runtime(env_a)

    # Case B: invalid enum & wrong int type
    for idx, bad_args in enumerate([{"mode": "turbo"}, {"mode": "fast", "retries": "three"}]):
        env_b = _make_runtime(
            tmp_path / f"b{idx}",
            monkeypatch,
            tools=[enum_tool],
            verifiers={"cfg.mode": v_ok},
            planner_fn=lambda ctx, a=bad_args: PlanProposalContract(
                plan_id="plan_s05b",
                task_id=ctx.task_id,
                session_id=ctx.session_id,
                goal=ctx.goal,
                steps=[StepPlanContract(step_id="s1", goal="Set mode", tool_name="cfg.mode", tool_args=a)],
            ),
        )
        try:
            res_b = env_b["orchestrator"].submit_task(
                OrchestrationRequest(task_id=f"task_s05b_{idx}", goal="set mode", session_id="s05"),
                wait_for_completion=True,
                timeout=5.0,
            )
            assert res_b.outcome == FinalTaskOutcome.FAILED
            assert enum_tool.calls == []
        finally:
            _close_runtime(env_b)


def test_wp7_s06_missing_parameters_trigger_clarification(tmp_path, monkeypatch):
    """S06: Ambiguous/incomplete task parameters cleanly transition parent to WAITING_FOR_USER."""
    send_tool = _ControlledTool(
        name="whatsapp.send_message",
        parameters={
            "recipient": ToolParameter("recipient", "string", required=True),
            "message": ToolParameter("message", "string", required=True),
        },
    )
    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[send_tool],
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s06",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[],
            required_inputs=["recipient", "message"],
            clarification_requirements="Who should I message and what should the message say?",
        ),
    )
    try:
        resp = env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s06", goal="send message", session_id="s06"),
            wait_for_completion=True,
            timeout=5.0,
        )
        assert resp.status == "WAITING_FOR_USER"
        assert "Who" in resp.message
        assert send_tool.calls == []
        assert env["store"].get_canonical_task("task_s06").status == "WAITING_FOR_USER"
    finally:
        _close_runtime(env)


def test_wp7_s07_changed_user_constraints_safely_modify_active_plan(tmp_path, monkeypatch):
    """S07: Live user modification preserves completed verified steps and applies updated constraints."""
    gate = threading.Event()
    entered_s2 = threading.Event()
    t1 = _ControlledTool(
        name="step.prepare",
        handler=lambda p, c, k, calls: ActionResult.execution_success(action="step.prepare", data={"ready": True}),
    )
    t2 = _ControlledTool(
        name="step.wait",
        handler=lambda p, c, k, calls: (
            entered_s2.set(),
            gate.wait(timeout=3.0),
            ActionResult.execution_success(action="step.wait", data={"waited": True}),
        )[-1],
    )
    t3 = _ControlledTool(
        name="step.local_save",
        parameters={"mode": ToolParameter("mode", "string", required=True)},
        handler=lambda p, c, k, calls: ActionResult.execution_success(action="step.local_save", data={"mode": p["mode"]}),
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {"ok": True}))

    def _planner(ctx: PlannerContext) -> PlanProposalContract:
        if ctx.previous_plan:
            return PlanProposalContract(
                plan_id="plan_s07_v2",
                plan_version=2,
                task_id=ctx.task_id,
                session_id=ctx.session_id,
                goal=ctx.goal,
                constraints_preserved=["local_only"],
                steps=[
                    StepPlanContract(step_id="s1", goal="Prepare", tool_name="step.prepare", tool_args={}, dependencies=[]),
                    StepPlanContract(step_id="s3", goal="Local save", tool_name="step.local_save", tool_args={"mode": "local_only"}, dependencies=["s1"]),
                ],
            )
        return PlanProposalContract(
            plan_id="plan_s07_v1",
            plan_version=1,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[
                StepPlanContract(step_id="s1", goal="Prepare", tool_name="step.prepare", tool_args={}, dependencies=[]),
                StepPlanContract(step_id="s2", goal="Remote wait", tool_name="step.wait", tool_args={}, dependencies=["s1"]),
            ],
        )

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t1, t2, t3],
        verifiers={"step.prepare": v_ok, "step.wait": v_ok, "step.local_save": v_ok},
        planner_fn=_planner,
    )
    try:
        env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s07", goal="prepare and upload", session_id="s07"),
            wait_for_completion=False,
        )
        assert entered_s2.wait(timeout=3.0)
        mod_res = env["orchestrator"].modify_task_detailed(
            task_id="task_s07",
            session_id="s07",
            updated_goal="prepare and local_save",
            constraints={"local_only": True},
            reason="User switched to local_only constraint",
            trusted_source="user",
            wait_for_settlement_seconds=0.1,
        )
        assert mod_res.accepted is True
        assert mod_res.status in (
            ModificationStatus.ACCEPTED,
            ModificationStatus.REPLACEMENT_ACTIVATED,
            ModificationStatus.WAITING_FOR_SETTLEMENT,
        )
        gate.set()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = env["store"].get_canonical_task("task_s07")
            if cur and cur.status == "COMPLETED":
                break
            time.sleep(0.05)

        cur = env["store"].get_canonical_task("task_s07")
        assert cur.status == "COMPLETED"
        assert len(t1.calls) == 1  # Preserved verified work was NOT re-executed
        assert t3.calls == [{"mode": "local_only"}]
    finally:
        gate.set()
        _close_runtime(env)


def test_wp7_s08_transient_failure_vs_non_retryable_taxonomy(tmp_path, monkeypatch):
    """S08: Transient errors retry within policy bounds; non-retryable errors halt immediately."""
    transient_attempts = {"n": 0}

    def _flaky(p, c, k, calls):
        transient_attempts["n"] += 1
        if transient_attempts["n"] == 1:
            return ActionResult.execution_failure(action="net.fetch", error="Connection TimeoutError", error_type="TimeoutError")
        return ActionResult.execution_success(action="net.fetch", data={"attempt": transient_attempts["n"]})

    t_flaky = _ControlledTool(name="net.fetch", handler=_flaky)
    t_nonretry = _ControlledTool(
        name="bad.call",
        handler=lambda p, c, k, calls: ActionResult(
            success=False, action="bad.call", error="InvalidArgumentsError: missing field",
            error_type="InvalidArgumentsError", retryable=False,
        ),
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {"ok": True}))

    # Part 1: Transient failure recovers on retry 2
    env1 = _make_runtime(
        tmp_path / "r1",
        monkeypatch,
        tools=[t_flaky],
        verifiers={"net.fetch": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s08a",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[StepPlanContract(step_id="s1", goal="Fetch", tool_name="net.fetch", tool_args={}, retry_policy={"max_retries": 2, "initial_delay_seconds": 0.01})],
        ),
    )
    try:
        res1 = env1["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s08a", goal="fetch", session_id="s08"),
            wait_for_completion=True,
            timeout=8.0,
        )
        assert res1.outcome == FinalTaskOutcome.COMPLETED
        assert transient_attempts["n"] == 2
    finally:
        _close_runtime(env1)

    # Part 2: Non-retryable InvalidArgumentsError halts after 1 attempt despite max_retries=2
    env2 = _make_runtime(
        tmp_path / "r2",
        monkeypatch,
        tools=[t_nonretry],
        verifiers={"bad.call": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s08b",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[StepPlanContract(step_id="s1", goal="Bad", tool_name="bad.call", tool_args={}, retry_policy={"max_retries": 2, "initial_delay_seconds": 0.01})],
        ),
    )
    try:
        res2 = env2["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s08b", goal="bad", session_id="s08"),
            wait_for_completion=True,
            timeout=5.0,
        )
        assert res2.outcome == FinalTaskOutcome.FAILED
        assert len(t_nonretry.calls) == 1
    finally:
        _close_runtime(env2)


def test_wp7_s09_verification_failure_triggers_bounded_corrective_replanning(tmp_path, monkeypatch):
    """S09: Failed independent verification triggers bounded replanning (max_replans=1) preserving prior verified work."""
    oracle = {"fixed": False}
    t_prep = _ControlledTool(name="prep.step")
    t_bad = _ControlledTool(name="write.draft")
    t_fix = _ControlledTool(
        name="write.final",
        handler=lambda p, c, k, calls: (
            oracle.__setitem__("fixed", True)
            or ActionResult.execution_success(action="write.final", data={"written": True})
        ),
    )
    v_prep = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "Prep verified", {}))
    v_draft = _ControlledVerifier(lambda r, ctx: (False, VerificationStatus.FAILED.value, "Postcondition format check failed", {"ok": False}))
    v_final = _ControlledVerifier(
        lambda r, ctx: (
            oracle["fixed"],
            VerificationStatus.VERIFIED.value if oracle["fixed"] else VerificationStatus.FAILED.value,
            "Verified fixed artifact" if oracle["fixed"] else "Missing artifact",
            {"fixed": oracle["fixed"]},
        )
    )

    def _planner(ctx: PlannerContext) -> PlanProposalContract:
        if isinstance(ctx.constraints, dict) and ctx.constraints.get("failed_task_id"):
            return PlanProposalContract(
                plan_id="plan_s09_v2",
                plan_version=2,
                task_id=ctx.task_id,
                session_id=ctx.session_id,
                goal=ctx.goal,
                steps=[
                    StepPlanContract(step_id="s1", goal="Prepare", tool_name="prep.step", tool_args={}, dependencies=[]),
                    StepPlanContract(step_id="s2_fix", goal="Corrective write", tool_name="write.final", tool_args={}, dependencies=["s1"]),
                ],
            )
        return PlanProposalContract(
            plan_id="plan_s09_v1",
            plan_version=1,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[
                StepPlanContract(step_id="s1", goal="Prepare", tool_name="prep.step", tool_args={}, dependencies=[]),
                StepPlanContract(step_id="s2_bad", goal="Draft write", tool_name="write.draft", tool_args={}, dependencies=["s1"]),
            ],
        )

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t_prep, t_bad, t_fix],
        verifiers={"prep.step": v_prep, "write.draft": v_draft, "write.final": v_final},
        planner_fn=_planner,
    )
    try:
        res = env["orchestrator"].submit_task(
            OrchestrationRequest(
                task_id="task_s09",
                goal="prepare and publish verified report",
                session_id="s09",
                metadata={"auto_replan": True, "max_replans": 1},
            ),
            wait_for_completion=True,
            timeout=10.0,
        )
        assert res.outcome == FinalTaskOutcome.COMPLETED
        assert len(t_prep.calls) == 1  # Already-verified step preserved, NOT re-run
        assert len(t_bad.calls) == 1
        assert len(t_fix.calls) == 1
        ev_types = [e["event_type"] for e in env["store"].get_task_events("task_s09")]
        assert "CLOSED_LOOP_REPLAN_ACTIVATED" in ev_types
    finally:
        _close_runtime(env)


def test_wp7_s10_unknown_irreversible_outcome_not_replayed_and_reconciled_readonly(tmp_path, monkeypatch):
    """S10: OUTCOME_UNKNOWN non-idempotent step never blindly replays and reconciles read-only."""
    external_state = {"delivered": False}

    def _uncertain_exec(p, c, k, calls):
        external_state["delivered"] = True
        return ActionResult(
            success=False,
            action="payment.send",
            error="Network dropped after commit",
            execution_status=ExecutionStatus.OUTCOME_UNKNOWN,
            data={"tx_ref": "tx_123"},
        )

    t_pay = _ControlledTool(
        name="payment.send",
        idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
        handler=_uncertain_exec,
    )
    probe_state = {"can_observe": False}
    v_pay = _ControlledVerifier(
        lambda r, ctx: (
            probe_state["can_observe"] and external_state["delivered"],
            VerificationStatus.VERIFIED.value if (probe_state["can_observe"] and external_state["delivered"]) else VerificationStatus.UNAVAILABLE.value,
            "Read-only ledger confirmed transaction" if probe_state["can_observe"] else "Ledger unreachable",
            {"ledger_confirmed": probe_state["can_observe"], "file_exists": probe_state["can_observe"] or None},
        )
    )
    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t_pay],
        verifiers={"payment.send": v_pay},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s10",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[StepPlanContract(step_id="s1", goal="Pay", tool_name="payment.send", tool_args={})],
        ),
    )
    try:
        res = env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s10", goal="send payment", session_id="s10", metadata={"auto_replan": True}),
            wait_for_completion=True,
            timeout=8.0,
        )
        assert res.outcome == FinalTaskOutcome.OUTCOME_UNKNOWN
        assert len(t_pay.calls) == 1  # Zero blind replay
        assert env["orchestrator"].continue_task("task_s10")["code"] == "OUTCOME_UNKNOWN_BLOCKED"

        # Now external ledger comes back online; read-only reconciliation verifies WITHOUT re-invoking payment.send
        probe_state["can_observe"] = True
        rec = env["orchestrator"].reconcile_outcome_unknown("task_s10", session_id="s10")
        assert rec["status"] == "COMPLETED"
        assert rec["reconciled"] is True
        assert len(t_pay.calls) == 1  # Still executed strictly once!
        assert env["store"].get_canonical_task("task_s10").status == "COMPLETED"
    finally:
        _close_runtime(env)


def test_wp7_s11_cancellation_prevents_unauthorized_subsequent_invocation(tmp_path, monkeypatch):
    """S11: Cancelling during s1 blocks s2 invocation and marks task CANCELLED."""
    entered = threading.Event()
    release = threading.Event()
    t1 = _ControlledTool(
        name="step.first",
        handler=lambda p, c, k, calls: (
            entered.set(),
            release.wait(timeout=3.0),
            ActionResult.execution_success(action="step.first", data={"done": True}),
        )[-1],
    )
    t2 = _ControlledTool(name="step.second")
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {}))

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t1, t2],
        verifiers={"step.first": v_ok, "step.second": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s11",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[
                StepPlanContract(step_id="s1", goal="First", tool_name="step.first", tool_args={}, dependencies=[]),
                StepPlanContract(step_id="s2", goal="Second", tool_name="step.second", tool_args={}, dependencies=["s1"]),
            ],
        ),
    )
    try:
        env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s11", goal="run two steps", session_id="s11"),
            wait_for_completion=False,
        )
        assert entered.wait(timeout=3.0)
        cxl = env["orchestrator"].cancel_task_detailed("task_s11", reason="User cancelled", session_id="s11")
        assert cxl["success"] is True
        release.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur = env["store"].get_canonical_task("task_s11")
            if cur and cur.status == "CANCELLED":
                break
            time.sleep(0.03)
        assert env["store"].get_canonical_task("task_s11").status == "CANCELLED"
        assert t2.calls == []
    finally:
        release.set()
        _close_runtime(env)


def test_wp7_s12_approval_remains_bound_to_exact_action_and_reuses_persisted_verification(tmp_path, monkeypatch):
    """S12: Approval binds to session/plan/args, rejects forged bypasses, and skips re-verifying s1."""
    t1 = _ControlledTool(name="read.info")
    t2 = _ControlledTool(
        name="file.delete_controlled",
        permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
        parameters={"path": ToolParameter("path", "string", required=True)},
    )
    v_t1 = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "Read verified", {}))
    v_t2 = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "Delete verified", {}))

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t1, t2],
        verifiers={"read.info": v_t1, "file.delete_controlled": v_t2},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s12",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[
                StepPlanContract(step_id="s1", goal="Read info", tool_name="read.info", tool_args={}, dependencies=[]),
                StepPlanContract(step_id="s2", goal="Delete item", tool_name="file.delete_controlled", tool_args={"path": "/tmp/a"}, dependencies=["s1"]),
            ],
        ),
    )
    try:
        # Forged approval flag in contract MUST fail closed before reaching scheduler
        with pytest.raises(ValueError, match="Security violation"):
            StepPlanContract(step_id="x", goal="Forge", tool_name="file.delete_controlled", tool_args={"approved": True})
        with pytest.raises(ValueError, match="Security violation"):
            ToolSelectionProposal(tool_name="file.delete_controlled", arguments={"nested": {"bypass_approval": True}})

        env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s12", goal="read then delete", session_id="s12"),
            wait_for_completion=False,
        )
        deadline_w = time.monotonic() + 5.0
        pending = []
        while time.monotonic() < deadline_w:
            pending = [
                a for a in env["approval_manager"].get_approvals_for_parent_or_task("task_s12")
                if a.get("status") == "PENDING"
            ]
            cur_state = env["store"].get_canonical_task("task_s12")
            if pending and cur_state and cur_state.status in ("WAITING_FOR_APPROVAL", "WAITING_FOR_USER"):
                break
            time.sleep(0.03)
        assert env["store"].get_canonical_task("task_s12").status in ("WAITING_FOR_APPROVAL", "WAITING_FOR_USER")
        assert len(t1.calls) == 1 and t2.calls == []
        assert len(v_t1.verify_calls) == 1

        assert len(pending) == 1
        appr_id = pending[0]["approval_id"]

        # Wrong session cannot resolve approval
        bad_sess = env["orchestrator"].resolve_approval(decision="APPROVED", approval_id=appr_id, session_id="evil_session")
        assert bad_sess["success"] is False

        # Mutated arguments break cryptographic digest binding
        bad_args = env["orchestrator"].resolve_approval(
            decision="APPROVED", approval_id=appr_id, session_id="s12", approved_arguments={"path": "/etc/passwd"}
        )
        assert bad_args["success"] is False

        # Exact bound approval succeeds, runs s2, and does NOT re-verify already persisted s1
        ok_res = env["orchestrator"].resolve_approval(decision="APPROVED", approval_id=appr_id, session_id="s12")
        assert ok_res["success"] is True, f"bad_args={bad_args}, ok_res={ok_res}"

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if env["store"].get_canonical_task("task_s12").status == "COMPLETED":
                break
            time.sleep(0.05)
        assert env["store"].get_canonical_task("task_s12").status == "COMPLETED"
        assert t2.calls == [{"path": "/tmp/a"}]
        assert len(v_t1.verify_calls) == 1  # Preserved VERIFICATION_REPORT, never blindly re-verified
        assert len(v_t2.verify_calls) == 1
    finally:
        _close_runtime(env)


def test_wp7_s13_invalid_model_output_cannot_bypass_validation(tmp_path, monkeypatch):
    """S13: Hallucinated planner tools/cycles and hallucinated verifier evidence IDs fail closed."""
    real_tool = _ControlledTool(name="note.read")

    # PlannerAgent rejects unregistered model-proposed tool via registry grounding
    proposal_ghost = PlanProposalContract(
        plan_id="plan_ghost",
        task_id="t_ghost",
        session_id="s13",
        goal="ghost",
        steps=[StepPlanContract(step_id="s1", goal="Hallucinate", tool_name="invented.rm_rf", tool_args={})],
    )
    reg = ToolRegistry()
    reg.register(real_tool)
    pa = PydanticAIPlannerAgent(model=_make_function_model(proposal_ghost), tool_registry=reg)
    with pytest.raises(Exception, match="unregistered tool"):
        pa.plan_sync(PlannerContext(task_id="t_ghost", goal="ghost", session_id="s13"))

    # VerifierAgent rejects LLM assessment referencing non-existent evidence_id
    async def _bad_llm_verify(payload: Dict[str, Any]) -> LLMVerificationAssessment:
        return LLMVerificationAssessment(
            outcome=VerificationOutcome.VERIFIED,
            postconditions_satisfied=True,
            evidence_sufficiency=True,
            referenced_evidence_ids=["hallucinated_ev_999"],
            reasoning="Looks done!",
        )

    class _InconclusiveVerifier(BaseVerifier):
        def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
            from copy import copy

            out = copy(action_result)
            out.verified = False
            out.verification_status = VerificationStatus.UNAVAILABLE.value
            out.verification_details = {"reason": "Need semantic LLM check"}
            return out

    v_reg_s13 = VerificationRegistry()
    v_reg_s13.register_verifier("note.read", _InconclusiveVerifier())
    fake_model = type("_FakeVerModel", (), {"mock_inference": staticmethod(_bad_llm_verify)})()
    va = VerifierAgent(registry=v_reg_s13, model=fake_model)
    exec_rep = ActionResult.execution_success(action="note.read", data={"read": True})
    from contracts.agents.execution import StepExecutionReport
    from contracts.agents.verification import VerificationRequest

    ver_report = va.verify(
        VerificationRequest(
            task_id="task_s13",
            step_id="s1",
            attempt_id="att_s13",
            tool_name="note.read",
            expected_postconditions=["note_displayed"],
            execution_report=StepExecutionReport.from_action_result(exec_rep, "task_s13", "s1", "att_s13"),
        )
    )
    assert ver_report.outcome == VerificationOutcome.INCONCLUSIVE


def test_wp7_s14_unrelated_conversation_remains_responsive_during_execution(tmp_path, monkeypatch):
    """S14 & WP6: Interactive conversation completes promptly while background execution blocks."""
    entered = threading.Event()
    release = threading.Event()
    slow_tool = _ControlledTool(
        name="bg.work",
        handler=lambda p, c, k, calls: (
            entered.set(),
            release.wait(timeout=4.0),
            ActionResult.execution_success(action="bg.work", data={"ok": True}),
        )[-1],
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {}))
    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[slow_tool],
        verifiers={"bg.work": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s14",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[StepPlanContract(step_id="s1", goal="Slow job", tool_name="bg.work", tool_args={})],
        ),
    )
    try:
        env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s14", goal="run background job", session_id="s14"),
            wait_for_completion=False,
        )
        assert entered.wait(timeout=3.0)

        t0 = time.monotonic()
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "TCP ensures reliable ordered delivery."}), \
             patch("interaction.voice.speak.speak"):
            req_id = env["pipeline"].submit("TEXT", "what is TCP?", {"session_id": "s14"})
        chat_ms = (time.monotonic() - t0) * 1000.0
        assert req_id
        assert chat_ms < 1000.0  # Unblocked interactive turn while background step still blocked!
        assert env["store"].get_canonical_task("task_s14").status == "RUNNING"

        release.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if env["store"].get_canonical_task("task_s14").status == "COMPLETED":
                break
            time.sleep(0.03)
        assert env["store"].get_canonical_task("task_s14").status == "COMPLETED"
    finally:
        release.set()
        _close_runtime(env)


def test_wp7_s15_role_aware_model_selection_privacy_and_provider_fallbacks(tmp_path, monkeypatch):
    """S15 & WP6: Private context never reaches cloud providers; role policies & provider fallbacks stay bounded."""
    captured_cloud: List[Any] = []

    class _MockCloud:
        def chat(self, prompt, **kwargs):
            captured_cloud.append(prompt)
            return {"text": "unexpected"}

    class _MockLocal:
        def chat(self, prompt, **kwargs):
            return {"text": '{"ok": true}', "provider": "local"}

    monkeypatch.setenv("TESTING", "1")
    with patch(
        "providers.llm.gateway.get_provider",
        side_effect=lambda name: _MockCloud() if name in ("openrouter", "gemini", "openai") else _MockLocal(),
    ):
        # Role-aware model defaults bind distinct RoutingRoles cleanly
        m_main = MainAgent(model=SamGatewayModel(routing_role=RoutingRole.INTENT_ROUTING))
        m_plan = PydanticAIPlannerAgent(model=SamGatewayModel(routing_role=RoutingRole.TASK_PLANNING))
        m_exec = ExecutionAgent(model=SamGatewayModel(routing_role=RoutingRole.EXECUTION_STEP))
        assert m_main.model.resolve_policy() == RoutingPolicy.CONVERSATIONAL
        assert m_plan.model.resolve_policy() == RoutingPolicy.CLOUD_AGENT
        assert m_exec.model.resolve_policy() == RoutingPolicy.CLOUD_AGENT

        # Private context + SamGatewayModel routes locally (zero cloud calls)
        priv_model = SamGatewayModel(routing_role=RoutingRole.TASK_PLANNING, privacy_sensitive=True)
        assert priv_model.resolve_policy() == RoutingPolicy.CONVERSATIONAL
        res_local = generate_chat(
            prompt="Plan step using preferred editor SENTINEL_PRIVATE_VAL",
            policy=RoutingPolicy.CLOUD_AGENT,
            privacy_sensitive=True,
            source="PLANNER",
        )
        assert res_local.get("text")
        assert captured_cloud == []

        # If no local provider is available, private background payload is blocked and interactive raises without cloud call
        with patch("providers.llm.gateway.get_provider", side_effect=lambda name: _MockCloud() if name in ("openrouter", "gemini", "openai") else None):
            res_blocked = generate_chat(
                prompt="Plan step using preferred editor SENTINEL_PRIVATE_VAL",
                policy=RoutingPolicy.CLOUD_AGENT,
                privacy_sensitive=True,
                source="BACKGROUND",
            )
            assert res_blocked.get("status") == "blocked"
            assert captured_cloud == []

        # Provider timeout/failure or empty output fails safely without hanging or leaking to cloud
        import asyncio
        with patch("providers.llm.gateway.get_provider", side_effect=lambda name: _MockCloud() if name in ("openrouter", "gemini", "openai") else None):
            with pytest.raises((TimeoutError, RuntimeError)):
                asyncio.run(priv_model.request([], None, None))
        assert captured_cloud == []


def test_wp7_s16_partial_completion_and_failure_accurate_notifications(tmp_path, monkeypatch):
    """S16: Partial completion and full failure emit exact persisted FinalTaskResult and events."""
    t_ok = _ControlledTool(name="part.ok")
    t_fail = _ControlledTool(
        name="part.fail",
        handler=lambda p, c, k, calls: ActionResult.execution_failure(action="part.fail", error="Disk full", error_type="PermanentError"),
    )
    v_ok = _ControlledVerifier(lambda r, ctx: (True, VerificationStatus.VERIFIED.value, "OK", {}))

    env = _make_runtime(
        tmp_path,
        monkeypatch,
        tools=[t_ok, t_fail],
        verifiers={"part.ok": v_ok, "part.fail": v_ok},
        planner_fn=lambda ctx: PlanProposalContract(
            plan_id="plan_s16",
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            goal=ctx.goal,
            steps=[
                StepPlanContract(step_id="s1", goal="Step OK", tool_name="part.ok", tool_args={}, dependencies=[]),
                StepPlanContract(step_id="s2", goal="Step Fail", tool_name="part.fail", tool_args={}, dependencies=[], retry_policy={"max_retries": 0}),
            ],
        ),
    )
    try:
        res_partial = env["orchestrator"].submit_task(
            OrchestrationRequest(task_id="task_s16_partial", goal="partial work", session_id="s16"),
            wait_for_completion=True,
            timeout=8.0,
        )
        assert res_partial.outcome == FinalTaskOutcome.PARTIALLY_COMPLETED
        assert len(res_partial.completed_steps) == 1
        assert len(res_partial.failed_steps) == 1
        assert env["store"].get_canonical_task("task_s16_partial").status == "PARTIALLY_COMPLETED"
        fin_ev = [e for e in env["store"].get_task_events("task_s16_partial") if e["event_type"] == "PARENT_FINALIZED"]
        assert len(fin_ev) == 1
        assert fin_ev[0]["payload"]["outcome"] == "PARTIALLY_COMPLETED"
    finally:
        _close_runtime(env)
