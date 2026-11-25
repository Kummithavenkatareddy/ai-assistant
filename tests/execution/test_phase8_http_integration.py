"""HTTP ingress through actual MainAgent and UnifiedInputPipeline chat routing."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from core.task_state_store import TaskStateStore
from core.unified_input_pipeline import UnifiedInputPipeline
from server.app import create_app
from server.auth import verify_token


def test_concurrent_http_chat_avoids_task_pipeline(tmp_path, monkeypatch):
    store = TaskStateStore(str(tmp_path / 'http.db'))
    monkeypatch.setattr(TaskStateStore, '_instance', store)
    legacy_scheduler = MagicMock()
    monkeypatch.setattr('core.unified_input_pipeline.get_task_scheduler', lambda: legacy_scheduler)
    pipeline = UnifiedInputPipeline()
    monkeypatch.setattr('server.router.get_unified_pipeline', lambda: pipeline)
    gateway = MagicMock(return_value={'text': 'Synthetic memory explanation.'})
    monkeypatch.setattr('providers.llm.gateway.generate_chat', gateway)
    monkeypatch.setattr('services.voice.speak.speak', lambda *a, **k: None)
    app = create_app()
    app.dependency_overrides[verify_token] = lambda: None
    # Auth is isolated; request parsing, routing, classification and gateway call are real.
    client = TestClient(app)
    def submit(i):
        return client.post('/api/commands', json={
            'text': 'Explain how operating systems manage memory.', 'source': 'TEXT',
            'metadata': {'session_id': f'session-{i}', 'request_id': f'request-{i}'},
        })
    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            responses = list(pool.map(submit, range(5)))
        assert all(response.status_code == 200 for response in responses)
        assert len({response.json()['request_id'] for response in responses}) == 5
        assert gateway.call_count == 5
        legacy_scheduler.create_task.assert_not_called()
        assert store.get_nonterminal_canonical_tasks() == []
        with store._conn() as conn:
            assert conn.execute('SELECT COUNT(*) FROM canonical_tasks').fetchone()[0] == 0
        assert not pipeline._active_requests
    finally:
        client.close()
