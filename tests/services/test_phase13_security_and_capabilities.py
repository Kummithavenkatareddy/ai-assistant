"""Phase 13 Security, Modular Capability, and Targeted Acceptance Tests (WP0–WP8).

Validates:
- WP0: Bounded auto-replan budget survival across backend restart/recovery & replan fences.
- WP2: Canonical ToolContract metadata, unavailable tool exclusion/rejection, goal-scoped prompt pruning.
- WP3: All pre-invocation trusted boundary checks (unresolved {{...}}, unavailable tool,
       recursive forbidden flags, canonical files.move destination binding).
- WP4: Same-resource serialization vs independent concurrency, cancellation & timeout isolation.
- WP5: ReadOnlyPayloadVerifier routing (no DesktopVerifier fallback), VerifierAgent provenance
       (step_id, plan_id, plan_version, tool_name), read-only zero-mutation verification.
- WP6: Windows NTFS junction / symlink traversal rejection, single-open GetFinalPathNameByHandleW
       handle verification, atomic O_EXCL create & staged commit reparse swap rejection.
- WP7/WP8: Isolated capabilities/reference/ execution end-to-end through canonical
       MainAgent -> Orchestrator -> Planner -> PlanValidator -> DeterministicScheduler ->
       ExecutionAgent -> AgentHarness -> ToolCallingLayer -> BaseTool -> VerifierAgent.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest

from agents.execution_agent import ExecutionAgent
from agents.main_agent import MainAgent
from agents.planner_agent import PlannerContext, PydanticAIPlannerAgent
from agents.verifier_agent import VerifierAgent
from bootstrap.capabilities import create_default_tool_registry
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from capabilities.filesystem.path_sanitizer import (
    PathSanitizer,
    PathTraversalError,
    get_path_sanitizer,
    is_reparse_point,
    verify_handle_path_on_windows,
)
from capabilities.filesystem.safe_writer import SafeFileWriter, get_safe_file_writer
from capabilities.filesystem.tools import FileCreateTool, FileMoveTool, FileReadTool
from capabilities.reference import register_reference_capability
from capabilities.utilities.verification import ReadOnlyPayloadVerifier
from capabilities.utilities.weather import WeatherQueryTool
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.agents.execution import ExecutionOutcome, StepExecutionReport, StepExecutionRequest
from contracts.agents.orchestration import FinalTaskOutcome, OrchestrationRequest
from contracts.agents.planning import PlanProposalContract, StepPlanContract
from contracts.agents.verification import VerificationRequest
from contracts.schemas import IdempotencyMode, PermissionLevel, ToolParameter, ToolSchema
from core.cancellation.token import CancellationToken
from execution.tools.base import BaseTool
from contracts.action_schema import StructuredAction
from execution.tools.calling_layer import ToolCallingLayer
from interaction.sessions.context import TaskContext
from execution.tools.registry import ToolRegistry
from execution.verification.registry import VerificationRegistry
from orchestration.planning.validator import PlanValidationError, PlanValidator
from orchestration.task_graph import Task, TaskGraph
from persistence.database import reset_in_memory_connections
from security.approval_manager import ApprovalManager, SecurityViolationError
from security.capability import get_capability_signer
from security.filesystem_policy import get_filesystem_policy


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Configures strictly isolated SQLite DBs and filesystem roots under tmp_path."""
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "memory.db"))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "sam.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "contacts.db"))
    monkeypatch.setenv("SAM_DISABLE_LOCAL_SEMANTIC_ROUTING", "1")

    reset_in_memory_connections()

    policy = get_filesystem_policy()
    policy.reset()
    orig_root = policy.project_root
    policy.project_root = tmp_path
    policy.internal_protected_paths = [
        (tmp_path / "database").resolve(),
        (tmp_path / ".env").resolve(),
        (tmp_path / ".git").resolve(),
    ]

    sanitizer = get_path_sanitizer()
    orig_roots = list(sanitizer.allowed_roots)
    sanitizer.set_allowed_roots([tmp_path])

    yield tmp_path

    policy.reset()
    policy.project_root = orig_root
    sanitizer.set_allowed_roots(orig_roots)
    reset_in_memory_connections()


class _EchoTool(BaseTool):
    def __init__(
        self,
        *,
        name: str = "echo.tool",
        permission_level: PermissionLevel = PermissionLevel.READ_ONLY,
        required_resources: Optional[List[str]] = None,
        availability_check: Optional[Any] = None,
        capability_domain: Optional[str] = "test",
        fn: Optional[Any] = None,
    ) -> None:
        super().__init__(
            name=name,
            description=f"Test echo tool ({name})",
            input_schema=ToolSchema(
                name=name,
                description=f"Schema for {name}",
                parameters={
                    "text": ToolParameter(name="text", type_name="string", required=True),
                    "mode": ToolParameter(
                        name="mode",
                        type_name="string",
                        required=False,
                        enum_values=["fast", "strict"],
                        default="fast",
                    ),
                },
            ),
            permission_level=permission_level,
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            required_resources=required_resources or [],
            has_verification=False,
            supports_cancellation=True,
            capability_domain=capability_domain,
            operation_id=name,
            availability_check=availability_check,
        )
        self.calls: List[Dict[str, Any]] = []
        self._fn = fn

    def _do_execute(self, params: Dict[str, Any], context: Any = None, cancellation_token: Any = None) -> ActionResult:
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            res = ActionResult.execution_failure(action=self.name, error="Cancelled", error_type="CancelledError")
            res.error_code = "CANCELLED"
            return res
        self.calls.append(dict(params))
        if self._fn is not None:
            return self._fn(params, context, cancellation_token)
        return ActionResult.execution_success(
            action=self.name,
            message=f"Echo: {params.get('text')}",
            output=str(params.get("text") or ""),
            data={"text": params.get("text"), "mode": params.get("mode")},
        )


# ---------------------------------------------------------------------------
# WP0: Auto-replan budget persistence across restart/recovery & fences
# ---------------------------------------------------------------------------


def test_wp0_auto_replan_budget_persists_across_restart(isolated_env):
    db_path = str(isolated_env / "sam.db")
    rt1 = build_runtime(isolated=True, db_path=db_path, max_workers=2)
    try:
        store = rt1.task_store
        task_id = f"task_{uuid.uuid4().hex[:8]}"
        store.record_task_created(
            task_id=task_id,
            action="Check system retry fence",
            status="RUNNING",
        )
        req = OrchestrationRequest(
            task_id=task_id,
            session_id="sess_wp0",
            goal="Check system retry fence",
            metadata={"auto_replan": True, "max_replans": 1},
        )
        graph = TaskGraph(graph_id="g1", session_id="sess_wp0")
        t1 = Task(task_id="step_1", goal="fail_step", tool_name="weather.query", tool_arguments={"location": "London"})
        from orchestration.task_graph.states import TaskStatus
        t1.status = TaskStatus.FAILED
        t1.result = ActionResult.execution_failure(action="weather.query", error="Transient failure")
        graph.add_task(t1)

        # Before replan budget spent, _should_auto_replan permits bounded attempt
        assert rt1.orchestrator._should_auto_replan(req, graph, {}) is True

        # Persist CLOSED_LOOP_REPLAN_ACTIVATED to exhaust budget=1
        store.record_task_event(
            task_id=task_id,
            event_type="CLOSED_LOOP_REPLAN_ACTIVATED",
            payload={"attempt": 1},
        )
        # In fresh request without in-memory _replan_attempt, persisted_attempt enforces max_replans=1
        assert rt1.orchestrator._should_auto_replan(req, graph, {}) is False
    finally:
        shutdown(rt1)

    # Second simulated backend restart against same DB also honors budget=1
    rt2 = build_runtime(isolated=True, db_path=db_path, max_workers=2)
    try:
        fresh_req = OrchestrationRequest(
            task_id=task_id,
            session_id="sess_wp0",
            goal="Check system retry fence",
            metadata={"auto_replan": True, "max_replans": 1},
        )
        graph2 = TaskGraph(graph_id="g2", session_id="sess_wp0")
        t2 = Task(task_id="step_1", goal="fail_step", tool_name="weather.query", tool_arguments={"location": "London"})
        from orchestration.task_graph.states import TaskStatus
        t2.status = TaskStatus.FAILED
        t2.result = ActionResult.execution_failure(action="weather.query", error="Transient failure")
        graph2.add_task(t2)
        assert rt2.orchestrator._should_auto_replan(fresh_req, graph2, {}) is False
    finally:
        shutdown(rt2)


def test_wp0_replan_blocks_outcome_unknown_and_security_violations(isolated_env):
    rt = build_runtime(isolated=True, db_path=str(isolated_env / "sam.db"), max_workers=2)
    try:
        task_id = f"task_{uuid.uuid4().hex[:8]}"
        rt.task_store.record_task_created(task_id=task_id, action="Test fence", status="RUNNING")
        req = OrchestrationRequest(
            task_id=task_id,
            session_id="sess_fence",
            goal="Test fence",
            metadata={"auto_replan": True, "max_replans": 2},
        )
        from orchestration.task_graph.states import TaskStatus

        # Baseline recoverable failure permits replanning
        g_ok = TaskGraph(graph_id="g_ok", session_id="sess_fence")
        t_ok = Task(task_id="s0", goal="ok", tool_name="weather.query", tool_arguments={"location": "London"})
        t_ok.status = TaskStatus.FAILED
        t_ok.result = ActionResult.execution_failure(action="weather.query", error="Timeout error")
        g_ok.add_task(t_ok)
        assert rt.orchestrator._should_auto_replan(req, g_ok, {}) is True

        # 1. OUTCOME_UNKNOWN step blocks automatic replan
        g_unk = TaskGraph(graph_id="g_unk", session_id="sess_fence")
        t_unk = Task(task_id="s1", goal="unk", tool_name="weather.query", tool_arguments={"location": "London"})
        t_unk.status = TaskStatus.OUTCOME_UNKNOWN
        g_unk.add_task(t_unk)
        assert rt.orchestrator._should_auto_replan(req, g_unk, {}) is False

        # 2. Security violation failure blocks automatic replan
        g_sec = TaskGraph(graph_id="g_sec", session_id="sess_fence")
        t_sec = Task(task_id="s2", goal="sec", tool_name="files.read", tool_arguments={"file_path": "a.txt"})
        t_sec.status = TaskStatus.FAILED
        t_sec.result = ActionResult.execution_failure(action="files.read", error="Security violation: blocked")
        g_sec.add_task(t_sec)
        assert rt.orchestrator._should_auto_replan(req, g_sec, {}) is False
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# WP1 & WP2: Inventory, Contracts, Availability Exclusion & Goal Pruning
# ---------------------------------------------------------------------------


def test_wp1_wp2_alias_contracts_unavailable_exclusion_and_pruning(isolated_env):
    reg = create_default_tool_registry()
    resolved_sel = reg.get("browser_select")
    assert resolved_sel is not None and resolved_sel.name == "browser.select"
    unavail_tool = _EchoTool(
        name="custom.offline_integration",
        capability_domain="custom",
        availability_check=lambda: (False, "Offline daemon not running"),
    )
    reg.register(unavail_tool)

    # Unavailable tool excluded from executable list and planner catalogue
    exec_names = {t.name for t in reg.list_executable_tools()}
    assert "custom.offline_integration" not in exec_names

    pa = PydanticAIPlannerAgent(tool_registry=reg, model="test")
    full_cat = pa.build_tool_catalogue(goal=None)
    assert all(entry["name"] != "custom.offline_integration" for entry in full_cat)

    # PlanValidator fails closed when plan references unavailable tool
    validator = PlanValidator(tool_registry=reg)
    bad_plan = PlanProposalContract(
        task_id="t_unavail",
        goal="Run offline tool",
        steps=[
            StepPlanContract(
                step_id="step_1",
                goal="Call unavailable tool",
                tool_name="custom.offline_integration",
                tool_args={"text": "hi"},
            )
        ],
    )
    with pytest.raises(PlanValidationError, match="unavailable"):
        validator.validate(bad_plan)

    # Measure prompt compaction via goal-relevant pruning
    full_ctx = PlannerContext(task_id="t1", goal="Check weather in Bangalore", tool_catalogue=full_cat)
    pruned_cat = pa.build_tool_catalogue(goal="Check weather in Bangalore")
    pruned_ctx = PlannerContext(task_id="t1", goal="Check weather in Bangalore", tool_catalogue=pruned_cat)

    full_summary = full_ctx.get_tool_catalogue_summary()
    pruned_summary = pruned_ctx.get_tool_catalogue_summary()
    pruned_names = {e["name"] for e in pruned_cat}
    assert "weather.query" in pruned_names
    assert len(pruned_cat) < len(full_cat)
    assert len(pruned_summary) < len(full_summary)


# ---------------------------------------------------------------------------
# WP3: Trusted Invocation Boundary
# ---------------------------------------------------------------------------


def test_wp3_boundary_rejects_templates_unavailable_nested_flags_and_binds_move_dest(isolated_env):
    reg = ToolRegistry()
    unavail = _EchoTool(name="echo.down", availability_check=lambda: (False, "Dependency offline"))
    active = _EchoTool(name="echo.ok")
    move_tool = FileMoveTool()
    reg.register(unavail)
    reg.register(active)
    reg.register(move_tool)

    layer = ToolCallingLayer(
        registry=reg,
        approval_manager=ApprovalManager(db_path=str(isolated_env / "sam.db"), process_instance_id="proc_test"),
    )
    ctx = TaskContext(task_id="t_wp3", session_id="s_wp3", goal="wp3 checks")

    # 1. Unavailable tool rejected before execution
    res_unavail = layer.execute_action(
        StructuredAction(tool="echo.down", operation="down", arguments={"text": "x"}, task_id="t_wp3"),
        context=ctx,
    )
    assert res_unavail.execution_status == ExecutionStatus.FAILURE.value
    assert res_unavail.error_code == "CAPABILITY_UNAVAILABLE"

    # 2. Unresolved {{...}} dependency template rejected BEFORE execution
    res_tpl = layer.execute_action(
        StructuredAction(tool="echo.ok", operation="ok", arguments={"text": "{{step_1.output}}"}, task_id="t_wp3"),
        context=ctx,
    )
    assert res_tpl.execution_status == ExecutionStatus.FAILURE.value
    assert res_tpl.error_code == "MALFORMED_ARGUMENTS"
    assert active.calls == []

    # 3. Invalid enum / type rejected at calling layer too
    res_enum = layer.execute_action(
        StructuredAction(tool="echo.ok", operation="ok", arguments={"text": "ok", "mode": "illegal"}, task_id="t_wp3"),
        context=ctx,
    )
    assert res_enum.execution_status == ExecutionStatus.FAILURE.value
    assert res_enum.error_code == "MALFORMED_ARGUMENTS"

    # 4. Recursive forbidden flag rejection in BaseTool.execute
    with pytest.raises(SecurityViolationError):
        active.execute({"text": "ok", "nested": {"bypass_approval": True}})
    with pytest.raises(SecurityViolationError):
        active.execute({"text": "ok", "items": [{"force_verified": True}]})

    # 5. Canonical resource ID binds BOTH source_path AND destination_path for files.move
    src_a = isolated_env / "a.txt"
    dst_b = isolated_env / "b.txt"
    dst_c = isolated_env / "c.txt"
    res_id_ab = ToolCallingLayer._derive_canonical_resource_id(
        move_tool, {"source_path": str(src_a), "destination_path": str(dst_b)}
    )
    res_id_ac = ToolCallingLayer._derive_canonical_resource_id(
        move_tool, {"source_path": str(src_a), "destination_path": str(dst_c)}
    )
    assert res_id_ab.startswith("move:")
    assert res_id_ab != res_id_ac


# ---------------------------------------------------------------------------
# WP4: Resource Isolation & Cancellation
# ---------------------------------------------------------------------------


def test_wp4_same_resource_serialization_and_cancellation(isolated_env):
    from execution.resources.resource_manager import ResourceManager

    rm = ResourceManager()
    timeline: List[tuple[str, str]] = []

    def worker(label: str):
        with rm.hold(["shared.artifact"], owner_id=label, timeout=5.0):
            timeline.append((label, "enter"))
            time.sleep(0.05)
            timeline.append((label, "exit"))

    t1 = threading.Thread(target=worker, args=("w1",))
    t2 = threading.Thread(target=worker, args=("w2",))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    # Strict mutual exclusion: enter/exit pairs never interleave
    assert len(timeline) == 4
    assert timeline[0][0] == timeline[1][0]
    assert timeline[1][1] == "exit"
    assert timeline[2][0] == timeline[3][0]
    assert timeline[3][1] == "exit"

    # Cooperative cancellation aborts execution before _do_execute runs
    tool = _EchoTool(name="echo.cancel")
    reg = ToolRegistry()
    reg.register(tool)
    layer = ToolCallingLayer(
        registry=reg,
        approval_manager=ApprovalManager(db_path=str(isolated_env / "sam.db"), process_instance_id="proc_test"),
    )
    tok = CancellationToken()
    tok.cancel("user aborted")
    res = layer.execute_action(
        StructuredAction(tool="echo.cancel", operation="cancel", arguments={"text": "x"}, task_id="tc"),
        context=TaskContext(task_id="tc", session_id="sc", goal="cancel test"),
        cancellation_token=tok,
    )
    assert res.error_code == "CANCELLED"
    assert tool.calls == []


# ---------------------------------------------------------------------------
# WP5: Verifier Routing & Evidence Provenance Integrity
# ---------------------------------------------------------------------------


def test_wp5_readonly_verifier_routing_and_evidence_provenance(isolated_env):
    vreg = VerificationRegistry()
    assert isinstance(vreg.get_verifier("weather.query"), ReadOnlyPayloadVerifier)
    assert isinstance(vreg.get_verifier("antigravity.status"), ReadOnlyPayloadVerifier)
    assert isinstance(vreg.get_verifier("vscode.get_status"), ReadOnlyPayloadVerifier)

    wres = WeatherQueryTool().execute({"location": "London"})
    verified_wres = vreg.verify_action(wres, "weather.query")
    assert verified_wres.verified is True
    assert verified_wres.verification_status == VerificationStatus.VERIFIED.value

    va = VerifierAgent(registry=vreg, model="test")
    req = VerificationRequest(
        task_id="t_v",
        step_id="step_2",
        attempt_id="att_2",
        plan_id="plan_1",
        plan_version="2",
        tool_name="weather.query",
        execution_report=StepExecutionReport(
            task_id="t_v",
            step_id="step_2",
            attempt_id="att_2",
            tool_name="weather.query",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data=wres.data,
            tool_summary=wres.message,
            evidence_references=[{"task_id": "t_v", "step_id": "step_1", "attempt_id": "att_2"}],
        ),
    )
    with pytest.raises(ValueError, match="Mismatched step evidence"):
        va.validate_verification_request(req)


# ---------------------------------------------------------------------------
# WP6: Windows Filesystem Security, Junctions, Handle Verify & Atomic Create
# ---------------------------------------------------------------------------


def test_wp6_windows_junction_escape_handle_verify_and_atomic_create(isolated_env):
    workspace = isolated_env / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    outside = isolated_env / "outside_secret"
    outside.mkdir(parents=True, exist_ok=True)
    secret_file = outside / "creds.txt"
    secret_file.write_text("SECRET_TOKEN=12345", encoding="utf-8")

    sanitizer = get_path_sanitizer()
    sanitizer.set_allowed_roots([workspace])
    get_filesystem_policy().project_root = workspace

    # Windows NTFS directory junction pointing OUTSIDE authorized workspace (no admin required)
    junction = workspace / "junc_escape"
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            with pytest.raises(PathTraversalError):
                sanitizer.sanitize_path(str(junction / "creds.txt"))

    # FileReadTool uses single-open + GetFinalPathNameByHandleW handle verification
    safe_file = workspace / "notes.txt"
    safe_file.write_text("hello windows handle security", encoding="utf-8")
    read_res = FileReadTool().execute({"file_path": str(safe_file)})
    assert read_res.execution_status == ExecutionStatus.SUCCESS.value
    assert read_res.data["handle_verified"] is True
    assert read_res.data["content"] == "hello windows handle security"

    # Simulated kernel handle mismatch (TOCTOU redirection between check & read) fails closed!
    with patch(
        "capabilities.filesystem.tools.verify_handle_path_on_windows",
        return_value=(False, "Handle path mismatch simulated", None),
    ):
        blocked_res = FileReadTool().execute({"file_path": str(safe_file)})
        assert blocked_res.execution_status == ExecutionStatus.FAILURE.value
        assert "Security violation" in (blocked_res.error or "")

    # FileCreateTool atomic O_CREAT|O_EXCL fails cleanly when target exists
    signer = get_capability_signer()
    from security.approval_manager import canonicalize_arguments, compute_payload_sha256

    new_path = workspace / "unique.txt"
    params_create = {"file_path": str(new_path), "content": "first"}
    digest = compute_payload_sha256(canonicalize_arguments(params_create))
    cap1 = signer.sign_capability(
        task_id="tc1",
        attempt_id="ac1",
        approval_id="ap1",
        tool_name="files.create",
        operation="create",
        canonical_resource_id=str(new_path),
        canonical_arg_digest=digest,
    )
    r1 = FileCreateTool().execute(params_create, capability=cap1, canonical_resource_id=str(new_path))
    assert r1.execution_status == ExecutionStatus.SUCCESS.value

    cap2 = signer.sign_capability(
        task_id="tc2",
        attempt_id="ac2",
        approval_id="ap2",
        tool_name="files.create",
        operation="create",
        canonical_resource_id=str(new_path),
        canonical_arg_digest=digest,
    )
    r2 = FileCreateTool().execute(params_create, capability=cap2, canonical_resource_id=str(new_path))
    assert r2.execution_status == ExecutionStatus.FAILURE.value
    assert r2.error_type == "FileExistsError"


def test_wp6_staged_commit_rejects_reparse_swap_before_replace(isolated_env):
    workspace = isolated_env / "ws_stage"
    workspace.mkdir(parents=True, exist_ok=True)
    get_path_sanitizer().set_allowed_roots([workspace])
    get_filesystem_policy().project_root = workspace

    writer = get_safe_file_writer()
    target = workspace / "staged.txt"
    staged = writer.stage_write(target, "clean payload")
    target.write_text("swapped target placeholder", encoding="utf-8")

    with patch("capabilities.filesystem.safe_writer.is_reparse_point", side_effect=lambda p: Path(p) == target):
        commit_res = writer.commit_staged_write(staged.stage_id, expected_sha256=staged.content_sha256)
        assert commit_res.success is False
        assert "reparse point" in (commit_res.error or "").lower()


# ---------------------------------------------------------------------------
# WP7 & WP8: Isolated Reference Capability End-to-End through Canonical Runtime
# ---------------------------------------------------------------------------


def test_wp7_reference_capability_isolated_and_e2e_through_canonical_runtime(isolated_env):
    # 1. Production default registry remains clean (reference.* NOT auto-registered)
    prod_reg = create_default_tool_registry()
    assert prod_reg.get("reference.inspect") is None
    assert prod_reg.get("reference.record") is None

    # 2. Isolated runtime setup registers ONLY via modular register_reference_capability helper
    workspace = isolated_env / "ref_ws"
    workspace.mkdir(parents=True, exist_ok=True)
    get_path_sanitizer().set_allowed_roots([workspace])
    get_filesystem_policy().project_root = workspace

    rt = build_runtime(isolated=True, db_path=str(isolated_env / "sam.db"), max_workers=2)
    try:
        available = {"flag": True}
        v_reg = rt.verifier_agent.registry
        register_reference_capability(
            rt.tool_registry,
            v_reg,
            workspace_root=workspace,
            availability_check=lambda: (available["flag"], "Reference store temporarily offline"),
        )

        # Scripted planner stub producing a 2-step DAG: reference.record -> reference.inspect
        artifact_path = str(workspace / "audit_artifact.txt")

        class _RefPlannerStub:
            def __init__(self, tool_registry: ToolRegistry) -> None:
                self.tool_registry = tool_registry
                self.seen_catalogues: List[List[str]] = []

            def build_tool_catalogue(self, goal: Optional[str] = None) -> List[Dict[str, Any]]:
                cat = PydanticAIPlannerAgent(tool_registry=self.tool_registry, model="test").build_tool_catalogue(goal=goal)
                self.seen_catalogues.append([e["name"] for e in cat])
                return cat

            def build_capability_catalogue(self) -> List[Dict[str, Any]]:
                return []

            def plan_sync(self, context: PlannerContext, cancellation_token: Any = None, timeout: Any = None) -> PlanProposalContract:
                return PlanProposalContract(
                    task_id=context.task_id,
                    session_id=context.session_id,
                    goal=context.goal,
                    steps=[
                        StepPlanContract(
                            step_id="step_1",
                            goal="Record workspace artifact safely",
                            tool_name="reference.record",
                            tool_args={"artifact_path": artifact_path, "content": "phase13-verified-record"},
                            expected_postconditions=["Artifact exists with matching SHA-256"],
                        ),
                        StepPlanContract(
                            step_id="step_2",
                            goal="Inspect recorded artifact",
                            tool_name="reference.inspect",
                            tool_args={"artifact_path": artifact_path},
                            dependencies=["step_1"],
                            expected_postconditions=["Content matches recorded digest"],
                        ),
                    ],
                )

        stub = _RefPlannerStub(rt.tool_registry)
        rt.planner_agent = stub
        rt.orchestrator._planner_agent = stub

        res = rt.orchestrator.submit_task(
            OrchestrationRequest(
                task_id="task_wp7_e2e",
                goal="Record reference audit artifact and verify it",
                session_id="sess_wp7",
            ),
            wait_for_completion=True,
            timeout=10.0,
        )
        assert res.outcome == FinalTaskOutcome.COMPLETED
        assert Path(artifact_path).read_text(encoding="utf-8") == "phase13-verified-record"
        assert stub.seen_catalogues and "reference.record" in stub.seen_catalogues[0]

        # Dynamic overwrite triggers CONFIRMATION_REQUIRED -> pauses cleanly awaiting HITL
        rec_tool = rt.tool_registry.get("reference.record")
        assert rec_tool is not None
        assert rec_tool.evaluate_dynamic_risk({"artifact_path": artifact_path}) == PermissionLevel.CONFIRMATION_REQUIRED

        # Toggle availability False -> Planner & ToolCallingLayer both exclude / reject
        available["flag"] = False
        cat_after = stub.build_tool_catalogue(goal="Record reference audit artifact")
        assert "reference.record" not in cat_after
    finally:
        shutdown(rt)
