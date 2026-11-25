"""Startup must fail visibly instead of leaving a voice-only zombie process."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from server import lifecycle


@pytest.fixture
def fake_server(monkeypatch):
    lifecycle.stop_server()
    server = SimpleNamespace(started=False, should_exit=False)
    monkeypatch.setattr(lifecycle, "create_app", lambda: object())
    monkeypatch.setattr(lifecycle.uvicorn, "Config", lambda **kwargs: object())
    monkeypatch.setattr(lifecycle.uvicorn, "Server", lambda config: server)
    yield server
    lifecycle.stop_server()


def test_waits_for_lifespan_readiness_then_stops(fake_server):
    def run():
        threading.Event().wait(.08)
        fake_server.started = True
        while not fake_server.should_exit:
            threading.Event().wait(.01)
    fake_server.run = run
    assert lifecycle.start_server_in_thread(startup_timeout=1) is fake_server
    assert fake_server.started
    lifecycle.stop_server()
    assert fake_server.should_exit and lifecycle._server_thread is None


@pytest.mark.parametrize("failure", [None, SystemExit(1), ModuleNotFoundError("pydantic_ai")])
def test_lifespan_exit_and_bind_or_import_errors_fail_startup(fake_server, failure):
    def run():
        if failure is not None:
            raise failure
    fake_server.run = run
    with pytest.raises(RuntimeError, match="startup failed"):
        lifecycle.start_server_in_thread(startup_timeout=1)
    assert lifecycle._server_thread is None


def test_timeout_stops_even_a_server_that_never_started(fake_server):
    def run():
        while not fake_server.should_exit:
            threading.Event().wait(.01)
    fake_server.run = run
    with pytest.raises(TimeoutError, match="did not become ready"):
        lifecycle.start_server_in_thread(startup_timeout=.05)
    assert fake_server.should_exit and lifecycle._server_thread is None


def test_main_does_not_start_core_or_claim_ready_after_api_failure(monkeypatch, caplog):
    import main
    import services.assistant_manager as managers
    assistant = Mock()
    monkeypatch.setattr(managers, "assistant", assistant)
    monkeypatch.setattr(main, "_install_exception_hooks", lambda: None)
    monkeypatch.setattr(main.sys, "argv", ["main.py", "--server"])
    monkeypatch.setattr(lifecycle, "start_server_in_thread", Mock(side_effect=RuntimeError("lifespan failed")))
    with pytest.raises(SystemExit) as error:
        main.main()
    assert error.value.code == 1
    assistant.start.assert_not_called()
    assistant.stop.assert_not_called()
    assert "FULLY_READY" not in caplog.text
    assert "EXIT_CODE=1" in caplog.text
