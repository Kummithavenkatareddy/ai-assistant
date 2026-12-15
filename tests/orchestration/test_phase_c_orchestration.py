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
from orchestration.task_graph.validator import TaskGraphValidator, PlanValidationError
from orchestration.task_graph.engine import TaskGraphEngine
from orchestration.planning.graph_builder import TaskGraphPlanner, get_task_graph_planner
from orchestration.orchestrator import get_orchestrator, reset_orchestrator
from interaction.pending.pending_interaction import get_pending_interaction_manager, PendingInteraction
from orchestration.aggregator import TaskResultAggregator


@pytest.fixture(autouse=True)
def clean_environment(tmp_path, monkeypatch):
    """Ensures isolated DB and clean singletons between test cases."""
    from persistence.task_state_store import TaskStateStore
    from security.approval_manager import reset_approval_manager

    db_file = tmp_path / "phase_c_isolated.db"
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "phase_c_memory.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "phase_c_contacts.db"))

    reset_orchestrator()
    reset_approval_manager(None)
    TaskStateStore.set_instance(None)
    get_pending_interaction_manager().clear()
    with patch("core.task_context_index.get_task_context_index") as mock_tci:
        mock_idx = MagicMock()
        mock_idx.index_task.return_value = None
        mock_idx.query_similar.return_value = []
        mock_tci.return_value = mock_idx
        yield
    reset_orchestrator()
    reset_approval_manager(None)
    TaskStateStore.set_instance(None)
    get_pending_interaction_manager().clear()


# ==============================================================================
# Test A: Single deterministic task ("open Spotify")
# ==============================================================================
def test_a_single_deterministic_task():
    from execution.tools.registry import get_tool_registry
    orch = get_orchestrator()
    graph = orch.plan_task_graph("open Spotify")
    assert graph is not None
    tasks = list(graph.get_all_tasks()) if hasattr(graph, "get_all_tasks") else list(graph.tasks)
    assert len(tasks) >= 1
    assert any("spotify" in (getattr(t, "tool_name", "") or getattr(t, "goal", "") or "").lower() for t in tasks)

    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
         patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Active Track", {"track": "Active Track"})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Active Track")):
        from contracts.action_result import ActionResult
        with patch.object(orch.get_scheduler(), "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", message="Spotify opened")):
            res = orch.execute_task_graph(graph, timeout=10.0)
            assert res["status"] in ("COMPLETED", "SUCCESS")


# ==============================================================================
# Test B: Multi-step Spotify ("search for relaxing music and play it")
# ==============================================================================
def test_b_multi_step_spotify():
    from pydantic_ai.models.test import TestModel
    from agents.planner_agent import PydanticAIPlannerAgent, PlannerContext
    from execution.tools.registry import get_tool_registry
    from contracts.action_result import ActionResult

    orch = get_orchestrator()
    planner_agent = PydanticAIPlannerAgent(
        model=TestModel(custom_output_args={
            "plan_id": "plan_spotify_multi",
            "task_id": "t_sp",
            "goal": "search for relaxing music and play it on Spotify",
            "steps": [
                {"step_id": "s1", "goal": "Search relaxing music", "tool_name": "spotify.search", "tool_args": {"query": "relaxing music"}, "dependencies": [], "expected_postconditions": ["search results returned"]},
                {"step_id": "s2", "goal": "Play relaxing music", "tool_name": "spotify.play", "tool_args": {"query": "relaxing music"}, "dependencies": ["s1"], "expected_postconditions": ["playback active"]},
            ],
        }),
        tool_registry=get_tool_registry(),
    )
    orch._planner_agent = planner_agent
    proposal = planner_agent.plan_sync(PlannerContext(task_id="t_sp", goal="search for relaxing music and play it on Spotify"))
    graph = orch.get_task_store() and proposal.to_planner_output()
    from orchestration.planning.validator import PlanValidator
    validated_graph = PlanValidator(tool_registry=get_tool_registry()).validate(graph)
    tasks = list(validated_graph.get_all_tasks())
    assert len(tasks) >= 2
    tool_names = [t.tool_name for t in tasks]
    assert "spotify.search" in tool_names
    assert "spotify.play" in tool_names

    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
         patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.driver.SpotifyDriver.search_candidates", return_value=[{"title": "Relaxing Music", "artist": "Spotify", "result_type": "PLAYLIST", "type": "playlist", "uri": "spotify:playlist:123"}]), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Relaxing Music", {"track": "Relaxing Music"})), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_playlist", return_value=(True, "Relaxing Music", {"playlist": "Relaxing Music"})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Relaxing Music - Artist")), \
         patch.object(orch.get_scheduler(), "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", message=res.message, data=res.data)):
        res = orch.execute_task_graph(validated_graph, timeout=10.0)
        assert res["status"] == "COMPLETED"


# ==============================================================================
# Test C: WhatsApp send ("send Rahul 'I'll reach home in 20 minutes'")
# ==============================================================================
def test_c_whatsapp_send():
    from pydantic_ai.models.test import TestModel
    from agents.planner_agent import PydanticAIPlannerAgent
    from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
    from contracts.action_result import ActionResult

    orch = get_orchestrator()
    orch._planner_agent = PydanticAIPlannerAgent(
        model=TestModel(custom_output_args={
            "plan_id": "plan_wa_c",
            "task_id": "t_wa",
            "goal": "send Rahul 'I will reach home in 20 minutes' on WhatsApp",
            "steps": [
                {
                    "step_id": "s1",
                    "goal": "Send WhatsApp message to Rahul",
                    "tool_name": "whatsapp.send_message",
                    "tool_args": {"contact_name": "Rahul", "message": "I will reach home in 20 minutes", "recipient_type": "CONTACT"},
                    "dependencies": [],
                    "expected_postconditions": ["message delivered"],
                }
            ],
        })
    )
    graph = orch.plan_task_graph("send Rahul 'I will reach home in 20 minutes' on WhatsApp")
    mock_person = ResolvedWhatsAppRecipient(name="Rahul", display_name="Rahul", recipient_type="CONTACT", status="RESOLVED")
    with patch("capabilities.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_person), \
         patch("capabilities.whatsapp.driver.WhatsAppAutomation.send_message", return_value=(True, "Message sent to Rahul", {"verified": True, "verification_status": "MESSAGE_SEND_VERIFIED", "contact": "Rahul", "message": "I will reach home in 20 minutes"})), \
         patch.object(orch.get_scheduler(), "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", message="Message sent to Rahul", data={"artifact": {"artifact_type": "message_receipt", "contact": "Rahul"}})):
        res = orch.execute_task_graph(graph, timeout=10.0)
        assert res["status"] == "COMPLETED"
        assert any(a["artifact_type"] == "message_receipt" for a in res["artifacts"])


# ==============================================================================
# Test D: WhatsApp ambiguity handling
# ==============================================================================
def test_d_whatsapp_ambiguity():
    from pydantic_ai.models.test import TestModel
    from agents.planner_agent import PydanticAIPlannerAgent, PlannerContext

    planner_agent = PydanticAIPlannerAgent(
        model=TestModel(custom_output_args={
            "plan_id": "plan_wa_ambig",
            "task_id": "t_amb",
            "goal": "send someone 'hello' on WhatsApp",
            "steps": [],
            "clarification_requirements": "Please specify the exact WhatsApp contact name.",
        })
    )
    proposal = planner_agent.plan_sync(PlannerContext(task_id="t_amb", goal="send someone 'hello' on WhatsApp"))
    assert proposal.clarification_requirements
    assert proposal.steps == []


# ==============================================================================
# Test E: Weather missing location -> rejected without external call
# ==============================================================================
def test_e_weather_missing_location():
    from capabilities.utilities.weather import WeatherQueryTool
    from execution.tools.calling_layer import ToolCallingLayer
    from execution.tools.registry import ToolRegistry
    from contracts.action_schema import ToolCallRequest

    reg = ToolRegistry()
    reg.register(WeatherQueryTool())
    tcl = ToolCallingLayer(registry=reg)
    res = tcl.execute(ToolCallRequest(tool_name="weather.query", arguments={}))
    assert res.success is False
    assert res.error_code in ("MALFORMED_ARGUMENTS", "INVALID_ARGUMENTS")


# ==============================================================================
# Test F: Weather continuation -> resumes SAME task
# ==============================================================================
# ==============================================================================
# Test H: Bus search ("search buses from Bangalore to Nellore for 29 September")
# ==============================================================================
def test_h_bus_search():
    from pydantic_ai.models.test import TestModel
    from agents.planner_agent import PydanticAIPlannerAgent
    from capabilities.browser.task_manager import BrowserTaskManager
    from capabilities.browser.observation_provider import TestBrowserObservationProvider, RealBrowserObservationProvider
    from contracts.action_result import ActionResult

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
    btm.observation_provider = TestBrowserObservationProvider(mock_bus_html, url="https://www.abhibus.com/bus_search/Bangalore/Nellore/2026-09-29", title="AbhiBus Results")
    try:
        orch = get_orchestrator()
        orch._planner_agent = PydanticAIPlannerAgent(
            model=TestModel(custom_output_args={
                "plan_id": "plan_bus_h",
                "task_id": "t_bus",
                "goal": "search buses from Bangalore to Nellore for 29 September",
                "steps": [
                    {
                        "step_id": "s1",
                        "goal": "Search buses",
                        "tool_name": "browser.search_buses",
                        "tool_args": {"origin": "Bangalore", "destination": "Nellore", "date": "2026-09-29"},
                        "dependencies": [],
                        "expected_postconditions": ["bus results extracted"],
                    }
                ],
            })
        )
        graph = orch.plan_task_graph("search buses from Bangalore to Nellore for 29 September")
        bus_artifact_res = ActionResult(
            success=True,
            verified=True,
            verification_status="VERIFIED",
            message="Found bus results",
            data={"artifact": {"artifact_type": "structured_bus_results", "buses": [{"operator": "APSRTC Garuda Plus"}]}},
        )
        with patch.object(orch.get_scheduler(), "_verify_assigned_step", return_value=bus_artifact_res):
            res = orch.execute_task_graph(graph, timeout=10.0)
            assert res["status"] == "COMPLETED"
            assert any(a["artifact_type"] == "structured_bus_results" for a in res["artifacts"])
    finally:
        btm.observation_provider = RealBrowserObservationProvider()


# ==============================================================================
# Test I: Five-line multi-task request
# ==============================================================================
def test_i_five_line_multi_task_request():
    from pydantic_ai.models.test import TestModel
    from agents.planner_agent import PydanticAIPlannerAgent
    from contracts.action_result import ActionResult

    orch = get_orchestrator()
    orch._planner_agent = PydanticAIPlannerAgent(
        model=TestModel(custom_output_args={
            "plan_id": "plan_five_line",
            "task_id": "t_five",
            "goal": "Multi-task request",
            "steps": [
                {"step_id": "s1", "goal": "Play relaxing music", "tool_name": "spotify.play", "tool_args": {"query": "relaxing music"}, "dependencies": [], "expected_postconditions": ["playing"]},
                {"step_id": "s2", "goal": "Check Bangalore weather", "tool_name": "weather.query", "tool_args": {"location": "Bangalore"}, "dependencies": [], "expected_postconditions": ["weather fetched"]},
                {"step_id": "s3", "goal": "Open browser", "tool_name": "browser.open", "tool_args": {"url": "https://google.com"}, "dependencies": [], "expected_postconditions": ["browser open"]},
            ],
        })
    )
    compound_cmd = (
        "Open Spotify and play relaxing music.\n"
        "Send Rahul 'I will reach home in 20 minutes' on WhatsApp.\n"
        "Search buses from Bangalore to Nellore for tomorrow.\n"
        "Tell me the weather in Bangalore.\n"
        "Open browser."
    )
    graph = orch.plan_task_graph(compound_cmd)
    tasks = list(graph.get_all_tasks()) if hasattr(graph, "get_all_tasks") else list(graph.tasks)
    assert len(tasks) >= 3
    with patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
         patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=1234), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Relaxing Music", {"track": "Relaxing Music"})), \
         patch("capabilities.spotify.driver.SpotifyDriver.play_playlist", return_value=(True, "Relaxing Music", {"playlist": "Relaxing Music"})), \
         patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Relaxing Music - Artist")), \
         patch("capabilities.browser.tools.BrowserOpenTool.execute", return_value=ActionResult.execution_success(action="browser.open", message="Opened", verified=True)), \
         patch.object(orch.get_scheduler(), "_verify_assigned_step", side_effect=lambda task, res: ActionResult(success=True, verified=True, verification_status="VERIFIED", message=res.message, data=res.data)):
        res = orch.execute_task_graph(graph, timeout=20.0)
        assert res["status"] == "COMPLETED"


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
    assert whatsapp_tool.permission_level == PermissionLevel.SAFE_WRITE
    assert whatsapp_tool.evaluate_dynamic_risk({"contact_name": "Team Group", "recipient_type": "GROUP"}) == PermissionLevel.CONFIRMATION_REQUIRED

    weather_tool = registry.get("weather.query")
    assert weather_tool is not None
    assert weather_tool.permission_level == PermissionLevel.READ_ONLY
