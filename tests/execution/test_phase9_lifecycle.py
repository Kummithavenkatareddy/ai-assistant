"""Gate B: actual ingress -> Orchestrator -> real scheduler -> parent callback."""
import time
from unittest.mock import MagicMock
import pytest
from contracts.action_result import ActionResult
from contracts.schemas import PermissionLevel
from contracts.schemas import ToolSchema, ToolParameter
from execution.tools.base import BaseTool
from contracts.agents.verification import VerificationReport
from execution.tools.registry import ToolRegistry
from orchestration.orchestrator import Orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from persistence.task_state_store import TaskStateStore
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from interaction.input_pipeline import UnifiedInputPipeline


class SyntheticTool(BaseTool):
    def __init__(self):
        super().__init__('synthetic', 'Lifecycle fixture', ToolSchema(
            name='synthetic', description='test',
            parameters={'outcome': ToolParameter('outcome', 'string')}))

    def _do_execute(self, params, context=None, cancellation_token=None):
        raise AssertionError('Fixture must use its instrumented calling layer')


@pytest.fixture
def lifecycle(tmp_path, monkeypatch):
    store = TaskStateStore(str(tmp_path / 'lifecycle.db'))
    monkeypatch.setattr(TaskStateStore, '_instance', store)
    layer = MagicMock()
    layer.registry = ToolRegistry()
    layer.registry.register(SyntheticTool())
    layer.resolve_tool_and_operation.return_value = (MagicMock(permission_level=PermissionLevel.SAFE_WRITE), None, None, None, None)
    scheduler = DeterministicScheduler(tool_calling_layer=layer)
    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)
    monkeypatch.setattr('orchestration.orchestrator.get_orchestrator', lambda: orchestrator)
    yield store, scheduler, orchestrator, layer
    scheduler.shutdown()


@pytest.mark.parametrize('outcomes,expected', [
    (['verified'], 'COMPLETED'), (['verified', 'verified'], 'COMPLETED'),
    (['verified', 'failed'], 'PARTIALLY_COMPLETED'), (['failed'], 'FAILED'),
    (['verification_failed'], 'FAILED'), (['inconclusive'], 'WAITING_FOR_USER'),
    (['unknown'], 'OUTCOME_UNKNOWN'),
])
def test_parent_outcome_through_production_ingress(lifecycle, monkeypatch, outcomes, expected):
    store, scheduler, orchestrator, layer = lifecycle
    def plan(*args, **kwargs):
        graph = TaskGraph(graph_id='proposal')
        for i, outcome in enumerate(outcomes):
            graph.add_task(Task(task_id=f's{i}', goal=outcome, tool_name='synthetic',
                                tool_arguments={'outcome': outcome}, retry_policy={'max_retries': 0}))
        return graph
    monkeypatch.setattr(orchestrator, 'plan_task_graph', plan)
    def execute(request, **kwargs):
        outcome = request.arguments['outcome']
        result = ActionResult(success=outcome not in ('failed', 'unknown'), output=outcome)
        if outcome == 'unknown':
            result['execution_status'] = 'OUTCOME_UNKNOWN'
        return result
    def verify(request, **kwargs):
        outcome = request.metadata['parameters']['outcome']
        verdict = {'verified': 'VERIFIED', 'verification_failed': 'FAILED',
                   'unknown': 'OUTCOME_UNKNOWN'}.get(outcome, 'INCONCLUSIVE')
        return VerificationReport(task_id=request.task_id, step_id=request.step_id,
            attempt_id=request.attempt_id, plan_id=request.plan_id, outcome=verdict,
            postconditions_satisfied=verdict == 'VERIFIED', evidence_sufficiency=verdict == 'VERIFIED')
    layer.execute_call.side_effect = execute
    monkeypatch.setattr(scheduler.verifier_agent, 'verify', verify)
    UnifiedInputPipeline().submit('TEXT', 'Open Calculator', {'request_id': 'parent-test'})
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        tasks = store.list_canonical_tasks()
        if tasks and tasks[0].status not in ('PLANNING', 'RUNNING', 'VERIFYING') and any(event['event_type'] == 'PARENT_FINALIZED'
                         for event in store.get_task_events(tasks[0].task_id)):
            break
        time.sleep(.01)
    assert len(tasks) == 1
    parent = tasks[0]
    assert parent.status == expected
    plan_data = store.get_latest_task_plan(parent.task_id)['plan_data']
    assert all(step['parent_task_id'] == parent.task_id for step in plan_data['tasks'])
    events = store.get_task_events(parent.task_id)
    assert len([event for event in events if event['event_type'] == 'STEP_RESULT']) == len(outcomes)
    assert len([event for event in events if event['event_type'] == 'PARENT_FINALIZED']) == 1
    from contracts.agents.orchestration import OrchestrationRequest
    admission = next(event['payload'] for event in events if event['event_type'] == 'REQUEST_ACCEPTED')
    graph_id = store.get_latest_task_plan(parent.task_id)['plan_id']
    version = parent.task_version
    orchestrator._finalize_parent(OrchestrationRequest.from_dict(admission),
        scheduler._graphs[graph_id], scheduler._graph_results[graph_id])
    assert store.get_canonical_task(parent.task_id).task_version == version
    assert store.get_canonical_task(parent.task_id).status == expected
    assert sum(event['event_type'] == 'PARENT_FINALIZED'
               for event in store.get_task_events(parent.task_id)) == 1
