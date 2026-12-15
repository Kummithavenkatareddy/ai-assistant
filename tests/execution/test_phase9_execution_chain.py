"""Gate C: real production ingress and complete control plane; only desktop effect is synthetic."""
import time
from pathlib import Path
from fastapi.testclient import TestClient
from contracts.action_result import ActionResult
from contracts.schemas import PermissionLevel, ToolSchema, ToolParameter
from execution.tools.base import BaseTool
from execution.harness import AgentHarness
from orchestration.orchestrator import Orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from persistence.task_state_store import TaskStateStore
from interaction.input_pipeline import UnifiedInputPipeline
from execution.tools.registry import ToolRegistry
from execution.tools.calling_layer import ToolCallingLayer
from execution.verification.registry import VerificationRegistry
from capabilities.filesystem.verification import FilesystemVerifier
from agents.verifier_agent import VerifierAgent
from server.app import create_app
from server.auth import verify_token


class SyntheticDesktop(BaseTool):
    def __init__(self, root):
        self.root = root
        self.calls = []
        super().__init__(
            'desktop.open_app',
            'Synthetic desktop fixture',
            ToolSchema(
                name='desktop.open_app',
                description='test',
                parameters={'app_name': ToolParameter('app_name', 'string')},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )

    def _do_execute(self, params, context=None, cancellation_token=None):
        name = params['app_name']
        self.calls.append(name)
        path = self.root / (name + '.txt')
        path.write_text('synthetic postcondition', encoding='utf-8')
        return ActionResult(success=True, action=self.name, data={'path': str(path)})


def test_multistep_http_typed_harness_verification_parent(tmp_path, monkeypatch):
    store = TaskStateStore(str(tmp_path / 'integration.db'))
    monkeypatch.setattr(TaskStateStore, '_instance', store)
    registry = ToolRegistry()
    tool = SyntheticDesktop(tmp_path)
    registry.register(tool)
    layer = ToolCallingLayer(registry)
    scheduler = DeterministicScheduler(tool_calling_layer=layer)
    verifiers = VerificationRegistry()
    verifiers.register_verifier('desktop.open_app', FilesystemVerifier())
    scheduler.verifier_agent = VerifierAgent(registry=verifiers)
    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)
    monkeypatch.setattr('orchestration.orchestrator.get_orchestrator', lambda: orchestrator)
    pipeline = UnifiedInputPipeline()
    monkeypatch.setattr('server.router.get_unified_pipeline', lambda: pipeline)
    seen = []
    original = AgentHarness.execute_assigned_step
    def observe(self, request, context, calling_layer, cancellation_token=None):
        seen.append(request)
        return original(self, request, context, calling_layer, cancellation_token)
    monkeypatch.setattr(AgentHarness, 'execute_assigned_step', observe)
    app = create_app()
    app.dependency_overrides[verify_token] = lambda: None
    client = TestClient(app)
    try:
        response = client.post('/api/commands', json={'text': 'Open Calculator then open Notepad',
                                                      'source': 'TEXT', 'metadata': {'request_id': 'integration'}})
        assert response.status_code == 200
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            parents = store.list_canonical_tasks()
            if parents and parents[0].status not in ('PLANNING', 'RUNNING', 'VERIFYING') and any(event['event_type'] == 'PARENT_FINALIZED'
                               for event in store.get_task_events(parents[0].task_id)):
                break
            time.sleep(.02)
        assert parents[0].status == 'COMPLETED'
        assert [name.lower() for name in tool.calls] == ['calculator', 'notepad']
        assert len(seen) == 2
        assert all(request.metadata['parent_task_id'] == parents[0].task_id for request in seen)
        assert len({request.attempt_id for request in seen}) == 2
        assert all((tmp_path / (name + '.txt')).read_text() == 'synthetic postcondition' for name in tool.calls)
        events = store.get_task_events(parents[0].task_id)
        for kind in ('EXECUTION_REPORT', 'VERIFICATION_REPORT', 'STEP_RESULT'):
            assert len([event for event in events if event['event_type'] == kind]) == 2
        assert len([event for event in events if event['event_type'] == 'PARENT_FINALIZED']) == 1
    finally:
        scheduler.shutdown()
        client.close()
