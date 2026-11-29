"""
Unit and Integration Tests for SAM FastAPI Desktop API Server.
Verifies:
- /health endpoint status, state, and uptime.
- /api/commands submission through UnifiedInputPipeline.
- /api/system/telemetry metrics.
- /api/approvals/pending and /api/approvals/resolve workflows.
- Authentication token validation and loopback enforcement.
"""

import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock, patch

from server.app import create_app
from server.auth import set_session_token, get_session_token


@pytest.fixture
def client():
    """Provides a fresh FastAPI test client."""
    set_session_token(None)  # Loopback mode without token required
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    set_session_token(None)


def test_health_endpoint_returns_ok(client):
    """Verifies public loopback healthcheck returns status=ok and system state."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "system_state" in data
    assert "uptime_seconds" in data
    assert data["version"] == "2.0.0"


def test_submit_command_endpoint(client):
    """Verifies POST /api/commands ingests text command and returns request_id."""
    with patch("server.router.get_unified_pipeline") as mock_get_pipeline:
        mock_pipeline = MagicMock()
        mock_pipeline.submit.return_value = "req_test_1234"
        mock_get_pipeline.return_value = mock_pipeline

        payload = {
            "text": "what is the current weather?",
            "source": "REACT_DESKTOP",
            "metadata": {"test": True}
        }
        response = client.post("/api/commands", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["request_id"] == "req_test_1234"
        assert data["status"] == "SUBMITTED"
        mock_pipeline.submit.assert_called_once_with(
            source="REACT_DESKTOP",
            text="what is the current weather?",
            metadata={"test": True, "source": "REACT_DESKTOP"}
        )


def test_submit_empty_command_rejected(client):
    """Verifies POST /api/commands rejects empty command text with 400 Bad Request."""
    response = client.post("/api/commands", json={"text": "   "})
    assert response.status_code == 400
    assert "cannot be empty" in response.json()["detail"]


def test_system_telemetry_endpoint(client):
    """Verifies GET /api/system/telemetry returns CPU, RAM, disk, and state info."""
    response = client.get("/api/system/telemetry")
    assert response.status_code == 200
    data = response.json()
    assert "cpu_percent" in data
    assert "memory_percent" in data
    assert "memory_used_mb" in data
    assert "memory_total_mb" in data
    assert "system_state" in data


def test_authentication_token_enforcement():
    """Verifies that when a session token is set, unauthorized requests receive 401."""
    set_session_token("secret_token_abc123")
    app = create_app()

    with TestClient(app) as auth_client:
        # 1. Request without token -> 401
        res_unauth = auth_client.get("/api/system/telemetry")
        assert res_unauth.status_code == 401

        # 2. Request with invalid token -> 401
        res_bad = auth_client.get(
            "/api/system/telemetry",
            headers={"X-Session-Token": "wrong_token"}
        )
        assert res_bad.status_code == 401

        # 3. Request with valid header token -> 200
        res_ok = auth_client.get(
            "/api/system/telemetry",
            headers={"X-Session-Token": "secret_token_abc123"}
        )
        assert res_ok.status_code == 200

        # 4. Request with valid query parameter token -> 200
        res_query_ok = auth_client.get("/api/system/telemetry?token=secret_token_abc123")
        assert res_query_ok.status_code == 200

    set_session_token(None)


def test_resolve_approval_without_pending(client):
    """Verifies POST /api/approvals/resolve reports NOT_FOUND when no approval is active."""
    with patch("interaction.pending.confirmation_manager.get_confirmation_manager") as mock_cm:
        mock_cm.return_value.get_pending.return_value = None
        payload = {
            "decision": "APPROVED",
            "user_id": "operator_alice"
        }
        response = client.post("/api/approvals/resolve", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is False
        assert data["status"] == "NOT_FOUND"


def test_microphone_endpoints(client):
    """Verifies GET and POST /api/audio/microphone endpoints."""
    with patch("services.audio.audio_input_runtime.get_audio_input_runtime") as mock_air_getter:
        mock_air = MagicMock()
        mock_air.is_listening = True
        mock_air.is_running = True
        mock_air._device_name = "Realtek High Definition Audio"
        mock_air_getter.return_value = mock_air

        # 1. GET status
        res = client.get("/api/audio/microphone")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "ON"
        assert data["listening"] is True
        assert data["streaming"] is True
        assert data["device_name"] == "Realtek High Definition Audio"

        # 2. POST disable
        mock_air.is_listening = False
        res = client.post("/api/audio/microphone", json={"listening": False})
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "MUTED"
        assert data["listening"] is False
        mock_air.set_listening.assert_called_with(False)

        # 3. POST toggle
        mock_air.is_listening = True
        res = client.post("/api/audio/microphone", json={"action": "toggle"})
        assert res.status_code == 200
        mock_air.toggle_listening.assert_called_once()

