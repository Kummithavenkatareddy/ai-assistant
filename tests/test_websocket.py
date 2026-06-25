import time
from fastapi.testclient import TestClient
from ws.server import app, assistant
from unittest.mock import patch

def test_websocket_lifecycle_and_events():
    """
    Validates that the assistant starts upon connection, routes events
    to the correct AssistantManager methods, and stops upon client disconnection.
    """
    with patch.object(assistant, 'start') as mock_start, \
         patch.object(assistant, 'stop') as mock_stop, \
         patch.object(assistant, 'trigger_startup_greeting') as mock_greeting, \
         patch.object(assistant, 'listen_and_process') as mock_listen, \
         patch.object(assistant, 'speak_text') as mock_speak, \
         patch.object(assistant, 'execute_last_intent') as mock_execute, \
         patch.object(assistant, 'process_text_pipeline') as mock_inject:
         
        client = TestClient(app)
        
        # Test connection starts the assistant
        with client.websocket_connect("/ws") as websocket:
            # Wait briefly for start task to invoke
            time.sleep(0.1)
            mock_start.assert_called_once()
            
            # Trigger LISTEN event
            websocket.send_json({"event": "LISTEN"})
            time.sleep(0.1)
            mock_listen.assert_called_once()
            
            # Trigger SPEAK event
            websocket.send_json({"event": "SPEAK", "data": {"text": "hello"}})
            time.sleep(0.1)
            mock_speak.assert_called_with("hello")
            
            # Trigger EXECUTE event
            websocket.send_json({"event": "EXECUTE"})
            time.sleep(0.1)
            mock_execute.assert_called_once()
            
            # Trigger INJECT_TEXT event
            websocket.send_json({"event": "INJECT_TEXT", "data": {"text": "Open Spotify"}})
            time.sleep(0.1)
            mock_inject.assert_called_with("Open Spotify")
            
        # Test disconnection stops the assistant
        time.sleep(0.1)
        mock_stop.assert_called_once()
