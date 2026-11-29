"""Real scheduler/store boundaries; external adapters are never dispatched."""
from concurrent.futures import ThreadPoolExecutor
import threading
from unittest.mock import MagicMock

import pytest

from orchestration.scheduling.scheduler import DeterministicScheduler
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from persistence.task_state_store import TaskStateStore
from execution.resources.errors import ResourceTimeoutError
from execution.tools.calling_layer import validate_caller_security
from security.approval_manager import SecurityViolationError
from providers.llm.gateway import _sanitize_error_msg
from orchestration.orchestrator import Orchestrator
from contracts.task_state import CanonicalTaskState


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    store = TaskStateStore(str(tmp_path / 'runtime.db'))
    monkeypatch.setattr(TaskStateStore, '_instance', store)
    layer = MagicMock()
    scheduler = DeterministicScheduler(tool_calling_layer=layer, max_workers=2)
    yield store, scheduler, layer
    scheduler.shutdown(wait=True)


def graph(graph_id='graph', task_id='step', resources=None):
    result = TaskGraph(graph_id=graph_id)
    result.add_task(Task(task_id=task_id, tool_name='synthetic',
                         required_resources=resources or [], timeout=1,
                         retry_policy={'max_retries': 0}))
    return result


@pytest.mark.parametrize('claim_result', ['exception', 'rejected'])
def test_claim_failure_never_dispatches_and_terminates(runtime, monkeypatch, claim_result):
    store, scheduler, layer = runtime
    claim = MagicMock(side_effect=RuntimeError('database unavailable')) if claim_result == 'exception' else MagicMock(return_value=None)
    monkeypatch.setattr(store, 'claim_dispatch', claim)
    result = scheduler.execute_graph(graph(), timeout=3)
    assert not result.is_success
    assert 'step' in result.task_results
    layer.execute_call.assert_not_called()
    assert not scheduler._in_flight_tasks


def test_resource_failure_cleans_up_without_unbound_local(runtime, monkeypatch):
    _, scheduler, layer = runtime
    monkeypatch.setattr(scheduler.resource_manager, 'acquire', MagicMock(side_effect=ResourceTimeoutError(['desktop'], 'step', .1)))
    result = scheduler.execute_graph(graph(resources=['desktop']), timeout=3)
    assert not result.is_success
    assert not scheduler._in_flight_tasks
    layer.execute_call.assert_not_called()


def test_concurrent_duplicate_submission_preserves_original_state(runtime, monkeypatch):
    _, scheduler, _ = runtime
    monkeypatch.setattr(scheduler, '_evaluate_and_dispatch', lambda _: None)
    barrier = threading.Barrier(8)
    def submit(_):
        barrier.wait()
        return scheduler.submit_graph(graph())
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(8)))
    assert sum(r.accepted for r in results) == 1
    original_event = scheduler._graph_events['graph']
    assert not scheduler.submit_graph(graph('different')).accepted
    assert scheduler._graph_events['graph'] is original_event
    with pytest.raises(ValueError, match='already'):
        scheduler.execute_graph(graph(), timeout=.1)


def test_independent_store_instances_claim_once(tmp_path):
    stores = [TaskStateStore(str(tmp_path / 'shared.db')) for _ in range(8)]
    barrier = threading.Barrier(8)
    def claim(i):
        barrier.wait()
        return stores[i].claim_dispatch('task', 'step', f'attempt-{i}', f'worker-{i}')
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, range(8)))
    assert sum(r is not None for r in results) == 1
    assert len(stores[0].get_active_claims()) == 1


def test_deep_authorization_flags_fail_closed():
    payload = {'approved': True}
    for _ in range(8):
        payload = {'nested': payload}
    with pytest.raises(SecurityViolationError):
        validate_caller_security(arguments=payload)


@pytest.mark.parametrize('key', ['OPENAI_API_KEY', 'GEMINI_API_KEY', 'OPENROUTER_API_KEY', 'XAI_API_KEY'])
def test_provider_secret_redacted_completely(monkeypatch, key):
    secret = 'synthetic-private-key-123456'
    monkeypatch.setenv(key, secret)
    assert _sanitize_error_msg(f'authentication failed: {secret}') == 'authentication failed: [REDACTED]'


@pytest.mark.parametrize('status', ['INVOKING', 'OUTCOME_UNKNOWN'])
def test_expired_lease_cannot_replay_uncertain_action(runtime, status):
    store, _, _ = runtime
    claim = store.claim_dispatch('task', 'step', 'attempt', 'old', lease_duration=-1)
    assert claim
    store.create_execution_attempt('task', 'synthetic', 'write', 'temporary', 'digest',
                                   attempt_id='attempt', status=status)
    assert store.claim_dispatch('task', 'step', 'new-attempt', 'new') is None
    assert store.get_execution_attempt('attempt')['status'] == status


def test_completed_claim_cannot_dispatch_again(runtime):
    store, _, _ = runtime
    claim = store.claim_dispatch('task', 'step', 'attempt', 'worker')
    assert store.finalize_claim(claim['claim_id'], generation=claim['generation'])
    assert store.claim_dispatch('task', 'step', 'again', 'worker') is None


def test_unknown_cancellation_preserves_state_and_attempt(runtime):
    store, scheduler, _ = runtime
    store.save_canonical_task(CanonicalTaskState(task_id='task', goal='Synthetic', status='RUNNING'))
    store.create_execution_attempt('task', 'synthetic', 'write', 'temporary', 'digest',
                                   attempt_id='attempt', status='OUTCOME_UNKNOWN')
    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)
    assert not orchestrator.cancel_task('task')
    assert store.get_canonical_task('task').status == 'RUNNING'
    assert store.get_execution_attempt('attempt')['status'] == 'OUTCOME_UNKNOWN'


def test_missing_execution_api_is_never_success(runtime, monkeypatch):
    store, _, _ = runtime
    orchestrator = Orchestrator(scheduler=object(), task_store=store)
    monkeypatch.setattr(orchestrator, 'plan_task_graph', lambda **_: graph())
    result = orchestrator.submit_task('Synthetic task', wait_for_completion=True)
    assert result.outcome.value == 'FAILED'
