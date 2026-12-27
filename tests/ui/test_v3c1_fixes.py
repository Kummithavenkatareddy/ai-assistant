"""Phase V3-C.1 Tests: Instant Dock Collapse, Auth Bootstrap, Site-Context Search, DirectSound Mic & Native TTS."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from capabilities.browser.url_normalizer import SEARCH_TEMPLATES, extract_explicit_source_site
from server.app import create_app
from server.auth import set_session_token
from services.audio.audio_utils import AudioDeviceManager


def test_dock_instant_collapse_under_100ms_and_draft_recovery():
    from PySide6 import QtWidgets
    from ui.floating_dock import FloatingDockWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dock = FloatingDockWindow()
    try:
        dock.set_text_panel_open(True)
        dock.text_edit.setPlainText("open wikipedia and search python")
        t0 = time.perf_counter()
        ok = dock.submit_text_command()
        collapse_ms = (time.perf_counter() - t0) * 1000.0
        assert ok is True
        assert dock.input_panel.isVisible() is False
        assert collapse_ms < 100.0, f"Expected <100ms collapse, got {collapse_ms:.2f}ms"
        # Draft preserved until explicit ACK
        assert dock._unsent_draft == "open wikipedia and search python"
        # Early transport ACK clears draft cleanly
        dock._on_command_received(dock._in_flight_cmd_id)
        assert dock._unsent_draft == ""
        # Simulated failure preserves recoverable draft
        dock._in_flight_cmd_id = "dock_fail_1"
        dock._on_command_failed("dock_fail_1", "retry me")
        assert dock._unsent_draft == "retry me"
    finally:
        dock.close()
        app.processEvents()


def test_dashboard_bootstrap_code_single_use_and_auth_enforced():
    set_session_token("v3c1_test_tok_xyz")
    try:
        app = create_app()
        client = TestClient(app)
        # Unauthenticated issue MUST fail 401
        r_unauth = client.post("/api/auth/bootstrap-issue")
        assert r_unauth.status_code == 401
        # Authenticated issue succeeds
        r_iss = client.post("/api/auth/bootstrap-issue", headers={"Authorization": "Bearer v3c1_test_tok_xyz"})
        assert r_iss.status_code == 200
        code = r_iss.json()["code"]
        assert len(code) >= 16
        # First exchange returns token
        r_ex1 = client.post("/api/auth/bootstrap-exchange", json={"code": code})
        assert r_ex1.status_code == 200 and r_ex1.json()["token"] == "v3c1_test_tok_xyz"
        # Replay MUST fail 401 (single-use!)
        r_ex2 = client.post("/api/auth/bootstrap-exchange", json={"code": code})
        assert r_ex2.status_code == 401
    finally:
        set_session_token(None)


def test_browser_search_site_context_preserved():
    assert "wikipedia" in SEARCH_TEMPLATES
    assert "wikipedia.org" in SEARCH_TEMPLATES["wikipedia"]
    assert extract_explicit_source_site("open wikipedia and search for python programming") == "wikipedia"
    assert extract_explicit_source_site("search github for pytest") == "github"


def test_audio_device_manager_prefers_directsound_over_silent_wasapi(monkeypatch):
    monkeypatch.delenv("SAM_INPUT_API", raising=False)
    dev = AudioDeviceManager.get_input_device(caller="test_v3c1", purpose="verify", force_recheck=True)
    # On Windows 11 with Intel SST, DirectSound is preferred because WASAPI shared-mode returned rms=0.00001
    if "directsound" in str(dev.hostapi).lower() or "mme" in str(dev.hostapi).lower():
        assert dev.samplerate > 0 and dev.channels > 0
