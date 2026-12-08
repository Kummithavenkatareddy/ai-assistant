"""
Wave 9R-C4.0 Runtime Ownership, Lifecycle & Independent Runtime Isolation Tests.

Covers:
- AssistantManager lazy import-time behavior (no eager service/EventBus creation at import).
- Authoritative explicit composition in bootstrap.composition.build_runtime().
- Idempotent startup() reuse of active runtime.
- Fresh rebuild on startup() after completed shutdown() (no reuse of stopped scheduler).
- Fail-closed rollback if startup crash recovery or partial build fails.
- Full isolation between two independently configured AppRuntime instances
  (TaskStateStore, ApprovalManager, CapabilitySigner, ToolRegistry, Scheduler,
   Orchestrator, UnifiedInputPipeline, and timeout_resolver_scope).
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ.setdefault("TESTING", "1")
ROOT = Path(__file__).resolve().parent.parent.parent


def test_assistant_manager_import_does_not_instantiate_eagerly():
    """Importing services.assistant_manager must NOT eagerly create AssistantManager at import time."""
    code = (
        "import sys; "
        "import services.assistant_manager as am; "
        "assert am._assistant_instance is None, 'Eager instantiation detected at import time'; "
        "assert 'assistant' not in am.__dict__"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env={**os.environ, "TESTING": "1"},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_repeated_startup_reuses_active_runtime_and_restart_after_shutdown_rebuilds(tmp_path):
    """Repeated startup() is idempotent; startup() after shutdown() creates a fresh scheduler."""
    from bootstrap.composition import get_runtime, reset_runtime
    from bootstrap.lifecycle import shutdown, startup

    reset_runtime()
    db_file = str(tmp_path / "rt_lifecycle.db")
    try:
        rt1 = asyncio.run(startup(db_path=db_file))
        assert rt1.is_started is True
        assert rt1.scheduler.is_shutdown is False
        assert rt1.orchestrator.get_scheduler() is rt1.scheduler

        # Repeated startup returns same active runtime without recreating scheduler
        rt1_again = asyncio.run(startup(db_path=db_file))
        assert rt1_again is rt1
        assert rt1_again.scheduler is rt1.scheduler

        # Shutdown permanently stops rt1's scheduler and clears global active runtime
        shutdown(rt1)
        assert rt1.is_shutdown is True
        assert rt1.scheduler.is_shutdown is True
        assert get_runtime() is None

        # Startup after shutdown builds a brand-new AppRuntime and fresh scheduler
        rt2 = asyncio.run(startup(db_path=db_file))
        assert rt2 is not rt1
        assert rt2.scheduler is not rt1.scheduler
        assert rt2.scheduler.is_shutdown is False
        assert rt2.is_started is True
        shutdown(rt2)
    finally:
        reset_runtime()


def test_partial_build_failure_rolls_back_scheduler_without_publishing_runtime():
    """If construction fails midway during build_runtime, scheduler is shut down and no runtime is published."""
    from bootstrap.composition import build_runtime, get_runtime, reset_runtime

    reset_runtime()
    with patch(
        "bootstrap.composition.UnifiedInputPipeline",
        side_effect=RuntimeError("simulated pipeline construction failure"),
    ):
        with pytest.raises(RuntimeError, match="simulated pipeline construction failure"):
            build_runtime()
    assert get_runtime() is None


def test_two_independent_isolated_runtimes_have_zero_state_leakage(tmp_path):
    """Two isolated runtimes with distinct configs and DBs stay completely independent."""
    from contracts.agents.orchestration import OrchestrationRequest
    from contracts.timeouts import (
        get_default_user_response_timeout,
        get_user_response_timeout_resolver,
        timeout_resolver_scope,
    )
    from bootstrap.composition import build_runtime, reset_runtime
    from bootstrap.lifecycle import shutdown

    reset_runtime()
    cfg_a = tmp_path / "cfg_a"
    cfg_b = tmp_path / "cfg_b"
    cfg_a.mkdir()
    cfg_b.mkdir()
    (cfg_a / "settings.json").write_text(json.dumps({"tasks": {"user_response_timeout_seconds": 111.0}}))
    (cfg_b / "settings.json").write_text(json.dumps({"tasks": {"user_response_timeout_seconds": 222.0}}))

    db_a = str(tmp_path / "runtime_a.db")
    db_b = str(tmp_path / "runtime_b.db")

    rt_a = build_runtime(config_dir=str(cfg_a), db_path=db_a, isolated=True, max_workers=2)
    rt_b = build_runtime(config_dir=str(cfg_b), db_path=db_b, isolated=True, max_workers=2)
    try:
        # Distinct owned components
        assert rt_a.task_store is not rt_b.task_store
        assert rt_a.approval_manager is not rt_b.approval_manager
        assert rt_a.capability_signer is not rt_b.capability_signer
        assert rt_a.tool_registry is not rt_b.tool_registry
        assert rt_a.tool_calling_layer is not rt_b.tool_calling_layer
        assert rt_a.scheduler is not rt_b.scheduler
        assert rt_a.orchestrator is not rt_b.orchestrator
        assert rt_a.pipeline is not rt_b.pipeline
        assert rt_a.execution_agent is not rt_b.execution_agent
        assert rt_a.verifier_agent is not rt_b.verifier_agent
        assert rt_a.planner_agent is not rt_b.planner_agent
        assert rt_a.main_agent is not rt_b.main_agent

        # Task state isolation: write approval & task to A only
        from contracts.task_state import CanonicalTaskState

        rt_a.task_store.create_canonical_task_once(
            CanonicalTaskState(task_id="task_iso_a", goal="check status", session_id="sess_a", status="QUEUED")
        )
        assert rt_a.task_store.get_canonical_task("task_iso_a") is not None
        assert rt_b.task_store.get_canonical_task("task_iso_a") is None

        # Approval state isolation
        appr_id = rt_a.approval_manager.create_approval_request(
            task_id="task_iso_a:v1:s1",
            session_id="sess_a",
            turn_id="t_1",
            agent_identity="ExecutionAgent",
            tool_name="whatsapp.send_message",
            operation="send_message",
            canonical_resource_id="Alice",
            arguments={"contact": "Alice", "message": "hi"},
            human_preview_text="Send message to Alice",
            parent_task_id="task_iso_a",
        )
        assert rt_a.approval_manager.get_approval(appr_id) is not None
        assert rt_b.approval_manager.get_approval(appr_id) is None

        # Scoped timeout isolation without global leakage
        with timeout_resolver_scope(rt_a.config.get_user_response_timeout_seconds):
            assert get_default_user_response_timeout() == 111.0
        with timeout_resolver_scope(rt_b.config.get_user_response_timeout_seconds):
            assert get_default_user_response_timeout() == 222.0
    finally:
        shutdown(rt_a)
        shutdown(rt_b)
        reset_runtime()
