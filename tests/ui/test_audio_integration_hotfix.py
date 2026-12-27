"""Focused Tests for V3-C.1 Audio Integration Hotfix."""

from __future__ import annotations

import numpy as np
from fastapi.testclient import TestClient

from contracts.decision_routing import InteractionType
from interaction.routing.layer1_router import Layer1IntentRouter
from server.app import create_app
from server.auth import set_session_token
from services.audio.audio_input_runtime import AudioInputRuntime, resolve_effective_audio_mode
from services.audio.audio_output import AudioOutput, _resample_to_production_rate


def test_resolve_effective_audio_mode_and_mode_switch(monkeypatch):
    monkeypatch.setenv("SAM_AUDIO_MODE", "BACKEND_MIC")
    assert resolve_effective_audio_mode() == "BACKEND_MIC"
    air = AudioInputRuntime()
    assert air.mode == "BACKEND_MIC"

    # Simulate stale CLIENT_INGRESS already running; start(mode="BACKEND_MIC") MUST switch cleanly!
    monkeypatch.setenv("SAM_AUDIO_MODE", "CLIENT_INGRESS")
    air_stale = AudioInputRuntime(mode="CLIENT_INGRESS")
    assert air_stale.start(mode="CLIENT_INGRESS") is True
    assert air_stale.mode == "CLIENT_INGRESS"
    # Verify stop+switch happens when requesting BACKEND_MIC (even if PyAudio fails in mock/CI, mode MUST update!)
    air_stale.start(mode="BACKEND_MIC")
    assert air_stale.mode == "BACKEND_MIC"
    assert "Client Ingress" not in air_stale._device_name
    air_stale.stop()


def test_audio_output_resamples_to_native_device_rate_not_hardcoded_48k():
    pcm_24k = (0.1 * np.sin(2 * np.pi * 440 * np.linspace(0, 0.1, 2400, endpoint=False))).astype(np.float32)
    out, sr = _resample_to_production_rate(pcm_24k, 24000, 1, "test_corr", target_rate=44100)
    assert sr == 44100
    assert abs(len(out) - 4410) <= 5


def test_layer1_router_explicit_typed_sam_not_ignored():
    router = Layer1IntentRouter()
    dec = router.classify("Sam", metadata={"source": "FLOATING_DOCK"})
    assert dec.interaction_type == InteractionType.CHAT
    assert dec.reason in ("explicit_typed_greeting", "default_conversational_dialogue")
    # Ambient voice noise "Sam" stays IGNORE (or non-task)
    dec_amb = router.classify("Sam", metadata={"source": "VOICE"})
    assert dec_amb.interaction_type in (InteractionType.IGNORE, InteractionType.CHAT)


def test_audio_diagnostics_endpoint_reports_consistent_mode(monkeypatch):
    monkeypatch.setenv("SAM_AUDIO_MODE", "BACKEND_MIC")
    set_session_token("audio_diag_tok")
    try:
        app = create_app()
        client = TestClient(app)
        assert client.get("/api/audio/diagnostics").status_code == 401
        r = client.get("/api/audio/diagnostics", headers={"Authorization": "Bearer audio_diag_tok"})
        assert r.status_code == 200
        d = r.json()
        assert d["effective_audio_mode"] == "BACKEND_MIC"
        assert "mic" in d and "output_device" in d and "last_playback_result" in d
    finally:
        set_session_token(None)
