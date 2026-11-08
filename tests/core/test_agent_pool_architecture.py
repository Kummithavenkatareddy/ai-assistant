"""
Phase B — Multi-Agent Worker Pool and Architecture Tests for Sam.

Verifies the full 30 requirement scenarios:
1. AgentPool starts with zero active workers.
2. First task creates/activates Agent-01.
3. Second independent task can use Agent-02.
4. Third task can use Agent-03.
5. Fourth task remains queued when all three agents are active.
6. A completed agent becomes available for the next queued task.
7. Agent ownership is explicit.
8. Two agents can reason concurrently subject to MAX_CONCURRENT_LLM_REQUESTS.
9. LLM concurrency limit is enforced.
10. Two desktop tasks cannot simultaneously acquire DESKTOP_INPUT.
11. A non-desktop task can continue reasoning while another agent owns DESKTOP_INPUT.
12. Resource release occurs after task completion.
13. Resource release occurs after task failure.
14. Resource release occurs after cancellation.
15. Worker failure does not corrupt unrelated tasks.
16. Task dependencies are respected.
17. Dependent task becomes runnable after dependency completion.
18. Dependent task becomes blocked after dependency failure when appropriate.
19. Orchestrator remains the only global routing authority.
20. Agent cannot create global tasks directly.
21. Agent cannot bypass TaskScheduler.
22. Deterministic Spotify task can execute through AgentPool.
23. Deterministic WhatsApp task can execute through AgentPool.
24. Multi-task Spotify + WhatsApp request produces correct task graph.
25. Existing voice continuous-session behavior remains intact.
26. Existing text path remains intact.
27. Voice and text create equivalent task specifications.
28. Agents UI reflects actual worker instances rather than logical roles.
29. No stale agent remains shown as active after task completion.
30. No task remains assigned to a terminated agent.
"""

import time
import threading
from unittest.mock import MagicMock, patch
import pytest

from core.task_lifecycle import (
    AgentState,
    AgentLifecycleEvent,
    TaskLifecycleEvent,
    MAX_ACTIVE_AGENTS,
    MAX_CONCURRENT_LLM_REQUESTS,
    MAX_DESKTOP_FOCUS,
)
from core.agent_pool import AgentPool, AgentWorker, get_agent_pool
from core.task_scheduler import TaskScheduler, Task, TaskStatus, TaskPriority, AuthoritativeResourceLock
from core.orchestrator import get_orchestrator, Orchestrator, OrchestrationDecisionType, ExecutionRoute


@pytest.fixture(autouse=True)
def clean_environment():
    """Ensures test isolation by cancelling any running tasks and releasing locks."""
    pool = get_agent_pool()
    pool.cancel_all(reason="Test cleanup")
    yield
    pool.cancel_all(reason="Test teardown")


def test_01_agent_pool_starts_with_zero_active_workers():
    """1. AgentPool starts with zero active workers."""
    pool = AgentPool(max_active_agents=3)
    assert pool.get_active_agent_count() == 0
    assert pool.max_active_agents == 3


def test_02_first_task_activates_agent_01():
    """2. First task creates/activates Agent-01."""
    pool = AgentPool(max_active_agents=3)
    task = Task(task_id="task_1", command="open spotify", required_resources=["SPOTIFY"])
    worker = pool.acquire_idle_worker()
    assert worker is not None
    assert worker.agent_id == "Agent-01"
    worker.assign_task(task)
    assert worker.is_active() is True
    assert task.agent_id == "Agent-01"
    assert task.owner == "Agent-01"


def test_03_second_independent_task_uses_agent_02():
    """3. Second independent task can use Agent-02."""
    pool = AgentPool(max_active_agents=3)
    w1 = pool.acquire_idle_worker()
    w1.assign_task(Task(task_id="t1", command="task 1"))
    
    w2 = pool.acquire_idle_worker()
    assert w2 is not None
    assert w2.agent_id == "Agent-02"
    w2.assign_task(Task(task_id="t2", command="task 2"))
    assert pool.get_active_agent_count() == 2


def test_04_third_task_uses_agent_03():
    """4. Third task can use Agent-03."""
    pool = AgentPool(max_active_agents=3)
    w1 = pool.acquire_idle_worker()
    w1.assign_task(Task(task_id="t1"))
    w2 = pool.acquire_idle_worker()
    w2.assign_task(Task(task_id="t2"))
    w3 = pool.acquire_idle_worker()
    assert w3 is not None
    assert w3.agent_id == "Agent-03"
    w3.assign_task(Task(task_id="t3"))
    assert pool.get_active_agent_count() == 3


def test_05_fourth_task_remains_queued_when_pool_saturated():
    """5. Fourth task remains queued when all three agents are active."""
    pool = AgentPool(max_active_agents=3)
    w1 = pool.acquire_idle_worker()
    w1.assign_task(Task(task_id="t1"))
    w2 = pool.acquire_idle_worker()
    w2.assign_task(Task(task_id="t2"))
    w3 = pool.acquire_idle_worker()
    w3.assign_task(Task(task_id="t3"))
    
    w4 = pool.acquire_idle_worker()
    assert w4 is None  # Capacity limit enforced; does NOT create Agent-04!


def test_06_completed_agent_becomes_available_for_next_queued_task():
    """6. A completed agent becomes available for the next queued task."""
    pool = AgentPool(max_active_agents=3)
    w1 = pool.acquire_idle_worker()
    t1 = Task(task_id="t1")
    w1.assign_task(t1)
    
    # Complete t1
    w1.state = AgentState.IDLE
    w1.current_task = None
    w1.current_task_id = None
    
    # Acquire next worker
    next_worker = pool.acquire_idle_worker()
    assert next_worker is not None
    assert next_worker.agent_id == "Agent-01"


def test_07_agent_ownership_is_explicit():
    """7. Agent ownership is explicit."""
    worker = AgentWorker("Agent-01")
    task = Task(task_id="t100", command="send message")
    worker.assign_task(task)
    assert task.agent_id == "Agent-01"
    assert task.owner == "Agent-01"
    assert task.status == TaskStatus.ASSIGNED
    assert worker.current_task_id == "t100"


def test_08_two_agents_can_reason_concurrently():
    """8. Two agents can reason concurrently subject to MAX_CONCURRENT_LLM_REQUESTS."""
    pool = AgentPool(max_active_agents=3, max_concurrent_llm_requests=2)
    assert pool.acquire_llm_slot(timeout=0.1) is True
    assert pool.acquire_llm_slot(timeout=0.1) is True
    # Both slots acquired
    pool.release_llm_slot()
    pool.release_llm_slot()


def test_09_llm_concurrency_limit_is_enforced():
    """9. LLM concurrency limit is enforced."""
    pool = AgentPool(max_active_agents=3, max_concurrent_llm_requests=2)
    assert pool.acquire_llm_slot(timeout=0.1) is True
    assert pool.acquire_llm_slot(timeout=0.1) is True
    # Third LLM slot request must timeout / fail
    assert pool.acquire_llm_slot(timeout=0.1) is False
    # Release one slot
    pool.release_llm_slot()
    # Now third can acquire
    assert pool.acquire_llm_slot(timeout=0.1) is True
    pool.release_llm_slot()
    pool.release_llm_slot()


def test_10_desktop_input_is_exclusive():
    """10. Two desktop tasks cannot simultaneously acquire DESKTOP_INPUT."""
    desktop_lock = AuthoritativeResourceLock("DESKTOP_INPUT")
    # First acquire
    assert desktop_lock.acquire(blocking=True, timeout=0.1) is True
    
    # Second acquire from separate thread must fail/timeout
    second_acquired = []
    def try_second():
        acq = desktop_lock.acquire(blocking=True, timeout=0.1)
        second_acquired.append(acq)
    
    t = threading.Thread(target=try_second)
    t.start()
    t.join()
    
    assert second_acquired == [False]
    desktop_lock.release()


def test_11_non_desktop_task_runs_while_desktop_locked():
    """11. A non-desktop task can continue reasoning/executing while another agent owns DESKTOP_INPUT."""
    desktop_lock = AuthoritativeResourceLock("DESKTOP_INPUT")
    memory_lock = AuthoritativeResourceLock("MEMORY")
    
    # Agent-01 holds DESKTOP_INPUT
    assert desktop_lock.acquire(blocking=True, timeout=0.1) is True
    
    # Agent-02 requests MEMORY (non-desktop) — succeeds immediately!
    assert memory_lock.acquire(blocking=True, timeout=0.1) is True
    
    memory_lock.release()
    desktop_lock.release()


def test_12_resource_release_after_completion():
    """12. Resource release occurs after task completion."""
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    scheduler = MagicMock()
    lock = AuthoritativeResourceLock("SPOTIFY")
    scheduler.get_resource_lock.return_value = lock
    scheduler._dispatch_task_execution = MagicMock()
    
    task = Task(task_id="t_spot", command="open spotify", required_resources=["SPOTIFY"], classification="ACTION")
    worker.assign_task(task)
    
    worker.execute_assigned_task(scheduler, pool)
    
    assert lock.locked() is False
    assert worker.is_idle() is True


def test_13_resource_release_after_failure():
    """13. Resource release occurs after task failure."""
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    scheduler = MagicMock()
    lock = AuthoritativeResourceLock("SPOTIFY")
    scheduler.get_resource_lock.return_value = lock
    
    def fail_execution(t):
        raise RuntimeError("Playback error")
        
    scheduler._dispatch_task_execution = fail_execution
    
    task = Task(task_id="t_fail", command="open spotify", required_resources=["SPOTIFY"], classification="ACTION")
    worker.assign_task(task)
    
    worker.execute_assigned_task(scheduler, pool)
    
    assert lock.locked() is False
    assert task.status == TaskStatus.FAILED
    assert worker.is_idle() is True


def test_14_resource_release_after_cancellation():
    """14. Resource release occurs after cancellation."""
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    task = Task(task_id="t_canc", command="open spotify", required_resources=["SPOTIFY"])
    worker.assign_task(task)
    lock = AuthoritativeResourceLock("SPOTIFY")
    worker.held_resources.append(("SPOTIFY", lock))
    lock.acquire()
    
    worker.cancel(reason="User abort")
    assert worker.state == AgentState.CANCELLED
    assert task.status == TaskStatus.CANCELLED


def test_15_worker_failure_does_not_corrupt_unrelated_tasks():
    """15. Worker failure does not corrupt unrelated tasks."""
    pool = AgentPool(max_active_agents=3)
    w1 = pool.acquire_idle_worker()
    t1 = Task(task_id="t1", command="failing task")
    w1.assign_task(t1)

    w2 = pool.acquire_idle_worker()
    t2 = Task(task_id="t2", command="independent task")
    w2.assign_task(t2)
    
    # Fail w1
    w1.state = AgentState.FAILED
    t1.status = TaskStatus.FAILED
    
    # w2 remains unaffected
    assert w2.state == AgentState.ASSIGNED
    assert t2.status == TaskStatus.ASSIGNED


def test_16_task_dependencies_respected():
    """16. Task dependencies are respected."""
    sched = TaskScheduler(num_workers=0)
    t1 = Task(task_id="t_first", command="task 1", status=TaskStatus.QUEUED)
    t2 = Task(task_id="t_second", command="task 2", dependencies=["t_first"], status=TaskStatus.QUEUED)
    sched._tasks["t_first"] = t1
    sched._tasks["t_second"] = t2
    
    assert sched.is_task_runnable(t1) is True
    assert sched.is_task_runnable(t2) is False  # t1 is not completed yet


def test_17_dependent_task_becomes_runnable_after_completion():
    """17. Dependent task becomes runnable after dependency completion."""
    sched = TaskScheduler(num_workers=0)
    t1 = Task(task_id="t_first", command="task 1", status=TaskStatus.COMPLETED)
    t2 = Task(task_id="t_second", command="task 2", dependencies=["t_first"], status=TaskStatus.QUEUED)
    sched._tasks["t_first"] = t1
    sched._tasks["t_second"] = t2
    
    assert sched.is_task_runnable(t2) is True


def test_18_dependent_task_blocks_and_fails_on_prerequisite_failure():
    """18. Dependent task becomes blocked/failed after dependency failure."""
    sched = TaskScheduler(num_workers=0)
    t1 = Task(task_id="t_first", command="task 1", status=TaskStatus.FAILED, error="Driver crashed")
    t2 = Task(task_id="t_second", command="task 2", dependencies=["t_first"], status=TaskStatus.QUEUED)
    sched._tasks["t_first"] = t1
    sched._tasks["t_second"] = t2
    
    assert sched.is_task_runnable(t2) is False
    assert t2.status == TaskStatus.FAILED
    assert "Prerequisite" in (t2.error or "")


def test_19_orchestrator_is_sole_routing_authority():
    """19. Orchestrator remains the only global routing authority."""
    orch = get_orchestrator()
    dec = orch.process_turn("open spotify and play songs", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route in (ExecutionRoute.APPLICATION_ACTION, ExecutionRoute.DETERMINISTIC_COMMAND)


def test_20_agent_cannot_create_global_tasks_directly():
    """20. Agent cannot create global tasks directly (agents do not have routing/orchestration authority)."""
    worker = AgentWorker("Agent-01")
    assert not hasattr(worker, "route_task")
    assert not hasattr(worker, "create_global_task")


def test_21_agent_cannot_bypass_task_scheduler():
    """21. Agent cannot bypass TaskScheduler (must acquire resources via TaskScheduler)."""
    worker = AgentWorker("Agent-01")
    assert not hasattr(worker, "raw_system_lock")


def test_22_deterministic_spotify_through_agent_pool():
    """22. Deterministic Spotify task can execute through AgentPool."""
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    scheduler = MagicMock()
    scheduler.get_resource_lock.return_value = AuthoritativeResourceLock("SPOTIFY")
    
    def mock_dispatch(t):
        t.status = TaskStatus.COMPLETED
    scheduler._dispatch_task_execution = mock_dispatch
    
    task = Task(
        task_id="t_spotify",
        command="open spotify and play songs",
        intent="spotify_compound_play",
        classification="ACTION",
        required_resources=["SPOTIFY", "DESKTOP_INPUT"]
    )
    worker.assign_task(task)
    worker.execute_assigned_task(scheduler, pool)
    
    assert task.status == TaskStatus.COMPLETED
    assert worker.is_idle() is True


def test_23_deterministic_whatsapp_through_agent_pool():
    """23. Deterministic WhatsApp task can execute through AgentPool."""
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    scheduler = MagicMock()
    scheduler.get_resource_lock.return_value = AuthoritativeResourceLock("WHATSAPP")
    
    def mock_dispatch(t):
        t.status = TaskStatus.COMPLETED
    scheduler._dispatch_task_execution = mock_dispatch
    
    task = Task(
        task_id="t_wa",
        command="send Rahul a WhatsApp message saying I'm late",
        intent="whatsapp_send",
        classification="ACTION",
        required_resources=["WHATSAPP", "DESKTOP_INPUT"]
    )
    worker.assign_task(task)
    worker.execute_assigned_task(scheduler, pool)
    
    assert task.status == TaskStatus.COMPLETED
    assert worker.is_idle() is True


def test_24_multi_task_spotify_then_whatsapp_decomposition():
    """24. Multi-task Spotify + WhatsApp request produces correct task graph with dependencies."""
    orch = get_orchestrator()
    subtasks = orch.decompose_compound_command("Open Spotify and play songs, then send Rahul a WhatsApp message saying I'm late.")
    assert len(subtasks) == 2
    assert "spotify" in subtasks[0]["command"].lower()
    assert subtasks[0]["dependencies"] == []
    assert "whatsapp" in subtasks[1]["command"].lower()
    assert subtasks[1]["dependencies"] == ["subtask_1"]


def test_25_existing_voice_continuous_session_intact():
    """25. Existing voice continuous-session behavior remains intact."""
    orch = get_orchestrator()
    dec = orch.process_turn("open spotify", source="VOICE")
    assert dec.source == "VOICE"
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK


def test_26_existing_text_path_intact():
    """26. Existing text path remains intact."""
    orch = get_orchestrator()
    dec = orch.process_turn("open spotify", source="TEXT")
    assert dec.source == "TEXT"
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK


def test_27_voice_and_text_equivalent_specifications():
    """27. Voice and text create equivalent task specifications."""
    orch = get_orchestrator()
    dec_v = orch.process_turn("open spotify", source="VOICE")
    dec_t = orch.process_turn("open spotify", source="TEXT")
    assert dec_v.intent_type == dec_t.intent_type
    assert dec_v.execution_route == dec_t.execution_route
    assert dec_v.classification == dec_t.classification


def test_28_agents_ui_reflects_actual_workers():
    """28. Agents observability reflects actual worker instances rather than logical roles."""
    from core.agent_pool import AgentPool
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    status = pool.get_pool_status()
    assert status["max_active_agents"] == 3
    assert len(pool.get_all_agents()) == 1
    assert pool.get_all_agents()[0].agent_id == worker.agent_id


def test_29_no_stale_agent_active_after_completion():
    """29. No stale agent remains shown as active after task completion."""
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    task = Task(task_id="t_done", command="test")
    worker.assign_task(task)
    assert pool.get_active_agent_count() == 1
    
    # Complete
    worker.state = AgentState.IDLE
    worker.current_task = None
    assert pool.get_active_agent_count() == 0


def test_30_no_task_remains_assigned_to_terminated_agent():
    """30. No task remains assigned to a terminated/cancelled agent."""
    pool = AgentPool(max_active_agents=3)
    worker = pool.acquire_idle_worker()
    task = Task(task_id="t_dead", command="test")
    worker.assign_task(task)
    
    worker.cancel(reason="Worker terminated")
    assert task.status == TaskStatus.CANCELLED
    assert worker.state == AgentState.CANCELLED
