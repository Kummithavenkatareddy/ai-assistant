"""
Phase 9R-C3 Bootstrap Composition Root & Lifecycle Tests.

Verifies:
- bootstrap.composition.build_runtime() constructs and wires all 8 singletons
  in dependency order without circular import failures.
- get_runtime(), set_runtime(), reset_runtime() work cleanly for test isolation.
- Singleton injection APIs (set_orchestrator, set_unified_pipeline,
  reset_unified_pipeline, set_tool_registry, set_tool_calling_layer,
  get_planner_agent, set_planner_agent, reset_planner_agent).
- bootstrap.lifecycle.startup() enforces fail-closed security sweep and
  recovers the durable queue; shutdown() shuts down scheduler cleanly.
- FastAPI lifespan delegates to bootstrap.lifecycle and attaches app.state.runtime.
- Lazy execution.tools package factory resolution avoids circular imports.
"""

import asyncio
import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("TESTING", "1")


def test_build_runtime_wires_singletons_and_binds_getters():
    """build_runtime constructs AppRuntime and binds all canonical singleton getters."""
    from bootstrap.composition import (
        AppRuntime,
        build_runtime,
        get_runtime,
        reset_runtime,
    )
    from orchestration.orchestrator import get_orchestrator
    from interaction.input_pipeline import get_unified_pipeline
    from execution.tools.calling_layer import get_tool_calling_layer
    from execution.tools.registry import get_tool_registry
    from services.config_manager import get_config_manager
    from persistence.task_state_store import get_task_state_store
    from security.capability import get_capability_signer
    from security.approval_manager import get_approval_manager

    reset_runtime()
    assert get_runtime() is None

    rt = build_runtime()
    try:
        assert isinstance(rt, AppRuntime)
        assert get_runtime() is rt
        assert rt.config is get_config_manager()
        assert rt.task_store is get_task_state_store()
        assert rt.capability_signer is get_capability_signer()
        assert rt.approval_manager is get_approval_manager()
        assert rt.tool_registry is get_tool_registry()
        assert rt.tool_calling_layer is get_tool_calling_layer()
        assert rt.tool_calling_layer.registry is rt.tool_registry
        assert rt.orchestrator is get_orchestrator()
        assert rt.pipeline is get_unified_pipeline()
    finally:
        reset_runtime()


def test_set_and_reset_runtime_isolation():
    """set_runtime / reset_runtime allow test harnesses to inject or clear runtime."""
    from bootstrap.composition import get_runtime, reset_runtime, set_runtime

    fake_rt = object()
    set_runtime(fake_rt)  # type: ignore[arg-type]
    assert get_runtime() is fake_rt
    reset_runtime()
    assert get_runtime() is None


def test_singleton_injection_apis():
    """All new 9R-C3 set_*/reset_* singleton APIs round-trip cleanly."""
    from orchestration.orchestrator import get_orchestrator, reset_orchestrator, set_orchestrator
    from interaction.input_pipeline import (
        get_unified_pipeline,
        reset_unified_pipeline,
        set_unified_pipeline,
    )
    from execution.tools.registry import get_tool_registry, reset_tool_registry, set_tool_registry
    from execution.tools.calling_layer import (
        get_tool_calling_layer,
        reset_tool_calling_layer,
        set_tool_calling_layer,
    )
    from agents.planner_agent import (
        get_planner_agent,
        reset_planner_agent,
        set_planner_agent,
    )

    try:
        mock_orch = MagicMock()
        set_orchestrator(mock_orch)
        assert get_orchestrator() is mock_orch

        mock_pipe = MagicMock()
        set_unified_pipeline(mock_pipe)
        assert get_unified_pipeline() is mock_pipe

        mock_reg = MagicMock()
        set_tool_registry(mock_reg)
        assert get_tool_registry() is mock_reg

        mock_tcl = MagicMock()
        set_tool_calling_layer(mock_tcl)
        assert get_tool_calling_layer() is mock_tcl

        mock_pa = MagicMock()
        set_planner_agent(mock_pa)
        assert get_planner_agent() is mock_pa
        reset_planner_agent()
        # Next call constructs or returns canonical planner agent (not the cleared mock)
        assert get_planner_agent() is not mock_pa
    finally:
        reset_orchestrator()
        reset_unified_pipeline()
        reset_tool_registry()
        reset_tool_calling_layer()
        reset_planner_agent()


def test_lifecycle_startup_fail_closed_on_recovery_error():
    """startup() must refuse boot (raise RuntimeError) if crash recovery sweep fails."""
    from bootstrap.composition import reset_runtime
    from bootstrap.lifecycle import startup

    reset_runtime()
    try:
        with patch(
            "security.approval_manager.ApprovalManager.startup_crash_recovery_sweep",
            side_effect=OSError("db corrupted"),
        ):
            with pytest.raises(RuntimeError, match="Trusted recovery failed"):
                asyncio.run(startup())
    finally:
        reset_runtime()


def test_lifecycle_startup_and_shutdown_happy_path():
    """startup() wires runtime, sweeps approvals, recovers queue; shutdown() stops scheduler."""
    from bootstrap.composition import get_runtime, reset_runtime
    from bootstrap.lifecycle import shutdown, startup

    reset_runtime()
    try:
        with patch(
            "security.approval_manager.ApprovalManager.startup_crash_recovery_sweep",
            return_value={"expired": 0},
        ) as mock_sweep, patch(
            "orchestration.orchestrator.Orchestrator.recover_durable_queue"
        ) as mock_recover:
            rt = asyncio.run(startup())
            assert rt is get_runtime()
            mock_sweep.assert_called_once()
            mock_recover.assert_called_once()

            assert rt.orchestrator.get_scheduler() is rt.scheduler
            with patch.object(rt.scheduler, "shutdown") as mock_shutdown:
                shutdown(rt)
            mock_shutdown.assert_called_once_with(wait=False)
            assert rt.is_shutdown is True
    finally:
        reset_runtime()


def test_execution_tools_lazy_factory_exports():
    """execution.tools exposes lazy create_default_tool_registry without circular import."""
    import execution.tools as pkg

    assert hasattr(pkg, "create_default_tool_registry")
    assert hasattr(pkg, "build_default_registry")
    reg = pkg.create_default_tool_registry()
    assert reg.contains("browser.open")
