"""Terminate a real child process after committed attempt state; reopen SQLite.

This proves storage/approval recovery, not the entire desktop backend lifecycle.
Only a synthetic marker inside tmp_path represents an external side effect.
"""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from persistence.task_state_store import TaskStateStore
from security.approval_manager import ApprovalManager
from security.audit_ledger import SecurityAuditLedger


CHILD = '''
import grpc
import sys, time
from pathlib import Path
from persistence.task_state_store import TaskStateStore
db, state, ready, action = sys.argv[1:]
store = TaskStateStore(db)
store.create_execution_attempt(task_id='task', tool_name='synthetic', operation='write',
    canonical_resource_id='test-only', canonical_arg_digest='digest',
    attempt_id='attempt', process_instance_id='terminated-child', status=state)
if action == 'yes':
    Path(ready + '.action').write_text('synthetic action occurred', encoding='utf-8')
Path(ready).write_text('committed', encoding='utf-8')
while True:
    time.sleep(1)
'''


@pytest.mark.parametrize('state,action,expected', [
    ('PREPARING', False, 'FAILED'),
    ('CAPABILITY_ISSUED', False, 'FAILED'),
    ('INVOKING', False, 'OUTCOME_UNKNOWN'),
    ('INVOKING', True, 'OUTCOME_UNKNOWN'),
])
def test_killed_process_preserves_attempt_and_audit(tmp_path, state, action, expected):
    db = str(tmp_path / 'recovery.db')
    ready = tmp_path / 'ready'
    env = dict(os.environ, SAM_DATABASE_PATH=db, SAM_DATA_DIR=str(tmp_path))
    child = subprocess.Popen([sys.executable, '-c', CHILD, db, state, str(ready),
                              'yes' if action else 'no'], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 40
        while not ready.exists() and time.monotonic() < deadline and child.poll() is None:
            time.sleep(.05)
        assert ready.exists(), f'child failed before persistence: {child.poll()}'
        child.kill()
        child.wait(timeout=10)
        store = TaskStateStore(db)
        manager = ApprovalManager(db, 'restarted-process')
        manager.startup_crash_recovery_sweep()
        attempt = store.get_execution_attempt('attempt')
        assert attempt['status'] == expected
        assert attempt['process_instance_id'] == 'terminated-child'
        assert Path(str(ready) + '.action').exists() == action
        with sqlite3.connect(db) as conn:
            assert conn.execute('SELECT COUNT(*) FROM execution_attempts').fetchone()[0] == 1
            assert SecurityAuditLedger().verify_audit_ledger_integrity(conn)[0]
        assert all(value == 0 for value in manager.startup_crash_recovery_sweep().values())
        assert store.get_execution_attempt('attempt')['status'] == expected
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)
