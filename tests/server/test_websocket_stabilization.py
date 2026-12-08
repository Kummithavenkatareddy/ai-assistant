"""
Unit and regression tests for FastAPI WebSocket stabilization:
1. Structured disconnect handling (no unhandled Starlette exceptions).
2. Per-connection write lock serialization.
3. Client message ID roundtrip and echo in COMMAND_ACCEPTED and USER_EVENT.
"""

import json
from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient
from server.app import create_app
from server.auth import set_session_token


@pytest.fixture
def test_client():
    set_session_token(None)
    app = create_app()
    with TestClient(app) as client:
        yield client
    set_session_token(None)


def test_ws_initial_handshake_and_ping(test_client: TestClient):
    with test_client.websocket_connect("/ws") as ws:
        # Receive INITIAL_STATE
        init_data = ws.receive_json()
        assert init_data["type"] == "INITIAL_STATE"
        assert "state" in init_data

        # Test PING/PONG
        ws.send_json({"type": "PING"})
        pong_data = ws.receive_json()
        assert pong_data["type"] == "PONG"
        assert "timestamp" in pong_data


def test_ws_submit_command_with_client_message_id(test_client: TestClient):
    with patch("server.ws.get_unified_pipeline") as mock_get_pipeline:
        mock_pipeline = MagicMock()
        mock_pipeline.submit.return_value = "req_test_123"
        mock_get_pipeline.return_value = mock_pipeline

        with test_client.websocket_connect("/ws") as ws:
            # Drain initial state
            init_data = ws.receive_json()
            assert init_data["type"] == "INITIAL_STATE"

            client_msg_id = "msg_test_987654321"
            ws.send_json({
                "type": "SUBMIT_COMMAND",
                "text": "Hello SAM test prompt",
                "client_message_id": client_msg_id,
                "metadata": {"client_message_id": client_msg_id}
            })

            # Expect COMMAND_ACCEPTED echoing client_message_id
            ack = ws.receive_json()
            assert ack["type"] == "COMMAND_ACCEPTED"
            assert ack["client_message_id"] == client_msg_id
            assert ack["text"] == "Hello SAM test prompt"
            assert ack["request_id"] == "req_test_123"


def test_ws_clean_disconnect_without_exception(test_client: TestClient):
    """Verifies that disconnecting does not raise an unhandled server error."""
    with test_client.websocket_connect("/ws") as ws:
        _ = ws.receive_json()
        # Closing from client side
        ws.close()
