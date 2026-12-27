"""Focused Tests for Owner Launch Failure Hotfix: Readiness Probe, Profile B Routing, Honest Mic Defaults & Dashboard Fallback."""

from __future__ import annotations

import http.server
import json
import os
import socketserver
import threading
import time
from pathlib import Path

from services.audio.audio_input_runtime import AudioInputRuntime
from ui.launcher import (
    LauncherProcessLedger,
    build_backend_env,
    ensure_dashboard_available,
    probe_backend_health,
)


def _serve_json(status: int, body: object, *, route: str = "/health"):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != route:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
        def log_message(self, *args):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_probe_backend_health_classifies_all_failure_modes():
    # 1. Connection refused (closed ephemeral port)
    s = socketserver.TCPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    dead_port = s.server_address[1]
    s.server_close()
    assert probe_backend_health(f"http://127.0.0.1:{dead_port}", timeout=3.0)["phase"] == "connection_refused"

    # 2. HTTP 404 (the exact bug that caused timeout against /api/health!)
    srv, url = _serve_json(200, {"status": "ok"}, route="/api/health")
    try:
        assert probe_backend_health(url)["phase"] == "http_404"
    finally:
        srv.shutdown(); srv.server_close()

    # 3. HTTP 401/403
    srv, url = _serve_json(401, {"detail": "unauthorized"})
    try:
        assert probe_backend_health(url)["phase"] == "http_401_403"
    finally:
        srv.shutdown(); srv.server_close()

    # 4. HTTP 500
    srv, url = _serve_json(500, {"detail": "boom"})
    try:
        assert probe_backend_health(url)["phase"] == "http_5xx"
    finally:
        srv.shutdown(); srv.server_close()

    # 5. Non-JSON invalid payload
    srv, url = _serve_json(200, b"not-json")
    try:
        assert probe_backend_health(url)["phase"] == "invalid_payload"
    finally:
        srv.shutdown(); srv.server_close()

    # 6. Incompatible schema
    srv, url = _serve_json(200, {"hello": "world"})
    try:
        assert probe_backend_health(url)["phase"] == "incompatible_backend"
    finally:
        srv.shutdown(); srv.server_close()

    # 7. Initializing (execution_ready=False)
    srv, url = _serve_json(200, {"status": "ok", "execution_ready": False, "system_state": "STARTING", "version": "2.0.0"})
    try:
        assert probe_backend_health(url)["phase"] == "initializing"
    finally:
        srv.shutdown(); srv.server_close()

    # 8. Ready (execution_ready=True)
    srv, url = _serve_json(200, {"status": "ok", "execution_ready": True, "system_state": "IDLE", "version": "2.0.0", "uptime_seconds": 12.3})
    try:
        res = probe_backend_health(url)
        assert res["ready"] is True and res["phase"] == "ready"
    finally:
        srv.shutdown(); srv.server_close()


def test_build_backend_env_enforces_profile_b_and_privacy_defaults():
    env = build_backend_env(
        base_env={"SAM_LLM_MODE": "CLOUD", "SAM_ALLOW_CLOUD_FALLBACK": "1"},
        profile="B",
        ovms_port=8101,
        audio_mode="backend",
        token="secret_tok",
    )
    assert env["SAM_MODEL_PROFILE"] == "B"
    assert env["SAM_LLM_MODE"] == "LOCAL"
    assert env["SAM_LOCAL_ENDPOINT_MODE"] == "1"
    assert env["SAM_ALLOW_CLOUD_FALLBACK"] == "0"
    assert env["SAM_ALLOW_CLOUD_INFERENCE"] == "0"
    assert env["SAM_REASONING_BASE_URL"] == "http://127.0.0.1:8101/v1"
    assert env["SAM_VISION_BASE_URL"] == "http://127.0.0.1:8101/v1"
    assert env["SAM_UNIFIED_MODEL"] == "Qwen3-VL-4B-Instruct"
    assert env["SAM_PERCEPTION_ALLOW_CLOUD_VISION"] == "0"
    assert env["SAM_VISUAL_ESCALATION_ENABLED"] == "0"
    assert env["SAM_AUDIO_MODE"] == "BACKEND_MIC"
    assert env["SAM_AUTO_START_MIC"] == "0"
    assert env["SAM_AUTH_TOKEN"] == "secret_tok"


def test_audio_input_runtime_client_ingress_honest_startup_defaults(monkeypatch):
    monkeypatch.setenv("SAM_AUTO_START_MIC", "0")
    air = AudioInputRuntime(mode="CLIENT_INGRESS")
    assert air.start(mode="CLIENT_INGRESS") is True
    st = air.get_status()
    assert st["listening"] is False
    assert st["streaming"] is False
    assert st["frames_arriving"] is False
    assert st["status"] == "OFF"


def test_ensure_dashboard_available_serves_dist_when_dev_server_down(tmp_path):
    ledger = LauncherProcessLedger(tmp_path / "ledger.json")
    try:
        # Use definitely dead port so fallback static server starts cleanly
        live = ensure_dashboard_available(ledger, preferred_url="http://127.0.0.1:1")
        assert live.startswith("http://127.0.0.1:") and live != "http://127.0.0.1:1"
        import httpx
        r = httpx.get(live, timeout=2.0)
        assert r.status_code == 200 and "<html" in r.text.lower()
    finally:
        res = ledger.shutdown_owned(model_runtime_dir=tmp_path)
        assert res.get("dashboard") == "stopped_owned"
