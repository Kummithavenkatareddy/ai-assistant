"""Gate A: real HTTP/voice/V2 ingress and canonical durable admission."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock
import pytest
from fastapi.testclient import TestClient
from core.orchestrator import Orchestrator
from core.task_state_store import TaskStateStore
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.unified_input_pipeline import UnifiedInputPipeline
from server.app import create_app
from server.auth import verify_token


@pytest.fixture
def ingress(tmp_path, monkeypatch):
    store = TaskStateStore(str(tmp_path / 'routing.db'))
    monkeypatch.setattr(TaskStateStore, '_instance', store)
    scheduler = MagicMock()
    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)
    def plan(*args, **kwargs):
        graph = TaskGraph(graph_id='graph-' + kwargs['request_id'])
        graph.add_task(Task(task_id='step-' + kwargs['request_id'], goal='Synthetic', tool_name='synthetic'))
        return graph
    monkeypatch.setattr(orchestrator, 'plan_task_graph', plan)
    monkeypatch.setattr('core.orchestrator.get_orchestrator', lambda: orchestrator)
    legacy = MagicMock(side_effect=AssertionError('legacy scheduler admission'))
    monkeypatch.setattr('core.unified_input_pipeline.get_task_scheduler', legacy)
    pipeline = UnifiedInputPipeline()
    monkeypatch.setattr('core.unified_input_pipeline.get_unified_pipeline', lambda: pipeline)
    monkeypatch.setattr('server.router.get_unified_pipeline', lambda: pipeline)
    monkeypatch.setattr('server.ws.get_unified_pipeline', lambda: pipeline)
    monkeypatch.setattr('services.voice.speak.speak', lambda *a, **k: None)
    gateway = MagicMock(return_value={'text': 'Synthetic response'})
    monkeypatch.setattr('providers.llm.gateway.generate_chat', gateway)
    app = create_app()
    app.dependency_overrides[verify_token] = lambda: None
    yield store, scheduler, pipeline, TestClient(app), gateway


@pytest.mark.parametrize('source', ['REST', 'VOICE', 'V2'])
def test_actionable_admission_converges(ingress, source):
    store, scheduler, pipeline, client, _ = ingress
    if source == 'REST':
        response = client.post('/api/commands', json={'text': 'Open Calculator', 'source': 'TEXT'})
        assert response.status_code == 200
    elif source == 'VOICE':
        pipeline.submit('VOICE', 'Open Calculator')
    else:
        from core.integration.production_adapter import V2ProductionAdapter
        adapter = V2ProductionAdapter()
        assert adapter.runtime is None
        adapter.submit_text('Open Calculator')
    tasks = store.get_nonterminal_canonical_tasks()
    assert len(tasks) == 1
    assert store.get_latest_task_plan(tasks[0].task_id)
    scheduler.submit_graph.assert_called_once()


@pytest.mark.parametrize('source', ['REST', 'VOICE'])
def test_chat_bypasses_admission(ingress, source):
    store, scheduler, pipeline, client, gateway = ingress
    if source == 'REST':
        assert client.post('/api/commands', json={'text': 'Explain memory management', 'source': 'TEXT'}).status_code == 200
    else:
        pipeline.submit('VOICE', 'Explain memory management')
    assert store.get_nonterminal_canonical_tasks() == []
    scheduler.submit_graph.assert_not_called()
    gateway.assert_called_once()


def test_duplicates_across_pipeline_instances_are_durable(ingress):
    store, scheduler, _, _, _ = ingress
    def submit(_):
        UnifiedInputPipeline().submit('TEXT', 'Open Calculator', {'request_id': 'same', 'session_id': 'same'})
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(submit, range(4)))
    assert len(store.get_nonterminal_canonical_tasks()) == 1
    scheduler.submit_graph.assert_called_once()
