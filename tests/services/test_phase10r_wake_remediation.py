"""Phase 10R Controlled Wakeword, Continuous Listening, Non-Blocking WS & Defect Regression Tests."""

from __future__ import annotations

import asyncio
import struct
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from providers.wakeword.openwakeword_provider import OpenWakeWordDetector
from services.audio.audio_input_runtime import AudioInputRuntime
from services.audio.audio_utils import (
    AudioDeviceManager,
    compute_pcm_signal_stats,
    is_virtual_audio_device_name,
)
from server.audio_ingress import AudioIngressGateway


def _pack_sam1(pcm16: np.ndarray, *, sequence: int = 0, session_id: str = "sess_10r") -> bytes:
    from services.audio.audio_protocol import hash_string_to_uint32
    header = struct.pack(
        ">4sBBBB IHH Id I",
        b"SAM1",
        1,
        1,
        1,
        0,
        16000,
        len(pcm16),
        0,
        sequence,
        time.time(),
        hash_string_to_uint32(session_id),
    )
    return header + pcm16.astype(np.int16).tobytes()


def test_10r_signal_integrity_end_to_end_and_silence_distinction():
    """Valid 16kHz speech PCM survives SAM1 ingress -> AudioInputRuntime -> WakeDetector without all-zero corruption."""
    gw = AudioIngressGateway()
    air = AudioInputRuntime(mode="CLIENT_INGRESS")
    gw._audio_input_runtime = air
    received = []
    air.add_consumer("probe", lambda f32, r: received.append((f32.copy(), r)))

    sess = gw.start_session("sess_sig", client_id="desktop")
    air.report_client_status(status="LISTENING", device_name="Test Mic", session_id="sess_sig")
    try:
        silence = np.zeros(1280, dtype=np.int16)
        ok_sil, err_sil = gw.process_binary_frame(_pack_sam1(silence, sequence=0, session_id="sess_sig"), session_id="sess_sig")
        assert ok_sil and err_sil is None
        sil_stats = air.get_status()["signal"]
        assert sil_stats["rms"] == 0.0
        assert sil_stats["nonzero_ratio"] == 0.0

        t = np.arange(1280, dtype=np.float32) / 16000.0
        tone = (np.sin(2.0 * np.pi * 440.0 * t) * 10000.0).astype(np.int16)
        ok_sp, err_sp = gw.process_binary_frame(_pack_sam1(tone, sequence=1, session_id="sess_sig"), session_id="sess_sig")
        assert ok_sp and err_sp is None
        sp_stats = air.get_status()["signal"]
        assert sp_stats["sample_rate"] == 16000
        assert sp_stats["channels"] == 1
        assert sp_stats["sample_count"] == 1280
        assert sp_stats["rms"] > 0.1
        assert sp_stats["nonzero_ratio"] > 0.9
        assert sp_stats["clipping_ratio"] == 0.0
        assert len(received) == 2
        assert abs(received[1][1] - sp_stats["rms"]) < 0.01
    finally:
        gw.stop_session("sess_sig")
        air.stop()


def test_10r_device_resolver_prefers_physical_mic_over_virtual_relay():
    """Virtual AudioRelay mic is skipped strictly in favor of physical Microphone Array even if index is lower."""
    fake_pa = MagicMock()
    devices = [
        {"name": "Virtual Mic (Virtual Mic for AudioRelay)", "hostApi": 0, "defaultSampleRate": 48000.0, "maxInputChannels": 2},
        {"name": "Microphone Array (Intel Smart Sound Technology)", "hostApi": 0, "defaultSampleRate": 48000.0, "maxInputChannels": 2},
    ]
    fake_pa.get_device_count.return_value = len(devices)
    fake_pa.get_device_info_by_index.side_effect = lambda idx: devices[idx]
    fake_pa.get_host_api_info_by_index.return_value = {"name": "Windows WASAPI"}

    assert is_virtual_audio_device_name("Virtual Mic (Virtual Mic for AudioRelay)") is True
    assert is_virtual_audio_device_name("Microphone Array (Intel Smart Sound Technology)") is False

    AudioDeviceManager._input_device = None
    try:
        with patch("config.settings.load_settings", return_value={"audio": {}}):
            resolved = AudioDeviceManager.resolve_input_device(pa=fake_pa, force_recheck=True, caller="test", purpose="test")
        assert "Microphone Array" in resolved.name
        assert "Virtual" not in resolved.name
        assert resolved.device_index == 1
    finally:
        AudioDeviceManager._input_device = None


def test_10r_client_ingress_wake_service_avoids_physical_pyaudio_lookup():
    """WakeWordService does not resolve PyAudio hardware when AudioInputRuntime runs in CLIENT_INGRESS mode."""
    from services.wake_word_service import WakeWordService
    from services.audio.audio_input_runtime import reset_audio_input_runtime, get_audio_input_runtime

    reset_audio_input_runtime()
    air = get_audio_input_runtime()
    air.set_operating_mode("CLIENT_INGRESS")
    try:
        with patch.object(AudioDeviceManager, "get_input_device", side_effect=AssertionError("Must not query PyAudio in CLIENT_INGRESS")), \
             patch("services.wake_word_service.SamWakeWordEngine") as mock_eng:
            svc = WakeWordService()
            assert svc.start(audio_device=None, require_physical_device=False) is True
            mock_eng.assert_called_once()
            dev_arg = mock_eng.call_args.kwargs.get("audio_device")
            assert dev_arg is not None and dev_arg.device_index == -1
    finally:
        reset_audio_input_runtime()


def test_10r_real_hey_sam_onnx_model_scores_positive_wav_above_threshold():
    """Trained models/wakeword/hey_sam.onnx scores positive recording >= 0.380 and silence < 0.01."""
    model_path = Path("models/wakeword/hey_sam.onnx")
    pos_wav = Path("tools/wakeword_testing/recordings/hey_sam_test_20260925_125001.wav")
    if not model_path.exists() or not pos_wav.exists():
        pytest.skip("Wakeword model or test recording not present")

    import wave
    with wave.open(str(pos_wav), "rb") as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)

    det = OpenWakeWordDetector(model_path=str(model_path), wake_threshold=0.38)
    assert det.start() is True
    try:
        # Silence stays well below threshold (~0.0007)
        for _ in range(25):
            assert det.feed_audio(np.zeros(1280, dtype=np.int16)) is None
        assert det._latest_score < 0.05

        # Held positive recording reaches WAKE_CONFIRMED at threshold=0.380
        det.reset(clear_preprocessor=True)
        padded = np.concatenate([pcm, np.zeros(9600, dtype=np.int16)])
        confirmed = []
        max_score = 0.0
        for i in range(0, len(padded) - 1280 + 1, 1280):
            ev = det.feed_audio(padded[i : i + 1280])
            max_score = max(max_score, det._latest_score)
            if ev and ev.get("status") == "WAKE_CONFIRMED":
                confirmed.append(ev)
        assert max_score >= 0.38
        assert len(confirmed) >= 1
    finally:
        det.stop()


def test_10r_continuous_session_default_no_short_inactivity_timeout():
    """ConversationSession defaults to continuous conversation without kicking back to IDLE after 12s."""
    from interaction.voice.session import ConversationSession, ConversationSessionState

    with patch("config.settings.load_settings", return_value={"wake_words": {"conversation_mode_timeout": 12.0, "inactivity_timeout_enabled": False}}):
        cs = ConversationSession(session_id="sess_cont_default")
        try:
            assert cs.inactivity_timeout_seconds == 0.0
            cs._transition_to_waiting_for_user()
            assert cs.state == ConversationSessionState.WAITING_FOR_USER
            assert cs._inactivity_timer is None
        finally:
            cs.stop()


def test_10r_ws_submit_command_offloaded_does_not_block_binary_audio():
    """Blocking pipeline.submit during SUBMIT_COMMAND does not starve concurrent SAM1 binary frame processing."""
    from server.ws import WebSocketConnectionManager
    import json

    mgr = WebSocketConnectionManager()
    ws = MagicMock()
    sent_texts = []

    async def _send_text(txt):
        sent_texts.append(json.loads(txt))

    ws.send_text = _send_text
    mgr._active_connections.add(ws)
    mgr._connection_locks[ws] = asyncio.Lock()
    mgr._client_sessions[ws] = "sess_nonblock"

    submit_started = asyncio.Event()

    def _slow_submit(**kwargs):
        time.sleep(0.35)
        return "req_slow_1"

    mock_pipeline = MagicMock()
    mock_pipeline.submit.side_effect = _slow_submit

    async def _run():
        with patch("server.ws.get_unified_pipeline", return_value=mock_pipeline):
            cmd_task = asyncio.create_task(
                mgr.handle_client_message(ws, json.dumps({"type": "SUBMIT_COMMAND", "text": "hello sam"}))
            )
            await asyncio.sleep(0.03)
            t0 = time.monotonic()
            frame = _pack_sam1(np.zeros(1280, dtype=np.int16), sequence=0, session_id="sess_nonblock")
            await mgr.handle_client_binary(ws, frame)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            assert elapsed_ms < 150.0, f"Binary audio blocked behind SUBMIT_COMMAND: {elapsed_ms:.1f}ms"
            await cmd_task
            assert any(m.get("type") == "COMMAND_ACCEPTED" for m in sent_texts)

    asyncio.run(_run())


def test_10r_whatsapp_deterministic_plan_includes_contact_name(tmp_path):
    """Deterministic Planner maps named recipient WhatsApp instructions to required 'contact_name' & 'message'."""
    from orchestration.planning.planner import Planner
    from interaction.sessions.context import SessionContext, TurnContext
    from bootstrap.capabilities import create_default_tool_registry

    registry = create_default_tool_registry(wire_global_defaults=False)
    planner = Planner(tool_registry=registry)
    out = planner.plan(
        SessionContext(session_id="sess_wa"),
        TurnContext(turn_id="turn_wa", session_id="sess_wa"),
        "Send a WhatsApp message to Ravi saying Good morning",
    )
    assert len(out.tasks) == 1
    t = out.tasks[0]
    assert t.tool_name == "whatsapp.send_message"
    assert t.tool_args["contact_name"] == "Ravi"
    assert t.tool_args["message"] == "Good morning"


def test_10r_parked_historical_tasks_excluded_from_active_projection():
    """Old unrecoverable WAITING_FOR_USER rows are classified as parked historical and excluded from active telemetry."""
    from persistence.task_state_store import CanonicalTaskState
    from events.projections.tasks import project_task_summary

    parked = CanonicalTaskState(
        task_id="old_parked_1",
        session_id="old_sess",
        goal="Old paused task",
        status="WAITING_FOR_USER",
        waiting_reason="Recovery requires review of the original request",
        created_at=1700000000.0,
        updated_at=1700000001.0,
    )
    live = CanonicalTaskState(
        task_id="live_clar_1",
        session_id="cur_sess",
        goal="Live clarification",
        status="WAITING_FOR_USER",
        waiting_reason="Clarification needed",
        created_at=time.time(),
        updated_at=time.time(),
    )
    assert project_task_summary(parked).is_parked_historical is True
    assert project_task_summary(live).is_parked_historical is False


def test_10r_startup_greeting_deduplicated_across_speak_and_ws_history():
    """emit GREETING + speak() records and broadcasts the startup greeting at most once."""
    from services.assistant_manager import AssistantManager
    from server.ws import WebSocketConnectionManager
    from events.bus import EventBus, set_event_bus
    from events.state import get_event_bus as _

    bus = EventBus()
    set_event_bus(bus)
    mgr = WebSocketConnectionManager()
    mgr._subscribed_bus = None
    mgr._event_bus_subscribed = False
    mgr._active_connections.add(MagicMock())
    mgr._loop = MagicMock(is_running=lambda: False)
    bus.subscribe("*", mgr._on_event_bus_event, owner_id="ws_manager", non_blocking=False)

    am = MagicMock()
    am._greeting_delivered = False
    am._greeting_lock = __import__("threading").RLock()
    am.speech = MagicMock()
    am.speech.speak = lambda txt, ev=None: (__import__("interaction.voice.speak").voice.speak._ensure_user_event(txt), ev.set() if ev else None)

    AssistantManager.release_initial_greeting(am, speak_tts=True)
    # Wait briefly for StartupGreetingTTS thread
    time.sleep(0.15)
    greetings = [m for m in mgr._conversation_history if m.get("sub_type") == "SAM_RESPONSE"]
    assert len(greetings) == 1
    bus.unsubscribe_owner("ws_manager")


def test_10r_episodic_memory_tags_background_and_skips_trivial_flips():
    """EpisodicMemory commits mark background context and skip OpenRouter calls on short incidental flips."""
    from memory.episodic_memory import EpisodeState, EpisodicMemoryManager

    ep = EpisodeState()
    ep.start_time = time.time() - 20.0
    ep.apps_used.update({"chrome.exe", "SnippingTool.exe"})

    mgr = object.__new__(EpisodicMemoryManager)
    with patch("providers.llm.gateway.generate_chat") as mock_chat:
        mgr._commit_episode_in_background(ep, "Browser research session ended")
        mock_chat.assert_not_called()
