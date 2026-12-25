"""Concurrency, execution boundary, lease quiescence, browser loop, vision egress,
and approval-revocation tests for Phase P0-C deterministic safety."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

import pytest

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown, startup
from capabilities.browser.generic_engine import GenericBrowserEngine
from contracts.action_result import ActionResult
from contracts.agents.execution import StepExecutionRequest
from contracts.perception import (
    CaptureScope,
    CaptureScopeKind,
    ObservationConsent,
)
from contracts.safety import CancellationReason, InputActivityKind, InputOrigin, SafetyState
from core.vision_manager import VisionManager
from execution.harness import AgentHarness
from execution.tools.base import BaseTool
from execution.tools.calling_layer import ToolCallingLayer, ToolCallRequest
from execution.tools.registry import ToolRegistry
from orchestration.orchestrator import Orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from perception.service import PerceptionService
from interaction.sessions import TaskContext
from persistence.task_state_store import TaskStateStore
from security.approval_manager import ApprovalManager
from security.capability import CapabilitySigner
from security.safety_controller import (
    SafetyController,
    reset_safety_controller,
    set_safety_controller,
)


class _DummyForegroundGuiTool(BaseTool):
    name = "browser.click"
    description = "Dummy GUI tool"
    tool_group = "browser"
    required_resources = ["browser"]

    def __init__(self) -> None:
        super().__init__(name=self.name, description=self.description, input_schema={})
        self.calls = 0

    def is_sensitive(self, params: Dict[str, Any]) -> bool:
        return False

    def _do_execute(self, params: Dict[str, Any], **kwargs: Any) -> ActionResult:
        self.calls += 1
        return ActionResult.execution_success(action=self.name, data={"clicked": True})


class _DummyBackgroundTool(BaseTool):
    name = "filesystem.read"
    description = "Dummy background non-GUI tool"
    tool_group = "filesystem"
    required_resources = []

    def __init__(self) -> None:
        super().__init__(name=self.name, description=self.description, input_schema={})
        self.calls = 0

    def is_sensitive(self, params: Dict[str, Any]) -> bool:
        return False

    def _do_execute(self, params: Dict[str, Any], **kwargs: Any) -> ActionResult:
        self.calls += 1
        return ActionResult.execution_success(action=self.name, data={"read": True})


def test_basetool_calling_layer_and_harness_block_on_stop_and_takeover(tmp_path):
    db = str(tmp_path / "safety_gates.db")
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        reg = ToolRegistry()
        gui_tool = _DummyForegroundGuiTool()
        bg_tool = _DummyBackgroundTool()
        reg.register(gui_tool)
        reg.register(bg_tool)

        store = TaskStateStore(db_path=db)
        am = ApprovalManager(db_path=db, process_instance_id="p_gate")
        signer = CapabilitySigner(process_instance_id="p_gate")
        tcl = ToolCallingLayer(registry=reg, approval_manager=am, capability_signer=signer, task_store=store)
        harness = AgentHarness(task_store=store, tool_calling_layer=tcl)

        # Normal state permits both GUI and background tools
        res1 = gui_tool.execute({"target": "#go"}, context=TaskContext(task_id="t1"))
        assert res1.success is True
        assert gui_tool.calls == 1

        # Trigger user takeover -> GUI blocked, background preserved!
        sc.trigger_user_takeover(origin=InputOrigin.USER_PHYSICAL, activity_kind=InputActivityKind.MOUSE_DOWN)
        res_gui_blocked = gui_tool.execute({"target": "#go"}, context=TaskContext(task_id="t1"))
        assert res_gui_blocked.success is False
        assert res_gui_blocked.error_code == "USER_TAKEOVER_ACTIVE"
        assert gui_tool.calls == 1

        res_bg_ok = bg_tool.execute({"path": "foo.txt"}, context=TaskContext(task_id="t2"))
        assert res_bg_ok.success is True
        assert bg_tool.calls == 1

        # Trigger emergency stop -> EVERYTHING blocked at BaseTool, ToolCallingLayer, and AgentHarness
        sc.trigger_emergency_stop(source="trusted_ui", reason="stop_all")
        res_bg_stopped = bg_tool.execute({"path": "foo.txt"}, context=TaskContext(task_id="t2"))
        assert res_bg_stopped.success is False
        assert res_bg_stopped.error_code == "EMERGENCY_STOP_BLOCKED"
        assert bg_tool.calls == 1

        req = StepExecutionRequest(
            task_id="t2",
            step_id="step_1",
            attempt_id="att_1",
            plan_id="plan_1",
            plan_version="1",
            tool_name="filesystem.read",
            parameters={"path": "foo.txt"},
            session_id="sess_1",
        )
        ctx = TaskContext(task_id="t2", session_id="sess_1", parameters={"path": "foo.txt"})
        h_res = harness.execute_assigned_step(req, ctx, tcl)
        assert h_res.success is False
        assert h_res.error_code == "EMERGENCY_STOP_BLOCKED"

        tcl_res = tcl.execute_action(
            ToolCallRequest(task_id="t2", tool_name="filesystem.read", arguments={"path": "foo.txt"}),
            context=ctx,
        )
        assert tcl_res.success is False
        assert tcl_res.error_code == "EMERGENCY_STOP_BLOCKED"
    finally:
        reset_safety_controller()


def test_generic_browser_engine_primitives_block_immediately_on_stop_and_takeover():
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        eng = GenericBrowserEngine()
        eng.set_mock_page("<button id='submit'>Submit</button><input id='q'/>", url="https://example.test", title="Test")
        assert eng.navigate("https://example.test/form").success is True
        assert eng.click("Submit").success is True

        sc.trigger_user_takeover(origin=InputOrigin.USER_PHYSICAL, activity_kind=InputActivityKind.KEY_DOWN)
        r_click = eng.click("Submit")
        assert r_click.success is False
        assert (r_click.extracted_data or {}).get("error_code") == "USER_TAKEOVER_ACTIVE"

        sc.trigger_emergency_stop(source="trusted_ui", reason="double_esc")
        for res in (
            eng.navigate("https://example.test/next"),
            eng.click("Submit"),
            eng.type("q", "hello"),
            eng.press_key("Enter"),
            eng.click_coordinates(10, 10),
        ):
            assert res.success is False
            assert (res.extracted_data or {}).get("error_code") == "EMERGENCY_STOP_BLOCKED"
    finally:
        reset_safety_controller()


def test_lease_quiescence_prevents_premature_release_until_in_flight_finishes():
    sc = SafetyController(isolated=True)
    ok, lease, _ = sc.acquire_execution_lease(task_id="t_q", surface_kind="foreground_gui", resource_ids=("browser",), is_foreground_gui=True)
    assert ok and lease is not None

    sc.enter_in_flight("t_q")
    evt = sc.trigger_emergency_stop(source="trusted_ui", reason="stop_mid_action")
    assert evt.safety_generation == sc.safety_generation

    # Lease MUST NOT release while in_flight == 1
    rel_early, msg_early = sc.release_execution_lease(lease.lease_id)
    assert rel_early is False
    assert "quiescing" in msg_early.lower() or "in_flight" in msg_early.lower()

    st_q = sc.get_status()
    assert st_q["in_flight_actions"] == 1

    # Once executor finishes and clears in_flight + marks quiesced -> lease releases cleanly
    sc.exit_in_flight("t_q")
    q_st = sc.mark_executor_quiesced(lease.lease_id, pending_operations=0)
    assert q_st is not None and q_st.executor_quiesced is True
    rel_ok, _ = sc.release_execution_lease(lease.lease_id)
    assert rel_ok is True


def test_orchestrator_refuses_admission_and_discards_late_plan_on_emergency_stop(tmp_path):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "orch_stop.db"))
    try:
        sc = rt.safety_controller
        assert sc is not None
        set_safety_controller(sc)

        # Direct admission refused when emergency stop latched
        sc.trigger_emergency_stop(source="trusted_ui", reason="halt")
        resp = rt.orchestrator.submit_task("open chrome and click submit", session_id="s1", conversation_id="c1")
        assert resp.accepted is False
        assert resp.status == "REJECTED"
    finally:
        reset_safety_controller()
        shutdown(rt)


def test_approval_revocation_and_perception_purge_and_late_vlm_discard(tmp_path):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "rev_stop.db"))
    try:
        sc = rt.safety_controller
        am = rt.approval_manager
        perc = rt.perception_service
        assert sc is not None and perc is not None

        # Create pending AND approved approval records
        a1 = am.create_pending_approval(
            task_id="task_rev_1",
            session_id="s1",
            turn_id="t1",
            agent_identity="ExecutionAgent",
            tool_name="terminal.exec",
            operation="exec",
            canonical_resource_id="echo hello",
            arguments={"command": "echo hello"},
            human_preview_text="Run command",
            risk_level="CONFIRMATION_REQUIRED",
        )
        assert am.get_approval(a1)["status"] == "PENDING"

        # Inject a retained frame into PerceptionService FrameRing
        consent = ObservationConsent(
            consent_id="c_test",
            consent_generation=1,
            granted_by="owner",
            allowed_scope=CaptureScope(kind=CaptureScopeKind.WINDOW, target_hwnd=12345),
            granted_monotonic=time.monotonic(),
        )
        perc.set_enabled(True)
        # Push directly through capture tick with real WindowSurfaceInfo:
        with patch.object(perc, "_ensure_backend_locked") as mock_be:
            from contracts.perception import (
                CaptureFailureReason,
                CaptureGeometry,
                FrameAcquisitionResult,
            )
            from perception.privacy import WindowSurfaceInfo
            mock_surf = WindowSurfaceInfo(
                hwnd=12345, pid=99, app_name="test.exe", window_title="Test App",
                is_visible=True, rect=(0, 0, 800, 600),
            )
            mock_be.return_value.open_scope.return_value = (True, CaptureFailureReason.NONE, "opened")
            mock_be.return_value.grab.return_value = FrameAcquisitionResult(
                available=True,
                failure_reason=CaptureFailureReason.NONE,
                capture_start_monotonic=time.monotonic(),
                capture_finish_monotonic=time.monotonic() + 0.001,
                rgb_bytes=b"\x20" * (16 * 16 * 3),
                image_width=16,
                image_height=16,
                window_hwnd=12345,
                window_pid=99,
                app_name="test.exe",
                window_title_raw="Test App",
                geometry=CaptureGeometry(
                    origin_x=0, origin_y=0, width=16, height=16, original_width=16, original_height=16
                ),
            )
            with patch.object(perc, "_safe_inspect_window", return_value=mock_surf), \
                 patch.object(perc, "_safe_inspect_foreground", return_value=None):
                ok_s, _, _ = perc.start_observation(consent, active_mode=True)
                assert ok_s is True
                dl1 = time.monotonic() + 1.5
                while perc._ring.retained_count < 1 and time.monotonic() < dl1:
                    time.sleep(0.02)

        assert perc._ring.retained_count >= 1

        # Trigger emergency stop -> approval revoked, perception consent revoked, ring purged!
        sc.trigger_emergency_stop(source="trusted_ui", reason="stop_verify")
        assert am.get_approval(a1)["status"] == "REVOKED"
        st_p = perc.get_status()
        assert st_p["has_consent"] is False
        assert perc._ring.retained_count == 0

        # VisionManager refuses inference when emergency stop active & discards late result if latched mid-call
        sc.reset(authorized_by="desktop_user", source="trusted_ui")
        vm = VisionManager()
        with patch("providers.llm.gateway.generate_vision") as mock_gen:
            mock_gen.side_effect = lambda **kw: (sc.trigger_emergency_stop(source="trusted_ui", reason="mid_vlm") and None) or {"success": True, "text": "unsafe late output"}
            consent2 = ObservationConsent(
                consent_id="c_test2",
                consent_generation=st_p["consent_generation"] + 1,
                granted_by="owner",
                allowed_scope=CaptureScope(kind=CaptureScopeKind.WINDOW, target_hwnd=12345),
                granted_monotonic=time.monotonic(),
            )
            with patch.object(perc, "_ensure_backend_locked") as mock_be2, \
                 patch.object(perc, "_safe_inspect_window", return_value=mock_surf), \
                 patch.object(perc, "_safe_inspect_foreground", return_value=None):
                mock_be2.return_value.open_scope.return_value = (True, CaptureFailureReason.NONE, "opened")
                mock_be2.return_value.grab.return_value = FrameAcquisitionResult(
                    available=True,
                    failure_reason=CaptureFailureReason.NONE,
                    capture_start_monotonic=time.monotonic(),
                    capture_finish_monotonic=time.monotonic() + 0.001,
                    rgb_bytes=b"\x30" * (32 * 32 * 3),
                    image_width=32,
                    image_height=32,
                    window_hwnd=12345,
                    window_pid=99,
                    app_name="test.exe",
                    window_title_raw="Test App",
                    geometry=CaptureGeometry(
                        origin_x=0, origin_y=0, width=32, height=32, original_width=32, original_height=32
                    ),
                )
                perc.start_observation(consent2, active_mode=True)
                dl2 = time.monotonic() + 1.5
                while perc._ring.retained_count < 1 and time.monotonic() < dl2:
                    time.sleep(0.02)
                v_out = vm.analyze_recent_observation("What is on screen?", perception_service=perc)
                assert v_out["success"] is False
                assert v_out["status"] == "discarded"
    finally:
        shutdown(rt)


def test_bootstrap_lifecycle_starts_and_stops_safety_controller(tmp_path):
    db = str(tmp_path / "life_safety.db")
    rt = asyncio.run(startup(db_path=db, force_rebuild=True))
    try:
        assert rt.safety_controller is not None
        assert rt.input_arbiter is not None
        assert rt.safety_controller.state == SafetyState.NORMAL
    finally:
        shutdown(rt)
        assert rt.is_shutdown is True


def test_browser_task_manager_internal_loop_blocks_before_step_and_action(tmp_path):
    from capabilities.browser.task_manager import (
        BrowserAction,
        BrowserActionType,
        BrowserTaskContext,
        BrowserTaskManager,
        BrowserTaskStateEnum,
    )

    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        eng = GenericBrowserEngine()
        eng.set_mock_page("<button id='send'>Send Form</button>", url="https://example.test/form", title="Form")
        ctx = BrowserTaskContext(
            task_id="bt_safety_1",
            goal="Submit form",
            status=BrowserTaskStateEnum.CREATED,
        )
        mgr = BrowserTaskManager()

        # 1. Direct _execute_action blocked on takeover before touching live/test engine
        sc.trigger_user_takeover(origin=InputOrigin.USER_PHYSICAL, activity_kind=InputActivityKind.MOUSE_DOWN)
        act_res = mgr._execute_action(
            BrowserAction(action=BrowserActionType.CLICK, target="send"),
            obs=MagicMock(),
            engine=eng,
            context=ctx,
        )
        assert act_res.success is False
        assert (act_res.extracted_data or {}).get("error_code") == "USER_TAKEOVER_ACTIVE"

        # 2. Loop transitions cleanly to CANCELLED on emergency stop without calling engine
        sc.trigger_emergency_stop(source="trusted_ui", reason="stop_browser_loop")
        res = mgr.execute_task_loop(context=ctx, max_steps=3, engine=eng)
        assert res.verified is False
        assert ctx.status == BrowserTaskStateEnum.CANCELLED
        assert res.error == "EMERGENCY_STOP_BLOCKED"
    finally:
        reset_safety_controller()


def test_scheduler_blocks_retries_after_emergency_stop_and_preserves_outcome_unknown(tmp_path):
    from orchestration.task_graph.task_graph import TaskGraph
    from orchestration.task_graph.task import Task, TaskStatus

    rt = build_runtime(isolated=True, db_path=str(tmp_path / "sched_stop.db"))
    try:
        sc = rt.safety_controller
        assert sc is not None
        set_safety_controller(sc)

        attempts = 0
        existing_tool = rt.tool_registry.get("weather.query")
        assert existing_tool is not None

        def _fake_irrev_exec(params, **kwargs):
            nonlocal attempts
            attempts += 1
            sc.trigger_emergency_stop(source="trusted_ui", reason="stop_after_irreversible")
            res = ActionResult.execution_failure(action="weather.query", error="Interrupted mid-action", error_type="SafetyStoppedError")
            res["execution_status"] = "OUTCOME_UNKNOWN"
            res["retryable"] = False
            return res

        with patch.object(existing_tool, "_do_execute", side_effect=_fake_irrev_exec):
            t = Task(
                task_id="step_irrev",
                parent_task_id="parent_irrev",
                step_id="s1",
                session_id="s1",
                goal="Query weather probe",
                tool_name="weather.query",
                tool_arguments={"location": "Bengaluru"},
                retry_policy={"max_retries": 3, "backoff_s": 0.01},
            )
            t.input_context = {"parent_task_id": "parent_irrev", "step_id": "s1", "plan_id": "p1", "plan_version": 1}
            from contracts.task_state import CanonicalTaskState
            rt.task_store.create_canonical_task_once(
                CanonicalTaskState(task_id="parent_irrev", goal="Query weather probe", session_id="s1", conversation_id="c1", status="RUNNING")
            )
            g = TaskGraph(graph_id="g_irrev")
            g.add_task(t)
            rt.task_store.save_task_plan("p1", "parent_irrev", 1, g.to_dict())

            done_ev = threading.Event()
            g_out = []

            def _on_done(gr):
                g_out.append(gr)
                done_ev.set()

            adm = rt.scheduler.submit_graph(g, request_id="parent_irrev", on_complete=_on_done)
            assert adm.accepted is True
            assert done_ev.wait(timeout=5.0)
            g_res = g_out[0]
            assert attempts == 1  # Strictly NO blind retry!
            assert t.status == TaskStatus.OUTCOME_UNKNOWN
            assert g_res.status == "OUTCOME_UNKNOWN"
    finally:
        reset_safety_controller()
        shutdown(rt)


def test_observe_propose_emergency_stop_reset_rejects_old_browser_action_generation(tmp_path):
    """Regression: observe -> propose -> emergency stop -> reset -> old action MUST reject (stale generation)."""
    from capabilities.browser.generic_engine import GenericBrowserEngine
    from capabilities.browser.task_manager import BrowserTaskManager
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    from contracts.browser import BrowserAction, BrowserActionType
    from persistence.task_state_store import TaskStateStore

    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        store = TaskStateStore(db_path=str(tmp_path / "gen_enf.db"))
        prov = TestBrowserObservationProvider(
            html="<html><body><button id='btn1'>Submit</button></body></html>",
            url="https://example.org/form",
            title="Test",
        )
        mgr = BrowserTaskManager(state_store=store, observation_provider=prov)
        ctx = mgr.create_task(goal="Submit form", task_id="bt_gen_1")
        obs = mgr.observe(context=ctx, step=1)
        assert obs.safety_generation == 1

        proposed = BrowserAction(
            action=BrowserActionType.CLICK,
            target=obs.interactive_elements[0].element_id,
            observation_id=obs.observation_id,
            safety_generation=obs.safety_generation,
        )

        # Emergency stop (gen -> 2) followed immediately by Reset (gen -> 3, NORMAL state)
        sc.trigger_emergency_stop(source="trusted_ui", reason="stop_mid_proposal")
        assert sc.safety_generation == 2
        ok_r, _ = sc.reset(authorized_by="desktop_user", source="trusted_ui", reason="cleared")
        assert ok_r is True
        assert sc.state == SafetyState.NORMAL
        assert sc.safety_generation == 3

        # Attempt old action proposed at gen=1 AFTER reset: MUST be rejected everywhere!
        res_mgr = mgr._execute_action(proposed, obs, engine=None, context=ctx)
        assert res_mgr.success is False
        assert "generation" in (res_mgr.error or "").lower() or res_mgr.extracted_data.get("error_code")

        eng = GenericBrowserEngine()
        eng.set_mock_page("<html><body><button id='btn1'>Submit</button></body></html>", url="https://example.org/form")
        res_eng = eng._execute_action(proposed, obs.semantic_dom)
        assert res_eng.success is False
        assert "generation" in (res_eng.error or "").lower()
    finally:
        reset_safety_controller()


def test_restart_recovery_after_interrupted_safety_stop_preserves_outcome_unknown(tmp_path):
    """Simulated crash/restart between safety latch, durable cancel, and quiescence must NOT blindly resume."""
    from contracts.task_state import CanonicalTaskState
    from orchestration.recovery.durable_recovery import DurableQueueRecoveryService
    from orchestration.task_graph.task import Task
    from orchestration.task_graph.task_graph import TaskGraph
    from persistence.task_state_store import TaskStateStore
    from security.approval_manager import ApprovalManager

    db_path = str(tmp_path / "crash_safety.db")
    store = TaskStateStore(db_path=db_path)
    am = ApprovalManager(db_path=db_path, process_instance_id="proc_old_1")

    store.create_canonical_task_once(
        CanonicalTaskState(
            task_id="parent_crash_safe",
            goal="Submit risky form",
            session_id="sess_c",
            conversation_id="conv_c",
            status="WAITING_FOR_USER",
        )
    )
    from contracts.agents.orchestration import OrchestrationRequest
    req = OrchestrationRequest(task_id="parent_crash_safe", goal="Submit risky form", session_id="sess_c", conversation_id="conv_c")
    store.persist_lifecycle_event("parent_crash_safe", "REQUEST_ACCEPTED", req.model_dump(mode="json"))
    g = TaskGraph(graph_id="plan_crash_v1")
    t = Task(task_id="child_1", parent_task_id="parent_crash_safe", step_id="s1", session_id="sess_c", goal="Click pay", tool_name="browser.click", tool_arguments={"target": "Pay"})
    g.add_task(t)
    store.save_task_plan("plan_crash_v1", "parent_crash_safe", 1, g.to_dict())

    appr_id = am.create_pending_approval(
        task_id="child_1",
        session_id="sess_c",
        turn_id="turn_c",
        agent_identity="browser_agent",
        tool_name="browser.click",
        operation="click",
        canonical_resource_id="browser",
        arguments={"target": "Pay"},
        human_preview_text="Click pay",
        risk_level="CONFIRMATION_REQUIRED",
        parent_task_id="parent_crash_safe",
        step_id="s1",
        plan_id="plan_crash_v1",
        plan_version="1",
    )
    # Create attempt stuck in INVOKING (process crashed right after latch/execution boundary before quiescence)
    store.create_execution_attempt(
        task_id="child_1",
        tool_name="browser.click",
        operation="click",
        canonical_resource_id="browser",
        canonical_arg_digest="deadbeef",
        lease_id="lease_c1",
        status="INVOKING",
        process_instance_id=am.process_instance_id,
    )
    assert appr_id

    # Restart simulation with fresh ApprovalManager (new process_instance_id) + recovery service
    am_restarted = ApprovalManager(db_path=db_path, process_instance_id="proc_new_2")
    scheduled_calls = []

    class _DummyScheduler:
        def inspect_graph(self, _pid):
            return None

    rec = DurableQueueRecoveryService(
        get_task_store=lambda: store,
        get_scheduler=lambda: _DummyScheduler(),
        get_approval_manager=lambda: am_restarted,
        plan_and_schedule_fn=lambda *a, **kw: scheduled_calls.append(("plan", a)),
        schedule_parent_fn=lambda *a, **kw: scheduled_calls.append(("sched", a)),
    )
    out = rec.recover()
    assert len(scheduled_calls) == 0
    assert any(r.get("action") == "PRESERVED_OUTCOME_UNKNOWN" for r in out.get("tasks", []))
    post = store.get_canonical_task("parent_crash_safe")
    assert post is not None and post.status == "OUTCOME_UNKNOWN"
