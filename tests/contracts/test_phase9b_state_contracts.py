"""
Phase 9B WP2 (GAP-05): Canonical & Graph State Contract Invariant Tests.
"""

from contracts.action_result import ActionResult
from contracts.agents.orchestration import FinalTaskOutcome, FinalTaskResult, OUTCOME_TO_TASK_STATE_MAP
from contracts.task_graph import TaskStatus as ContractTaskStatus, is_legal_transition as contract_legal
from contracts.task_state import (
    CANONICAL_TO_GRAPH_STATUS_MAP,
    CanonicalTaskState,
    GRAPH_TO_CANONICAL_STATUS_MAP,
    TaskStateEnum,
    is_valid_task_transition,
)
from orchestration.task_graph.states import TaskStatus, is_legal_transition
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from persistence.task_state_store import TaskStateStore
from server.task_presentation import task_summary


def test_every_canonical_state_has_explicit_valid_graph_mapping():
    for state in TaskStateEnum:
        mapped = CANONICAL_TO_GRAPH_STATUS_MAP.get(state.value)
        assert mapped is not None, f"Missing graph mapping for {state.value}"
        assert TaskStatus(mapped).value == mapped
        if mapped in ContractTaskStatus.__members__:
            assert ContractTaskStatus(mapped).value == mapped
    assert ContractTaskStatus("PARTIALLY_COMPLETED").value == "PARTIALLY_COMPLETED"
    assert ContractTaskStatus("OUTCOME_UNKNOWN").value == "OUTCOME_UNKNOWN"


def test_outcome_unknown_round_trip_and_never_collapses_to_failed(tmp_path):
    assert CANONICAL_TO_GRAPH_STATUS_MAP[TaskStateEnum.OUTCOME_UNKNOWN.value] == "OUTCOME_UNKNOWN"
    assert GRAPH_TO_CANONICAL_STATUS_MAP["OUTCOME_UNKNOWN"] == TaskStateEnum.OUTCOME_UNKNOWN.value
    assert TaskStatus.OUTCOME_UNKNOWN.is_terminal is False
    assert TaskStatus.OUTCOME_UNKNOWN.is_settled is True
    assert is_legal_transition(TaskStatus.OUTCOME_UNKNOWN, TaskStatus.READY) is False
    assert contract_legal(ContractTaskStatus.OUTCOME_UNKNOWN, ContractTaskStatus.READY) is False

    store = TaskStateStore(str(tmp_path / "wp2_unknown.db"))
    task = CanonicalTaskState(task_id="t_unk", goal="External call", status=TaskStateEnum.RUNNING.value)
    store.save_canonical_task(task)
    ok, _, _ = store.transition_canonical_task("t_unk", to_state=TaskStateEnum.VERIFYING.value)
    assert ok is True
    # Running/Verifying -> OUTCOME_UNKNOWN roundtrip
    task2 = CanonicalTaskState(task_id="t_unk2", goal="External call", status=TaskStateEnum.RUNNING.value)
    store.save_canonical_task(task2)
    ok2, _, updated2 = store.transition_canonical_task("t_unk2", to_state=TaskStateEnum.OUTCOME_UNKNOWN.value)
    assert ok2 is True
    assert updated2.status == "OUTCOME_UNKNOWN"
    reloaded = store.get_canonical_task("t_unk2")
    assert reloaded.status == "OUTCOME_UNKNOWN"


def test_partially_completed_round_trip_and_never_collapses_to_completed(tmp_path):
    assert CANONICAL_TO_GRAPH_STATUS_MAP[TaskStateEnum.PARTIALLY_COMPLETED.value] == "PARTIALLY_COMPLETED"
    assert GRAPH_TO_CANONICAL_STATUS_MAP["PARTIALLY_COMPLETED"] == TaskStateEnum.PARTIALLY_COMPLETED.value
    assert TaskStatus.PARTIALLY_COMPLETED.is_terminal is True
    assert is_valid_task_transition(TaskStateEnum.PARTIALLY_COMPLETED, TaskStateEnum.COMPLETED) is False

    store = TaskStateStore(str(tmp_path / "wp2_partial.db"))
    task = CanonicalTaskState(task_id="t_part", goal="Two-step workflow", status=TaskStateEnum.VERIFYING.value)
    store.save_canonical_task(task)
    ok, _, updated = store.transition_canonical_task("t_part", to_state=TaskStateEnum.PARTIALLY_COMPLETED.value)
    assert ok is True
    assert updated.status == "PARTIALLY_COMPLETED"
    reloaded = store.get_canonical_task("t_part")
    assert reloaded.status == "PARTIALLY_COMPLETED"
    assert reloaded.is_terminal is True


def test_uncertain_step_not_requeued_as_ready_in_task_graph():
    graph = TaskGraph(graph_id="g_uncertain")
    step = Task(task_id="step_1", goal="Webhook", tool_name="webhook.send", status=TaskStatus.EXECUTING)
    graph.add_task(step)
    step.transition_to(TaskStatus.OUTCOME_UNKNOWN, force=True)

    assert graph.get_ready_tasks() == []


def test_api_presentation_preserves_partial_and_unknown_distinction():
    pending = CanonicalTaskState(task_id="p_wait", status=TaskStateEnum.WAITING_FOR_USER.value)
    unknown = CanonicalTaskState(
        task_id="p_unk",
        status=TaskStateEnum.OUTCOME_UNKNOWN.value,
        recovery_state={"final_result": {"outcome": "OUTCOME_UNKNOWN", "completed_steps": ["s1"], "failed_steps": ["s2"]}},
    )
    partial = CanonicalTaskState(
        task_id="p_part",
        status=TaskStateEnum.PARTIALLY_COMPLETED.value,
        recovery_state={"final_result": {"outcome": "PARTIALLY_COMPLETED", "completed_steps": ["s1"], "failed_steps": ["s2"]}},
    )

    s_wait = task_summary(pending)
    s_unk = task_summary(unknown)
    s_part = task_summary(partial)

    assert s_wait.status == "WAITING_FOR_USER" and s_wait.verification_state == "unknown"
    assert s_unk.status == "OUTCOME_UNKNOWN" and s_unk.verification_state == "unknown"
    assert s_part.status == "PARTIALLY_COMPLETED" and s_part.verification_state == "unknown"
    assert OUTCOME_TO_TASK_STATE_MAP[FinalTaskOutcome.PARTIALLY_COMPLETED] == TaskStateEnum.PARTIALLY_COMPLETED
    assert OUTCOME_TO_TASK_STATE_MAP[FinalTaskOutcome.OUTCOME_UNKNOWN] == TaskStateEnum.OUTCOME_UNKNOWN
