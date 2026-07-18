import time
from fastapi.testclient import TestClient
from ws.server import app, assistant
from unittest.mock import patch

def test_websocket_lifecycle_and_events():
    """
    Validates that the assistant triggers greeting upon connection, routes events
    to the correct AssistantManager methods, and does not couple start/stop lifecycle to ws.
    """
    with patch.object(assistant, 'start') as mock_start, \
         patch.object(assistant, 'stop') as mock_stop, \
         patch.object(assistant, 'trigger_startup_greeting') as mock_greeting, \
         patch.object(assistant, 'listen_and_process') as mock_listen, \
         patch.object(assistant, 'speak_text') as mock_speak, \
         patch.object(assistant, 'execute_last_intent') as mock_execute, \
         patch.object(assistant, 'process_text_pipeline') as mock_inject:
         
        client = TestClient(app)
        
        # Test connection triggers startup greeting (instead of starting the service)
        with client.websocket_connect("/ws") as websocket:
            # Wait briefly for start task to invoke
            for _ in range(20):
                if mock_greeting.call_count == 1:
                    break
                time.sleep(0.05)
            mock_greeting.assert_called_once()
            mock_start.assert_not_called()
            
            # Trigger LISTEN event
            websocket.send_json({"event": "LISTEN"})
            for _ in range(20):
                if mock_listen.call_count == 1:
                    break
                time.sleep(0.05)
            mock_listen.assert_called_once()
            
            # Trigger SPEAK event
            websocket.send_json({"event": "SPEAK", "data": {"text": "hello"}})
            for _ in range(20):
                if mock_speak.call_count == 1:
                    break
                time.sleep(0.05)
            mock_speak.assert_called_with("hello")
            
            # Trigger EXECUTE event
            websocket.send_json({"event": "EXECUTE"})
            for _ in range(20):
                if mock_execute.call_count == 1:
                    break
                time.sleep(0.05)
            mock_execute.assert_called_once()
            
            # Trigger INJECT_TEXT event
            websocket.send_json({"event": "INJECT_TEXT", "data": {"text": "Open Spotify"}})
            for _ in range(20):
                if mock_inject.call_count == 1:
                    break
                time.sleep(0.05)
            mock_inject.assert_called_with("Open Spotify")
            
        # Test disconnection does not stop the assistant
        time.sleep(0.1)
        mock_stop.assert_not_called()
