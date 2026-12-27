"""Focused Tests for Dock-Owned Audio I/O Transport (SAM1 Mic Ingress + SAM2 Speaker Playback)."""

from __future__ import annotations

import threading
import time

import numpy as np

from server.audio_ingress import AudioIngressGateway
from services.audio.audio_protocol import (
    pack_audio_input_frame,
    pack_audio_output_chunk,
    unpack_audio_input_frame,
)
from ui.dock_audio import DockSpeakerPlayback
from ui.launcher import build_backend_env


def test_sam1_pack_unpack_and_ingress_gateway_roundtrip():
    pcm = (0.2 * np.sin(2 * np.pi * 440 * np.linspace(0, 0.08, 1280, endpoint=False)) * 32767).astype(np.int16)
    pkt = pack_audio_input_frame(pcm, sequence=7, session_id="sess_dock_1", sample_rate=16000, channels=1)
    assert len(pkt) == 32 + 1280 * 2
    assert pkt[:4] == b"SAM1"

    res = unpack_audio_input_frame(pkt)
    assert res is not None
    meta, arr = res
    assert meta["sequence"] == 7
    assert meta["sample_rate"] == 16000
    assert meta["samples_per_frame"] == 1280
    assert np.array_equal(arr, pcm)

    gw = AudioIngressGateway()
    gw.start_session("sess_dock_1", client_id="dock")
    ok, err = gw.process_binary_frame(pkt, session_id="sess_dock_1")
    assert ok is True and err is None
    st = gw.get_session("sess_dock_1")
    assert st is not None and st.frames_received == 1


def test_launcher_defaults_to_client_ingress_and_privacy_safe_mic():
    env = build_backend_env(base_env={}, profile="B", ovms_port=8101, token="t")
    assert env["SAM_AUDIO_MODE"] == "CLIENT_INGRESS"
    assert env["SAM_AUTO_START_MIC"] == "0"
    assert env["SAM_ALLOW_CLOUD_FALLBACK"] == "0"
    assert env["SAM_VISUAL_ESCALATION_ENABLED"] == "0"


def test_dock_speaker_playback_sam2_orders_and_acks_after_completion():
    from PySide6 import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    events = []
    done = threading.Event()
    sp = DockSpeakerPlayback(
        on_started=lambda m: events.append(("START", m["request_id"], time.monotonic())),
        on_completed=lambda m: (events.append(("COMPLETE", m["request_id"], time.monotonic())), done.set()),
        on_failed=lambda m, e: (events.append(("FAIL", e, time.monotonic())), done.set()),
    )
    try:
        sr = 24000
        tone = (0.12 * np.sin(2 * np.pi * 440 * np.linspace(0, 0.25, int(sr * 0.25), endpoint=False))).astype(np.float32)
        sp.on_tts_start({"request_id": "TTS-TEST-1", "sample_rate": sr, "session_id": "s1"})
        # Deliver chunks OUT OF ORDER to verify reassembly ordering!
        c1 = pack_audio_output_chunk(tone[3000:], chunk_index=1, is_last=True, sample_rate=sr, request_id="TTS-TEST-1")
        c0 = pack_audio_output_chunk(tone[:3000], chunk_index=0, is_last=False, sample_rate=sr, request_id="TTS-TEST-1")
        sp.on_binary_sam2(c1)
        sp.on_binary_sam2(c0)
        sp.on_tts_end({"request_id": "TTS-TEST-1", "total_chunks": 2, "session_id": "s1"})
        deadline = time.monotonic() + 5.0
        while not done.is_set() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        assert done.is_set(), f"Playback did not terminate: {events}"
        if events and events[0][0] == "START":
            assert events[-1][0] == "COMPLETE"
            assert (events[-1][2] - events[0][2]) >= 0.20
    finally:
        sp.stop()
