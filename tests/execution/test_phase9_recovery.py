"""Gate D: terminate a production-flow child, restart through FastAPI lifespan."""
import os
from pathlib import Path
import subprocess
import sys
import time
import json
import pytest

CHILD = r'''
import win32api, win32gui, grpc
import sys, time, runpy, json
from pathlib import Path
from core.task_state_store import TaskStateStore
from core.scheduler.scheduler import DeterministicScheduler
from core.orchestrator import Orchestrator
import core.orchestrator as orchestration
from core.unified_input_pipeline import UnifiedInputPipeline
from execution.tools.registry import ToolRegistry
from execution.tools.calling_layer import ToolCallingLayer
from execution.verification.registry import VerificationRegistry
from execution.verification.filesystem import FilesystemVerifier
from execution.agents.verifier_agent import VerifierAgent
from server.app import create_app
from fastapi.testclient import TestClient
root, mode, stop_at = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
store = TaskStateStore(str(root / 'recovery.db'))
TaskStateStore.set_instance(store)
Synthetic = runpy.run_path('tests/execution/test_phase9_execution_chain.py')['SyntheticDesktop']
class Tool(Synthetic):
    def _do_execute(self, params, context=None, cancellation_token=None):
        with (root / 'calls.txt').open('a') as stream:
            stream.write(params['app_name'] + '\n')
        result = super()._do_execute(params, context, cancellation_token)
        if mode == 'seed' and stop_at == 'ADAPTER_INVOKED': stop()
        return result
registry = ToolRegistry()
registry.register(Tool(root))
scheduler = DeterministicScheduler(tool_calling_layer=ToolCallingLayer(registry))
verifiers = VerificationRegistry()
verifiers.register_verifier('desktop.open_app', FilesystemVerifier())
scheduler.verifier_agent = VerifierAgent(registry=verifiers)
orch = Orchestrator(scheduler=scheduler, task_store=store)
orchestration._orchestrator_instance = orch
def stop():
    (root / 'ready').write_text('ready')
    while True: time.sleep(.1)
if mode == 'seed':
    append = store.persist_lifecycle_event
    def event(task_id, kind, payload):
        result = append(task_id, kind, payload)
        if kind == stop_at: stop()
        return result
    store.persist_lifecycle_event = event
    transition = store.transition_canonical_task
    def change(*args, **kwargs):
        result = transition(*args, **kwargs)
        if stop_at == 'PLANNING' and result[0] and result[1] == 'PLANNING': stop()
        return result
    store.transition_canonical_task = change
    save_plan = store.save_task_plan
    def save(*args, **kwargs):
        result = save_plan(*args, **kwargs)
        if stop_at == 'PLANNED' and result: stop()
        return result
    store.save_task_plan = save
with TestClient(create_app()):
    if mode == 'seed':
        UnifiedInputPipeline().submit('TEXT', 'Open Calculator', {'request_id': 'durable'})
        while True: time.sleep(.1)
    else:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            tasks = store.list_canonical_tasks()
            if tasks and tasks[0].status not in ('PLANNING', 'RUNNING', 'VERIFYING'): break
            time.sleep(.02)
        orch.recover_durable_queue()
        (root / 'result.json').write_text(json.dumps([task.to_dict() for task in store.list_canonical_tasks()]))
'''


@pytest.mark.parametrize('point,expected,calls', [
    ('PLANNING', 'COMPLETED', 1),
    ('PLANNED', 'COMPLETED', 1),
    ('STEP_INVOKING', 'OUTCOME_UNKNOWN', 0),
    ('ADAPTER_INVOKED', 'OUTCOME_UNKNOWN', 1),
    ('EXECUTION_REPORT', 'COMPLETED', 1),
    ('PARENT_FINALIZED', 'COMPLETED', 1),
])
def test_backend_kill_restart_original_identity(tmp_path, point, expected, calls):
    env = dict(os.environ, SAM_DATABASE_PATH=str(tmp_path / 'recovery.db'), SAM_DATA_DIR=str(tmp_path))
    log = (tmp_path / 'child.log').open('w')
    child = subprocess.Popen([sys.executable, '-c', CHILD, str(tmp_path), 'seed', point], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 50
        while not (tmp_path / 'ready').exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        assert (tmp_path / 'ready').exists(), (tmp_path / 'child.log').read_text()
        import sqlite3
        with sqlite3.connect(tmp_path / 'recovery.db') as connection:
            original_id = connection.execute('SELECT task_id FROM canonical_tasks').fetchone()[0]
        child.kill()
        child.wait(timeout=10)
        restart = subprocess.run([sys.executable, '-c', CHILD, str(tmp_path), 'restart', point],
                                  env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=50)
        assert restart.returncode == 0, (tmp_path / 'child.log').read_text()
        tasks = json.loads((tmp_path / 'result.json').read_text())
        assert len(tasks) == 1
        assert tasks[0]['task_id'] == original_id
        assert tasks[0]['status'] == expected, (tmp_path / 'child.log').read_text()
        count = len((tmp_path / 'calls.txt').read_text().splitlines()) if (tmp_path / 'calls.txt').exists() else 0
        assert count == calls
    finally:
        if child.poll() is None: child.kill()
        child.wait(timeout=10)
        log.close()

