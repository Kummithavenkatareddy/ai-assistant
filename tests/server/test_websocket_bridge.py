"""
Unit and Integration Tests for SAM Desktop WebSocket Bridge.
Verifies:
- WebSocket handshake and INITIAL_STATE message.
- PING -> PONG heartbeat response.
- SUBMIT_COMMAND ingestion.
- Cross-thread EventBus broadcast forwarding to WebSocket clients.
- Session token authentication for WebSockets.
"""

import json
import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock, patch

from server.app import create_app
from server.ws import ws_manager
from server.auth import set_session_token
from core.event_bus import get_event_bus


@pytest.fixture
def ws_client():
    """Provides a fresh FastAPI test client configured for WebSocket testing."""
    set_session_token(None)
    app = create_app()
    with TestClient(app) as client:
        yield client
    set_session_token(None)


def test_websocket_handshake_receives_initial_state(ws_client):
    """Verifies that on connection, the client receives an INITIAL_STATE message."""
    with ws_client.websocket_connect("/ws") as websocket:
        data = websocket.receive_text()
        msg = json.loads(data)
        assert msg["type"] == "INITIAL_STATE"
        assert "state" in msg
        assert "timestamp" in msg


def test_websocket_ping_pong_heartbeat(ws_client):
    """Verifies PING message produces instant PONG response with timestamp."""
    with ws_client.websocket_connect("/ws") as websocket:
        # Discard handshake message
        _ = websocket.receive_text()

        # Send PING
        websocket.send_text(json.dumps({"type": "PING"}))
        data = websocket.receive_text()
        msg = json.loads(data)
        assert msg["type"] == "PONG"
        assert "timestamp" in msg


def test_websocket_submit_command(ws_client):
    """Verifies SUBMIT_COMMAND dispatches to UnifiedInputPipeline and returns COMMAND_ACCEPTED."""
    with patch("server.ws.get_unified_pipeline") as mock_get_pipeline:
        mock_pipeline = MagicMock()
        mock_pipeline.submit.return_value = "req_ws_999"
        mock_get_pipeline.return_value = mock_pipeline

        with ws_client.websocket_connect("/ws") as websocket:
            _ = websocket.receive_text()

            # Submit command
            cmd_payload = {
                "type": "SUBMIT_COMMAND",
                "text": "open spotify",
                "metadata": {"source": "REACT_TEST"}
            }
            websocket.send_text(json.dumps(cmd_payload))

            resp_raw = websocket.receive_text()
            resp = json.loads(resp_raw)
            assert resp["type"] == "COMMAND_ACCEPTED"
            assert resp["request_id"] == "req_ws_999"
            assert resp["text"] == "open spotify"
            mock_pipeline.submit.assert_called_once()


def test_websocket_event_bus_broadcast(ws_client):
    """Verifies EventBus dispatches are forwarded across thread to connected WebSocket client."""
    with ws_client.websocket_connect("/ws") as websocket:
        _ = websocket.receive_text()

        # Publish a USER_EVENT to EventBus
        bus = get_event_bus()
        bus.publish("USER_EVENT", {
            "type": "SAM_RESPONSE",
            "content": "I am opening Spotify for you.",
            "metadata": {"task_id": "task_123"}
        })

        # Client receives forwarded message
        resp_raw = websocket.receive_text()
        resp = json.loads(resp_raw)
        assert resp["type"] == "USER_EVENT"
        assert resp["sub_type"] == "SAM_RESPONSE"
        assert resp["content"] == "I am opening Spotify for you."
        assert resp["data"]["type"] == "SAM_RESPONSE"


def test_websocket_token_authentication():
    """Verifies WebSocket handshake enforces session token when configured."""
    set_session_token("ws_secret_9988")
    app = create_app()

    with TestClient(app) as client:
        # 1. Connection without token -> rejected with code 4001
        with pytest.raises(Exception):
            with client.websocket_connect("/ws") as ws:
                pass

        # 2. Connection with valid token query param -> accepted
        with client.websocket_connect("/ws?token=ws_secret_9988") as ws:
            data = ws.receive_text()
            assert json.loads(data)["type"] == "INITIAL_STATE"

    set_session_token(None)


def test_websocket_client_ready_handshake(ws_client):
    """Verifies CLIENT_READY triggers release_initial_greeting and replies with INITIAL_SNAPSHOT."""
    with patch("services.assistant_manager.get_assistant_manager") as mock_asst_getter, \
         patch("services.audio.audio_input_runtime.get_audio_input_runtime") as mock_air_getter:
        mock_asst = MagicMock()
        mock_asst.release_initial_greeting.return_value = "Hey! I'm Sam."
        mock_asst_getter.return_value = mock_asst

        mock_air = MagicMock()
        mock_air.is_listening = True
        mock_air.is_running = True
        mock_air._device_name = "Mock Mic"
        mock_air_getter.return_value = mock_air

        with ws_client.websocket_connect("/ws") as websocket:
            _ = websocket.receive_text()  # INITIAL_STATE

            websocket.send_text(json.dumps({"type": "CLIENT_READY"}))
            resp_raw = websocket.receive_text()
            resp = json.loads(resp_raw)

            assert resp["type"] == "INITIAL_SNAPSHOT"
            assert resp["initial_greeting_released"] is True
            assert "mic_status" in resp
            assert resp["mic_status"]["listening"] is True
            assert "conversation" in resp
            mock_asst.release_initial_greeting.assert_called_once_with(speak_tts=True)


def test_websocket_microphone_controls(ws_client):
    """Verifies SET_MIC_LISTENING and TOGGLE_MIC broadcast MIC_STATUS_CHANGED."""
    with patch("services.audio.audio_input_runtime.get_audio_input_runtime") as mock_air_getter:
        mock_air = MagicMock()
        mock_air.is_listening = False
        mock_air.is_running = True
        mock_air._device_name = "Mock Mic"
        mock_air_getter.return_value = mock_air

        with ws_client.websocket_connect("/ws") as websocket:
            _ = websocket.receive_text()  # INITIAL_STATE

            # 1. SET_MIC_LISTENING False
            websocket.send_text(json.dumps({"type": "SET_MIC_LISTENING", "enabled": False}))
            resp_raw = websocket.receive_text()
            resp = json.loads(resp_raw)
            assert resp["type"] == "MIC_STATUS_CHANGED"
            assert resp["listening"] is False
            assert resp["status"] == "MUTED"
            mock_air.set_listening.assert_called_with(False)

            # 2. TOGGLE_MIC
            mock_air.is_listening = True
            websocket.send_text(json.dumps({"type": "TOGGLE_MIC"}))
            resp_raw = websocket.receive_text()
            resp = json.loads(resp_raw)
            assert resp["type"] == "MIC_STATUS_CHANGED"
            assert resp["listening"] is True
            assert resp["status"] == "ON"
            mock_air.toggle_listening.assert_called_once()

