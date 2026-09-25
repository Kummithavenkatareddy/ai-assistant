"""
Unit tests for Sam V2 Task Model and TaskGraph (DAG).
"""

import pytest
from core.task_graph.states import TaskStatus, TaskPriority, is_legal_transition
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.errors import (
    TaskNotFoundError,
    DuplicateTaskError,
    InvalidStateTransitionError,
    CyclicDependencyError,
    InvalidGraphError,
)


def test_task_valid_construction():
    task = Task(
        goal="Search contacts for Alice",
        task_type="action",
        priority=TaskPriority.HIGH,
        required_tools=["whatsapp.search_contacts"],
        required_resources=["whatsapp.session"],
    )
    assert task.task_id.startswith("task_")
    assert task.status == TaskStatus.RECEIVED
    assert task.priority == TaskPriority.HIGH
    assert task.required_tools == ["whatsapp.search_contacts"]
    assert task.required_resources == ["whatsapp.session"]
    assert not task.is_terminal


def test_task_state_transitions():
    task = Task(goal="Send message")
    assert task.status == TaskStatus.RECEIVED

    # RECEIVED -> CLASSIFIED
    task.transition_to(TaskStatus.CLASSIFIED, reason="Intent classified")
    assert task.status == TaskStatus.CLASSIFIED

    # CLASSIFIED -> PLANNING
    task.transition_to(TaskStatus.PLANNING)
    assert task.status == TaskStatus.PLANNING

    # PLANNING -> READY
    task.transition_to(TaskStatus.READY)
    assert task.status == TaskStatus.READY

    # READY -> EXECUTING
    task.transition_to(TaskStatus.EXECUTING)
    assert task.status == TaskStatus.EXECUTING
    assert task.started_at is not None

    # EXECUTING -> VERIFYING
    task.transition_to(TaskStatus.VERIFYING)
    assert task.status == TaskStatus.VERIFYING

    # VERIFYING -> COMPLETED
    task.transition_to(TaskStatus.COMPLETED)
    assert task.status == TaskStatus.COMPLETED
    assert task.is_terminal
    assert task.completed_at is not None


def test_task_invalid_state_transition_fails():
    task = Task(goal="Test transition")
    assert task.status == TaskStatus.RECEIVED

    # RECEIVED -> EXECUTING directly is illegal
    assert not is_legal_transition(TaskStatus.RECEIVED, TaskStatus.EXECUTING)
    with pytest.raises(InvalidStateTransitionError):
        task.transition_to(TaskStatus.EXECUTING)

    # Terminal states cannot transition further
    task.transition_to(TaskStatus.CANCELLED)
    assert task.is_terminal
    with pytest.raises(InvalidStateTransitionError):
        task.transition_to(TaskStatus.READY)


def test_task_priority_queue_ordering():
    t1 = Task(goal="Low priority", priority=TaskPriority.LOW)
    t2 = Task(goal="High priority", priority=TaskPriority.HIGH)
    t3 = Task(goal="Critical priority", priority=TaskPriority.CRITICAL)

    # Higher priority (lower numeric value) comes first in min-heaps
    assert t3 < t2 < t1


def test_task_graph_linear_dependencies():
    graph = TaskGraph(graph_id="g1")
    t1 = Task(task_id="t1", goal="Step 1")
    t2 = Task(task_id="t2", goal="Step 2")
    t3 = Task(task_id="t3", goal="Step 3")

    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_task(t3)

    graph.add_dependency(dependent_id="t2", prerequisite_id="t1")
    graph.add_dependency(dependent_id="t3", prerequisite_id="t2")

    assert graph.validate()
    order = graph.topological_sort()
    assert [t.task_id for t in order] == ["t1", "t2", "t3"]

    # Initial ready tasks should only be t1
    ready = graph.get_ready_tasks()
    assert [t.task_id for t in ready] == ["t1"]

    # Mark t1 completed
    t1.transition_to(TaskStatus.COMPLETED, force=True)
    ready = graph.get_ready_tasks()
    assert [t.task_id for t in ready] == ["t2"]


def test_task_graph_branch_and_merge():
    r"""
          A
         / \
        B   C
         \ /
          D
    """
    graph = TaskGraph()
    tA = Task(task_id="A", goal="Root")
    tB = Task(task_id="B", goal="Branch B")
    tC = Task(task_id="C", goal="Branch C")
    tD = Task(task_id="D", goal="Merge D")

    for t in [tA, tB, tC, tD]:
        graph.add_task(t)

    graph.add_dependency("B", "A")
    graph.add_dependency("C", "A")
    graph.add_dependency("D", "B")
    graph.add_dependency("D", "C")

    assert graph.validate()

    # Step 1: A is ready
    assert [t.task_id for t in graph.get_ready_tasks()] == ["A"]

    # Complete A -> B and C are ready concurrently
    tA.transition_to(TaskStatus.COMPLETED, force=True)
    ready_ids = {t.task_id for t in graph.get_ready_tasks()}
    assert ready_ids == {"B", "C"}

    # Complete B -> D is NOT ready yet because C is still pending
    tB.transition_to(TaskStatus.COMPLETED, force=True)
    assert [t.task_id for t in graph.get_ready_tasks()] == ["C"]

    # Complete C -> D becomes ready
    tC.transition_to(TaskStatus.COMPLETED, force=True)
    assert [t.task_id for t in graph.get_ready_tasks()] == ["D"]

    # Complete D -> All tasks completed
    tD.transition_to(TaskStatus.COMPLETED, force=True)
    assert graph.is_completed()
    assert not graph.has_failures()


def test_task_graph_cycle_detection():
    graph = TaskGraph()
    t1 = Task(task_id="1", goal="Task 1")
    t2 = Task(task_id="2", goal="Task 2")
    t3 = Task(task_id="3", goal="Task 3")

    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_task(t3)

    graph.add_dependency("2", "1")
    graph.add_dependency("3", "2")

    # Adding cycle: 1 depends on 3
    with pytest.raises(CyclicDependencyError):
        graph.add_dependency("1", "3")


def test_task_graph_duplicate_and_missing_task_errors():
    graph = TaskGraph()
    t1 = Task(task_id="t1", goal="Task 1")
    graph.add_task(t1)

    # Duplicate task ID
    with pytest.raises(DuplicateTaskError):
        graph.add_task(Task(task_id="t1", goal="Duplicate"))

    # Dependency with non-existent task
    with pytest.raises(TaskNotFoundError):
        graph.add_dependency("t1", "non_existent")


def test_task_graph_independent_tasks():
    graph = TaskGraph()
    t1 = Task(task_id="indep1", goal="Independent 1")
    t2 = Task(task_id="indep2", goal="Independent 2")
    graph.add_task(t1)
    graph.add_task(t2)

    assert {t.task_id for t in graph.get_independent_tasks()} == {"indep1", "indep2"}
    ready_ids = {t.task_id for t in graph.get_ready_tasks()}
    assert ready_ids == {"indep1", "indep2"}
