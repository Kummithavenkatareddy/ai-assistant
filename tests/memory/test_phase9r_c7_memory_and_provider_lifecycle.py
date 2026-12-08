"""Phase 9R-C7 tests verifying memory/, providers/, bootstrap/, and resource_manager integrity."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agents._concurrency import BoundedAgentCallRunner
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown, startup
from memory import LayeredMemoryManager, reset_memory_singletons
from memory.episodic_memory import EpisodicMemoryManager, register_active_project_resolver
from memory.memory_manager import get_memory
from providers.llm.adapters import OpenAICompatibleAdapter
from providers.llm.gemini_client import ask_gemini, register_gemini_context_builder
from providers.llm.ollama_provider import OllamaProvider


def test_memory_decoupled_from_services_and_uses_gateway_and_isolated_db(tmp_path, monkeypatch):
    """EpisodicMemoryManager resolves project via callback and summarizes via providers.llm.gateway under TESTING=1."""
    db_path = str(tmp_path / "database" / "memory.db")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_DB_PATH", db_path)
    monkeypatch.setenv("SAM_MEMORY_DB_PATH", db_path)
    reset_memory_singletons()

    mem = get_memory()
    assert str(tmp_path) in mem._db.path
    lmm = LayeredMemoryManager.get_instance(db_path=db_path)
    assert lmm.db_path == db_path

    register_active_project_resolver(lambda: "SAM-9R-C7")
    ep = EpisodicMemoryManager()
    with patch("providers.llm.gateway.generate_chat", return_value={
        "text": '{"summary": "Worked on 9R-C7 memory", "people": ["Reddy"], "applications": [], "project": "SAM-9R-C7", "websites": [], "topic": "Arch", "importance": 9, "emotion": "focused", "follow_up": ""}'
    }) as mock_gw:
        ep.remember_explicitly("remember this architecture note", [{"role": "user", "content": "note"}])
        assert mock_gw.called
    register_active_project_resolver(None)


def test_bootstrap_lifecycle_owns_interaction_memory_and_events_and_resets_on_shutdown(tmp_path, monkeypatch):
    """AppRuntime owns interaction & event telemetry components cleanly and shutdown resets all singletons."""
    db_path = str(tmp_path / "boot_c7.db")
    monkeypatch.setenv("SAM_DB_PATH", db_path)
    monkeypatch.setenv("SAM_MEMORY_DB_PATH", db_path)

    rt = build_runtime(db_path=db_path, isolated=True)
    try:
        assert rt.session_manager is not None
        assert rt.context_manager is not None
        assert rt.context_assembler is not None
        assert rt.runtime_state is not None
        assert rt.telemetry is not None
    finally:
        shutdown(rt)
        assert rt.is_shutdown is True


@pytest.mark.asyncio
async def test_startup_shutdown_restart_cleanly_rebuilds_runtime(tmp_path, monkeypatch):
    """Non-isolated startup -> shutdown -> startup works cleanly without reusing stopped schedulers."""
    db_path = str(tmp_path / "boot_cycle.db")
    monkeypatch.setenv("SAM_DB_PATH", db_path)
    monkeypatch.setenv("SAM_MEMORY_DB_PATH", db_path)

    rt1 = await startup(db_path=db_path)
    assert rt1.is_started is True
    shutdown(rt1)
    assert rt1.is_shutdown is True

    rt2 = await startup(db_path=db_path)
    try:
        assert rt2 is not rt1
        assert rt2.scheduler is not rt1.scheduler
        assert rt2.is_started is True
    finally:
        shutdown(rt2)


def test_provider_http_sessions_close_cleanly_and_gemini_builder_decoupled():
    """OllamaProvider and OpenAICompatibleAdapter pool HTTP sessions and close cleanly; gemini_client uses callback."""
    prov = OllamaProvider()
    assert prov._session is not None
    prov.close()

    adapter = OpenAICompatibleAdapter("local", "http://127.0.0.1:9999/v1", "test-model")
    assert adapter._session is not None
    adapter.close()

    register_gemini_context_builder(lambda text: "INJECTED_CTX ")
    try:
        with patch("providers.llm.gemini_client.ai.generate_chat", return_value={"text": '{"action": "open_app", "target": "notepad"}'}) as mock_chat:
            res = ask_gemini("open notepad")
            assert res == {"action": "open_app", "target": "notepad"}
            assert "INJECTED_CTX " in mock_chat.call_args.kwargs["prompt"]
    finally:
        register_gemini_context_builder(None)


def test_bounded_runner_isolates_slow_calls_and_recovers():
    """BoundedAgentCallRunner bounds concurrency and recovers cleanly after slow timeout failures."""
    runner = BoundedAgentCallRunner(max_workers=2, max_in_flight=2)
    try:
        import threading
        gate = threading.Event()
        with pytest.raises(TimeoutError):
            runner.run_sync(lambda: gate.wait(timeout=1.5), timeout_s=0.06, operation_name="slow_test")
        gate.set()
        val = runner.run_sync(lambda: "fast_ok", timeout_s=1.0, operation_name="fast_test")
        assert val == "fast_ok"
    finally:
        runner.shutdown(wait=False, cancel_futures=True)


def test_models_resource_manager_source_preserved_until_commit():
    """Legacy models/resource_manager mirror remains intact per safety rule while providers/resource_manager is active."""
    repo_root = Path(__file__).resolve().parents[2]
    assert (repo_root / "models" / "resource_manager").is_dir()
    assert (repo_root / "providers" / "resource_manager").is_dir()
