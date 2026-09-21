"""
P0.5 Process Lifetime, Terminal Input, and Audio Device Ownership Tests.
"""

import time
import threading
import pytest
from unittest.mock import MagicMock, patch

from speech.audio_utils import (
    AudioDeviceManager,
    AudioInputDevice,
    AudioOutputDevice,
    resolve_input_device,
    resolve_output_device,
    validate_audio_device,
)
from core.unified_input_pipeline import get_unified_pipeline
from services.assistant_manager import AssistantManager


def test_1_audio_device_manager_resolves_once():
    """Verify AudioDeviceManager caches the input device and does not re-scan on repeated calls."""
    mock_pa = MagicMock()
    mock_pa.get_device_count.return_value = 3
    devices = [
        {"name": "Microsoft Sound Mapper - Input", "hostApi": 0, "maxInputChannels": 2, "defaultSampleRate": 44100},
        {"name": "Microphone (Realtek Audio)", "hostApi": 1, "maxInputChannels": 2, "defaultSampleRate": 48000},
        {"name": "Microphone Array (Intel(R) Smart Sound Technology)", "hostApi": 2, "maxInputChannels": 2, "defaultSampleRate": 48000},
    ]
    host_apis = [{"name": "MME"}, {"name": "Windows DirectSound"}, {"name": "Windows WASAPI"}]
    mock_pa.get_device_info_by_index.side_effect = lambda idx: devices[idx]
    mock_pa.get_host_api_info_by_index.side_effect = lambda idx: host_apis[idx]

    # Reset cache for testing
    AudioDeviceManager._input_device = None

    # First call - resolves and caches
    dev1 = AudioDeviceManager.resolve_input_device(pa=mock_pa, force_recheck=True, caller="test1", purpose="test")
    assert isinstance(dev1, AudioInputDevice)
    assert dev1.device_index == 2
    assert "Intel" in dev1.name
    assert dev1.hostapi == "Windows WASAPI"

    # Reset mock call count
    mock_pa.get_device_count.reset_mock()

    # Second call without force_recheck - returns cached without querying pa.get_device_count
    dev2 = AudioDeviceManager.get_input_device(pa=mock_pa, caller="test2", purpose="test")
    assert dev2.device_index == 2
    assert dev1 == dev2
    mock_pa.get_device_count.assert_not_called()


def test_2_output_device_manager_resolves_once():
    """Verify AudioDeviceManager resolves speaker output once and caches it."""
    mock_pa = MagicMock()
    mock_pa.get_device_count.return_value = 2
    devices = [
        {"name": "Microsoft Sound Mapper - Output", "hostApi": 0, "maxOutputChannels": 2, "defaultSampleRate": 44100},
        {"name": "Speaker (Realtek(R) Audio)", "hostApi": 1, "maxOutputChannels": 2, "defaultSampleRate": 44100},
    ]
    host_apis = [{"name": "MME"}, {"name": "Windows DirectSound"}]
    mock_pa.get_device_info_by_index.side_effect = lambda idx: devices[idx]
    mock_pa.get_host_api_info_by_index.side_effect = lambda idx: host_apis[idx]

    AudioDeviceManager._output_device = None

    dev1 = AudioDeviceManager.resolve_output_device(pa=mock_pa, force_recheck=True, caller="test_out", purpose="test")
    assert isinstance(dev1, AudioOutputDevice)
    assert dev1.device_index == 1
    assert "Speaker" in dev1.name

    mock_pa.get_device_count.reset_mock()
    dev2 = AudioDeviceManager.get_output_device(pa=mock_pa, caller="test_out2", purpose="test")
    assert dev2.device_index == 1
    assert dev1 == dev2
    mock_pa.get_device_count.assert_not_called()


def test_3_terminal_eof_does_not_set_shutdown_event():
    """Verify terminal console encountering EOF does NOT terminate the application."""
    from main import run_terminal_console

    shutdown_event = threading.Event()
    mock_assistant = MagicMock()
    mock_pipeline = MagicMock()

    with patch("sys.stdin") as mock_stdin, patch("builtins.input", side_effect=EOFError):
        mock_stdin.isatty.return_value = True
        run_terminal_console(shutdown_event, mock_assistant, mock_pipeline)

    # Stdin received EOF, but main shutdown_event must remain UNSET
    assert not shutdown_event.is_set()


def test_4_terminal_exit_command_sets_shutdown_event():
    """Verify terminal console typing 'exit' properly triggers shutdown."""
    from main import run_terminal_console

    shutdown_event = threading.Event()
    mock_assistant = MagicMock()
    mock_pipeline = MagicMock()

    with patch("sys.stdin") as mock_stdin, patch("builtins.input", side_effect=["exit"]):
        mock_stdin.isatty.return_value = True
        run_terminal_console(shutdown_event, mock_assistant, mock_pipeline)

    # 'exit' was entered, shutdown_event must be SET
    assert shutdown_event.is_set()


def test_5_terminal_command_submission_to_unified_pipeline():
    """Verify user typing commands in terminal console submits to UnifiedInputPipeline."""
    from main import run_terminal_console

    shutdown_event = threading.Event()
    mock_assistant = MagicMock()
    mock_pipeline = MagicMock()
    mock_pipeline.submit.return_value = "req_123"

    with patch("sys.stdin") as mock_stdin, patch("builtins.input", side_effect=["open youtube", "exit"]):
        mock_stdin.isatty.return_value = True
        run_terminal_console(shutdown_event, mock_assistant, mock_pipeline)

    mock_pipeline.submit.assert_called_once_with(source="TEXT", text="open youtube")
    assert shutdown_event.is_set()


def test_6_assistant_manager_stop_method():
    """Verify AssistantManager.stop() halts supervisor, wake word, proactive engine, and speech."""
    mgr = AssistantManager()
    mock_sup = MagicMock()
    mock_ww = MagicMock()
    mock_pe = MagicMock()
    mock_sp = MagicMock()
    mgr.supervisor = mock_sup
    mgr.wake_word = mock_ww
    mgr.proactive_engine = mock_pe
    mgr.speech = mock_sp
    mgr.consumer_thread = MagicMock()
    mgr.consumer_thread.is_alive.return_value = False

    mgr.stop()
    assert mgr._running is False
    mock_sup.stop.assert_called_once()
    mock_ww.stop.assert_called_once()
    mock_pe.stop.assert_called_once()
    mock_sp.stop.assert_called_once()


def test_7_exception_hook_diagnostics(caplog):
    """Verify global exception hooks properly log unhandled exceptions."""
    import sys
    from main import _install_exception_hooks
    _install_exception_hooks()

    # Trigger sys.excepthook directly
    try:
        raise ValueError("Diagnostic simulated failure")
    except ValueError as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)

    assert "[UNHANDLED_EXCEPTION]" in caplog.text
    assert "Diagnostic simulated failure" in caplog.text

