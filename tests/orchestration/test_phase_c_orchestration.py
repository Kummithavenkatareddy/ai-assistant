"""
Phase C: Canonical LLM Task-Graph Orchestration Test Suite.

Validates the full Phase C control chain:
LLM PLAN -> VALIDATE -> TASK GRAPH -> SCHEDULER -> MAX 3 AGENTS -> WORKFLOW -> EXECUTION -> VERIFICATION -> TASK RESULT -> GRAPH UPDATE -> DEPENDENT TASK UNLOCK -> FINAL RESULT AGGREGATION
"""

import pytest
import time
import uuid
from typing import Dict, Any
from unittest.mock import patch, MagicMock

from contracts.task_graph import (
    Goal,
    TaskGraphContract,
    TaskNode,
    TaskDependency,
    TaskResult,
    TaskArtifact,
    TaskStatus,
    TaskPriority,
    WorkflowType,
    VerificationResult,
)
from core.task_graph.validator import TaskGraphValidator, PlanValidationError
from core.task_graph.engine import TaskGraphEngine
from core.planner.task_graph_planner import TaskGraphPlanner, get_task_graph_planner
from core.task_scheduler import get_task_scheduler, reset_task_scheduler
from core.agent_pool import get_agent_pool, reset_agent_pool
from core.orchestrator import get_orchestrator, reset_orchestrator
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from orchestration.aggregator import TaskResultAggregator


@pytest.fixture(autouse=True)
def clean_environment():
    """Ensures clean singletons between test cases."""
    reset_orchestrator()
    reset_task_scheduler()
    reset_agent_pool()
    get_pending_interaction_manager().clear()
    with patch("core.task_context_index.get_task_context_index") as mock_tci:
        mock_idx = MagicMock()
        mock_idx.index_task.return_value = None
        mock_idx.query_similar.return_value = []
        mock_tci.return_value = mock_idx
        yield
    reset_orchestrator()
    reset_task_scheduler()
    reset_agent_pool()
    get_pending_interaction_manager().clear()


# ==============================================================================
# Test A: Single deterministic task ("open Spotify")
# ==============================================================================
def test_a_single_deterministic_task():
    orch = get_orchestrator()
    graph = orch.plan_task_graph("open Spotify")
    assert graph is not None
    assert len(graph.tasks) >= 1
    assert graph.tasks[0].workflow_type in (WorkflowType.SPOTIFY, "spotify")
    assert graph.tasks[0].operation in ("open_app", "open")

    with patch("execution.drivers.desktop.app_actions.launch_app", return_value=(True, "Spotify launched", {"hwnd": 1234})):
        res = orch.execute_task_graph(graph, timeout=5.0)
        assert res["status"] in ("COMPLETED", "SUCCESS")
        assert "Spotify" in res["response_text"] or "open" in res["response_text"].lower()


# ==============================================================================
# Test B: Multi-step Spotify ("search for relaxing music and play it")
# ==============================================================================
def test_b_multi_step_spotify():
    orch = get_orchestrator()
    graph = orch.plan_task_graph("search for relaxing music and play it on Spotify")
    assert len(graph.tasks) >= 3
    # Check dependencies: search -> play -> verify
    task_ops = {t.operation: t for t in graph.tasks}
    assert "search" in task_ops or "spotify_search" in task_ops
    assert "play" in task_ops or "spotify_play" in task_ops

    with patch("execution.drivers.desktop.app_actions.launch_app", return_value=(True, "Spotify launched", {"hwnd": 1234})), \
         patch("execution.drivers.spotify.driver.SpotifyDriver.search_candidates", return_value=[{"title": "Relaxing Music", "artist": "Artist", "type": "track", "uri": "spotify:track:123"}]), \
         patch("execution.verification.spotify.get_spotify_song", return_value="Relaxing Music - Artist"):
        res = orch.execute_task_graph(graph, timeout=10.0)
        assert res["status"] == "COMPLETED"
        assert "relaxing music" in res["response_text"].lower() or "spotify" in res["response_text"].lower()


# ==============================================================================
# Test C: WhatsApp send ("send Rahul 'I'll reach home in 20 minutes'")
# ==============================================================================
def test_c_whatsapp_send():
    orch = get_orchestrator()
    graph = orch.plan_task_graph("send Rahul 'I will reach home in 20 minutes' on WhatsApp")
    with patch("execution.drivers.desktop.app_actions.launch_app", return_value=(True, "WhatsApp launched", {"hwnd": 5678})), \
         patch("execution.drivers.whatsapp.driver.WhatsAppAutomation.send_message", return_value=(True, "Message sent to Rahul", {"verified": True, "verification_status": "MESSAGE_SEND_VERIFIED", "contact": "Rahul", "message": "I will reach home in 20 minutes"})):
        res = orch.execute_task_graph(graph, timeout=10.0)
        assert res["status"] == "COMPLETED"
        assert "Rahul" in res["response_text"]
        assert any(a["artifact_type"] == "message_receipt" for a in res["artifacts"])


# ==============================================================================
# Test D: WhatsApp ambiguity handling
# ==============================================================================
def test_d_whatsapp_ambiguity():
    orch = get_orchestrator()
    # Ambiguous recipient "someone"
    graph = orch.plan_task_graph("send someone 'hello' on WhatsApp")
    res = orch.execute_task_graph(graph, timeout=5.0)
    assert res["status"] in ("WAITING_FOR_USER", "PARTIAL")
    pim = get_pending_interaction_manager()
    active = pim.get_active()
    assert active is not None
    assert active.workflow_type == "WHATSAPP"


# ==============================================================================
# Test E: Weather missing location -> WAITING_FOR_USER
# ==============================================================================
def test_e_weather_missing_location():
    orch = get_orchestrator()
    # Direct task with missing location
    node = TaskNode(
        task_id="weather_missing",
        goal_id="goal_weather_1",
        workflow_type=WorkflowType.WEATHER,
        operation="resolve_location",
        description="Resolve location for weather",
        inputs={},  # Location is empty!
        required_resources=[],
    )
    graph = TaskGraphContract(
        graph_id="g_weather",
        goal_id="goal_weather_1",
        summary="what's the weather",
        tasks=[node],
    )
    res = orch.execute_task_graph(graph, timeout=5.0)
    assert res["status"] in ("WAITING_FOR_USER", "PARTIAL")
    pim = get_pending_interaction_manager()
    active = pim.get_active()
    assert active is not None
    assert active.workflow_type == "WEATHER"
    assert "location" in active.missing_slots


# ==============================================================================
# Test F: Weather continuation -> resumes SAME task
# ==============================================================================
def test_f_weather_continuation():
    orch = get_orchestrator()
    node = TaskNode(
        task_id="weather_task_cont",
        goal_id="goal_weather_cont",
        workflow_type=WorkflowType.WEATHER,
        operation="resolve_location",
        description="Resolve weather location",
        inputs={},  # initially empty
        required_resources=[],
    )
    graph = TaskGraphContract(
        graph_id="g_weather_cont",
        goal_id="goal_weather_cont",
        summary="weather please",
        tasks=[node],
    )
    res1 = orch.execute_task_graph(graph, timeout=5.0)
    assert res1["status"] in ("WAITING_FOR_USER", "PARTIAL")

    # User provides location "Bangalore"
    from core.executive_agent import get_executive_agent
    exec_agent = get_executive_agent()
    resumed = exec_agent.resume_goal_with_clarification(
        goal_id="goal_weather_cont",
        filled_slots={"location": "Bangalore"},
        follow_up_text="Bangalore",
    )
    assert resumed is True
    goal = exec_agent.goals.get("goal_weather_cont")
    assert goal is not None
    assert "bangalore" in goal.goal_text.lower()


# ==============================================================================
# Test G: Cross-workflow isolation (weather "Bangalore" NEVER touches WhatsApp)
# ==============================================================================
def test_g_cross_workflow_isolation():
    pim = get_pending_interaction_manager()
    # Register active weather pending interaction
    weather_pending = PendingInteraction(
        goal_id="goal_weather_iso",
        task_id="task_weather_iso",
        workflow_type="WEATHER",
        question="Which location's weather would you like to know?",
        missing_slots=["location"],
        required_inputs=["location"],
        created_at=time.time(),
    )
    pim.register(weather_pending)

    from core.executive_agent import get_executive_agent
    exec_agent = get_executive_agent()
    # User replies with "Bangalore"
    res = exec_agent.resume_goal_with_clarification(
        goal_id="goal_weather_iso",
        filled_slots={"location": "Bangalore"},
        follow_up_text="Bangalore",
    )
    assert res is True
    goal = exec_agent.goals.get("goal_weather_iso")
    assert goal is not None
    assert "whatsapp" not in getattr(goal, "workflow_type", "").lower()
    assert "contact=''" not in str(getattr(goal, "task_queue", []))
    assert "bangalore" in goal.goal_text.lower()


# ==============================================================================
# Test H: Bus search ("search buses from Bangalore to Nellore for 29 September")
# ==============================================================================
def test_h_bus_search():
    from capabilities.browser.task_manager import BrowserTaskManager
    btm = BrowserTaskManager.get_instance()
    mock_bus_html = """
    <html>
      <body>
        <div class="service-card">
          <span class="operator">APSRTC Garuda Plus</span>
          <span class="fare">₹750</span>
          <span class="departure">21:30</span>
          <span class="arrival">04:30</span>
        </div>
      </body>
    </html>
    """
    from capabilities.browser.observation_provider import TestBrowserObservationProvider, RealBrowserObservationProvider
    btm.observation_provider = TestBrowserObservationProvider(mock_bus_html, url="https://www.abhibus.com/bus_search/Bangalore/Nellore/2026-09-29", title="AbhiBus Results")
    try:
        orch = get_orchestrator()
        graph = orch.plan_task_graph("search buses from Bangalore to Nellore for 29 September")
        res = orch.execute_task_graph(graph, timeout=10.0)
        assert res["status"] == "COMPLETED"
        assert any(a["artifact_type"] == "structured_bus_results" for a in res["artifacts"])
        assert "Bangalore to Nellore" in res["response_text"]
    finally:
        btm.observation_provider = RealBrowserObservationProvider()



# ==============================================================================
# Test I: Five-line multi-task request
# ==============================================================================
def test_i_five_line_multi_task_request():
    orch = get_orchestrator()
    compound_cmd = (
        "Open Spotify and play relaxing music.\n"
        "Send Rahul 'I will reach home in 20 minutes' on WhatsApp.\n"
        "Search buses from Bangalore to Nellore for tomorrow.\n"
        "Tell me the weather in Bangalore.\n"
        "Open browser."
    )
    graph = orch.plan_task_graph(compound_cmd)
    assert len(graph.tasks) >= 5
    # Distinct workflow branches exist
    wf_types = {t.workflow_type for t in graph.tasks}
    assert WorkflowType.SPOTIFY in wf_types or "spotify" in wf_types
    assert WorkflowType.WHATSAPP in wf_types or "whatsapp" in wf_types
    assert WorkflowType.WEATHER in wf_types or "weather" in wf_types

    res = orch.execute_task_graph(graph, timeout=20.0)
    assert res["status"] == "COMPLETED"
    # All branches represented in summary
    resp = res["response_text"]
    assert "Spotify" in resp
    assert "WhatsApp" in resp
    assert "bus" in resp.lower() or "buses" in resp.lower()
    assert "Bangalore" in resp


# ==============================================================================
# Test J: Three-agent maximum
# ==============================================================================
def test_j_three_agent_maximum():
    pool = get_agent_pool()
    sched = get_task_scheduler()

    # Create 5 independent parallel-ready tasks
    tasks = []
    for i in range(5):
        node = TaskNode(
            task_id=f"t_max_{i}",
            goal_id="g_max_agent",
            workflow_type=WorkflowType.WEATHER,
            operation="weather_query",
            inputs={"location": f"City_{i}"},
            required_resources=[],
        )
        tasks.append(node)

    graph = TaskGraphContract(
        graph_id="g_agent_pool_max",
        goal_id="g_max_agent",
        tasks=tasks,
    )

    sched.schedule_graph(graph)
    # Check that pool active agents never exceeds 3
    active_count = pool.get_active_agent_count()
    assert active_count <= 3
    assert pool.max_active_agents == 3


# ==============================================================================
# Test K: Queue behavior (4th/5th tasks remain queued)
# ==============================================================================
def test_k_queue_behavior():
    pool = get_agent_pool()
    sched = get_task_scheduler()

    tasks = [
        TaskNode(
            task_id=f"t_q_{i}",
            goal_id="g_queue_test",
            workflow_type=WorkflowType.WEATHER,
            operation="weather_query",
            inputs={"location": f"Location_{i}"},
            required_resources=[],
        )
        for i in range(5)
    ]
    graph = TaskGraphContract(graph_id="g_q", goal_id="g_queue_test", tasks=tasks)
    sched.schedule_graph(graph)

    # Active tasks in pool <= 3
    assert len(pool.get_active_agents()) <= 3
    # Check panel state queued tasks
    orch = get_orchestrator()
    panel = orch.get_agents_panel_state()
    assert panel["active_tasks_count"] >= 1


# ==============================================================================
# Test L: Dependency unlock
# ==============================================================================
def test_l_dependency_unlock():
    node_a = TaskNode(
        task_id="dep_task_a",
        goal_id="g_dep",
        workflow_type=WorkflowType.SPOTIFY,
        operation="open_app",
        inputs={"app_name": "spotify"},
        required_resources=[],
    )
    node_b = TaskNode(
        task_id="dep_task_b",
        goal_id="g_dep",
        workflow_type=WorkflowType.SPOTIFY,
        operation="play",
        inputs={"query": "classical music"},
        dependencies=[TaskDependency(task_id="dep_task_a")],
        required_resources=[],
    )
    engine = TaskGraphEngine(TaskGraphContract(graph_id="g_dep", goal_id="g_dep", tasks=[node_a, node_b]))

    ready = engine.get_ready_tasks()
    assert len(ready) == 1
    assert ready[0].task_id == "dep_task_a"
    assert node_b.status == TaskStatus.BLOCKED

    # Complete task A
    res_a = TaskResult(
        task_id="dep_task_a",
        goal_id="g_dep",
        status=TaskStatus.COMPLETED,
        result={"summary": "Spotify opened"},
        verification=VerificationResult(verified=True),
    )
    newly_ready = engine.handle_task_completion("dep_task_a", res_a)
    assert len(newly_ready) == 1
    assert newly_ready[0].task_id == "dep_task_b"
    assert node_b.status == TaskStatus.READY


# ==============================================================================
# Test M: Parallel independent tasks
# ==============================================================================
def test_m_parallel_independent_tasks():
    node_1 = TaskNode(
        task_id="ind_1",
        goal_id="g_ind",
        workflow_type=WorkflowType.WEATHER,
        operation="weather_query",
        inputs={"location": "Bangalore"},
        required_resources=[],
    )
    node_2 = TaskNode(
        task_id="ind_2",
        goal_id="g_ind",
        workflow_type=WorkflowType.WEATHER,
        operation="weather_query",
        inputs={"location": "Delhi"},
        required_resources=[],
    )
    engine = TaskGraphEngine(TaskGraphContract(graph_id="g_ind", goal_id="g_ind", tasks=[node_1, node_2]))
    ready = engine.get_ready_tasks()
    # Both are immediately ready to run in parallel
    assert len(ready) == 2


# ==============================================================================
# Test N: Resource contention (DESKTOP_INPUT mutex)
# ==============================================================================
def test_n_resource_contention():
    sched = get_task_scheduler()
    lock = sched.get_resource_lock("DESKTOP_INPUT")
    assert not lock.locked()

    # Acquire lock
    lock.acquire()
    assert lock.locked()

    # Second acquisition fails (non-blocking test)
    assert not lock.acquire(blocking=False)
    lock.release()
    assert not lock.locked()


# ==============================================================================
# Test O: Task failure isolation
# ==============================================================================
def test_o_task_failure_isolation():
    # Branch 1: Task A (fails) -> Task B (blocked on A)
    # Branch 2: Task C (independent, succeeds)
    task_a = TaskNode(task_id="t_fail_a", goal_id="g_iso", workflow_type=WorkflowType.SPOTIFY, operation="open_app")
    task_b = TaskNode(task_id="t_fail_b", goal_id="g_iso", workflow_type=WorkflowType.SPOTIFY, operation="play", dependencies=[TaskDependency(task_id="t_fail_a")])
    task_c = TaskNode(task_id="t_ok_c", goal_id="g_iso", workflow_type=WorkflowType.WEATHER, operation="weather_query", inputs={"location": "Bangalore"})

    engine = TaskGraphEngine(TaskGraphContract(graph_id="g_iso", goal_id="g_iso", tasks=[task_a, task_b, task_c]))

    # Fail Task A
    res_a = TaskResult(task_id="t_fail_a", goal_id="g_iso", status=TaskStatus.FAILED, error="App crashed")
    engine.handle_task_completion("t_fail_a", res_a)

    # Task B should fail/skip due to cascade
    assert task_b.status in (TaskStatus.FAILED, TaskStatus.SKIPPED)

    # Task C is completely unaffected and remains READY
    assert task_c.status == TaskStatus.READY


# ==============================================================================
# Test P: Partial goal result
# ==============================================================================
def test_p_partial_goal_result():
    task_ok = TaskNode(task_id="p_ok", goal_id="g_part", workflow_type=WorkflowType.WEATHER, operation="weather_query", inputs={"location": "Bangalore"})
    task_fail = TaskNode(task_id="p_fail", goal_id="g_part", workflow_type=WorkflowType.SPOTIFY, operation="open_app")

    graph = TaskGraphContract(graph_id="g_part", goal_id="g_part", tasks=[task_ok, task_fail])
    engine = TaskGraphEngine(graph)

    # Manually simulate partial completion
    res_ok = TaskResult(task_id="p_ok", goal_id="g_part", status=TaskStatus.COMPLETED, result={"summary": "Bangalore 27°C", "data": {"temp": 27}})
    res_fail = TaskResult(task_id="p_fail", goal_id="g_part", status=TaskStatus.FAILED, error="Spotify unavailable")
    engine.handle_task_completion("p_ok", res_ok)
    engine.handle_task_completion("p_fail", res_fail)

    agg = TaskResultAggregator().aggregate(engine, engine.collect_results())
    assert agg["status"] == "PARTIAL"
    assert len(agg["successful_branches"]) == 1
    assert len(agg["failed_branches"]) == 1
    assert "Bangalore" in agg["response_text"]
    assert "failed" in agg["response_text"].lower()


# ==============================================================================
# Test Q: Cancellation
# ==============================================================================
def test_q_cancellation():
    sched = get_task_scheduler()
    task = sched.create_task("test cancellation", metadata={"session_id": "sess_c"})
    assert task.status in (TaskStatus.QUEUED, TaskStatus.READY, TaskStatus.EXECUTING)

    cancelled = sched.cancel_task(task.task_id, reason="User cancelled")
    assert cancelled is True
    assert task.status == TaskStatus.CANCELLED
    assert task.cancellation_token.is_set()


# ==============================================================================
# Test R: Invalid LLM JSON
# ==============================================================================
def test_r_invalid_llm_json():
    planner = get_task_graph_planner()
    with pytest.raises(PlanValidationError):
        TaskGraphValidator.validate_raw_plan("{not-valid-json}")


# ==============================================================================
# Test S: Missing dependency
# ==============================================================================
def test_s_missing_dependency():
    node = TaskNode(
        task_id="t_orphan",
        goal_id="g_s",
        workflow_type=WorkflowType.SPOTIFY,
        operation="play",
        dependencies=[TaskDependency(task_id="non_existent_task")],
    )
    graph = TaskGraphContract(graph_id="g_s", goal_id="g_s", tasks=[node])
    with pytest.raises(PlanValidationError, match="non-existent dependency"):
        TaskGraphValidator.validate(graph)


# ==============================================================================
# Test T: Dependency cycle
# ==============================================================================
def test_t_dependency_cycle():
    node_1 = TaskNode(task_id="t_c1", goal_id="g_t", workflow_type=WorkflowType.SPOTIFY, operation="open_app", dependencies=[TaskDependency(task_id="t_c2")])
    node_2 = TaskNode(task_id="t_c2", goal_id="g_t", workflow_type=WorkflowType.SPOTIFY, operation="play", dependencies=[TaskDependency(task_id="t_c1")])
    graph = TaskGraphContract(graph_id="g_t", goal_id="g_t", tasks=[node_1, node_2])
    with pytest.raises(PlanValidationError, match="Cyclic dependency detected"):
        TaskGraphValidator.validate(graph)


# ==============================================================================
# Test U: Unknown workflow/operation
# ==============================================================================
def test_u_unknown_workflow_operation():
    raw_plan = {
        "goal": {"goal_id": "g_u", "summary": "Bad workflow"},
        "tasks": [
            {
                "task_id": "t_u1",
                "workflow_type": "UNREGISTERED_WORKFLOW_XYZ",
                "operation": "bad_op",
            }
        ]
    }
    with pytest.raises(PlanValidationError, match="Unknown workflow_type"):
        TaskGraphValidator.validate_raw_plan(raw_plan)


# ==============================================================================
# Test V: Unknown capability
# ==============================================================================
def test_v_unknown_capability():
    raw_plan = {
        "goal": {"goal_id": "g_v", "summary": "Unregistered capability"},
        "tasks": [
            {
                "task_id": "t_v1",
                "workflow_type": "spotify",
                "operation": "destroy_computer_drive",
            }
        ]
    }
    with pytest.raises(PlanValidationError, match="Unapproved operation"):
        TaskGraphValidator.validate_raw_plan(raw_plan)


# ==============================================================================
# Test W: Planner retry bounded
# ==============================================================================
def test_w_planner_retry_bounded():
    planner = TaskGraphPlanner(max_retries=2)
    # Even on extreme inputs, planner safely returns a valid graph via deterministic fallback
    graph = planner.plan("!@#$%^&*()_+ complex ambiguous text")
    assert graph is not None
    assert len(graph.tasks) >= 1
    TaskGraphValidator.validate(graph)


# ==============================================================================
# Test X: Final result aggregation
# ==============================================================================
def test_x_final_result_aggregation():
    graph = TaskGraphContract(
        graph_id="g_agg",
        goal_id="g_agg",
        tasks=[
            TaskNode(task_id="t_s", goal_id="g_agg", workflow_type=WorkflowType.SPOTIFY, operation="play", inputs={"query": "music"}),
            TaskNode(task_id="t_w", goal_id="g_agg", workflow_type=WorkflowType.WEATHER, operation="weather_query", inputs={"location": "Bangalore"}),
        ]
    )
    raw_results = {
        "t_s": {"status": "COMPLETED", "result": {"summary": "Spotify playing music"}},
        "t_w": {"status": "COMPLETED", "result": {"summary": "Bangalore is 27°C"}},
    }
    agg = TaskResultAggregator().aggregate(graph, raw_results)
    assert agg["status"] == "COMPLETED"
    assert "playing" in agg["response_text"].lower()
    assert "Bangalore" in agg["response_text"]


# ==============================================================================
# Test Y: Artifact propagation
# ==============================================================================
def test_y_artifact_propagation():
    art = TaskArtifact(
        artifact_id="art_01",
        task_id="t_art",
        goal_id="g_art",
        artifact_type="screenshot",
        name="desktop_state",
        data={"path": "/tmp/screen.png"},
    )
    res = TaskResult(
        task_id="t_art",
        goal_id="g_art",
        status=TaskStatus.COMPLETED,
        artifacts=[art],
    )
    assert len(res.artifacts) == 1
    assert res.artifacts[0].name == "desktop_state"
    assert res.artifacts[0].data["path"] == "/tmp/screen.png"


# ==============================================================================
# Test Z: Permission/confirmation boundary
# ==============================================================================
def test_z_permission_confirmation_boundary():
    from contracts.schemas import PermissionLevel
    from execution.tools.registry import get_tool_registry
    registry = get_tool_registry()
    whatsapp_tool = registry.get("whatsapp.send_message")
    assert whatsapp_tool is not None
    assert whatsapp_tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED

    weather_tool = registry.get("weather.query")
    assert weather_tool is not None
    assert weather_tool.permission_level == PermissionLevel.READ_ONLY
