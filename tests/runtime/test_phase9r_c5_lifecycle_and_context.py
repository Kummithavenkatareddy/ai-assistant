"""Phase 9R-C5 Step 1 regression tests: ContextVar propagation and isolated runtime shutdown."""

from __future__ import annotations

import threading

from agents._concurrency import (
    BoundedAgentCallRunner,
    get_agent_call_runner,
    reset_agent_call_runner,
)
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.timeouts import (
    get_default_user_response_timeout,
    timeout_resolver_scope,
)


def test_bounded_runner_propagates_contextvars_to_worker_thread():
    runner = BoundedAgentCallRunner(max_workers=2, max_in_flight=4)
    try:
        with timeout_resolver_scope(lambda: 42.5):
            resolved = runner.run_sync(
                lambda: get_default_user_response_timeout(),
                timeout_s=5.0,
                operation_name="ctx_check",
            )
            assert resolved == 42.5
    finally:
        runner.shutdown(wait=True)


def test_isolated_runtime_shutdown_does_not_disrupt_global_runner_or_other_runtime(tmp_path):
    reset_agent_call_runner(wait=False)
    global_runner = get_agent_call_runner()
    rt_a = build_runtime(db_path=str(tmp_path / "rt_a.db"), isolated=True)
    rt_b = build_runtime(db_path=str(tmp_path / "rt_b.db"), isolated=True)
    try:
        shutdown(rt_a)
        assert rt_a.is_shutdown is True
        assert rt_b.is_shutdown is False
        assert rt_b.scheduler.is_shutdown is False
        assert global_runner.is_shutdown is False
        assert global_runner.run_sync(lambda: "ok", timeout_s=2.0) == "ok"
    finally:
        shutdown(rt_b)
        reset_agent_call_runner(wait=False)


def test_repeated_isolated_runtime_restart_does_not_leak_threads(tmp_path):
    before = threading.active_count()
    for i in range(3):
        rt = build_runtime(db_path=str(tmp_path / f"cycle_{i}.db"), isolated=True)
        shutdown(rt)
    after = threading.active_count()
    # Allow small tolerance for GC/background daemon settling, verify boundedness
    assert after - before <= 6
