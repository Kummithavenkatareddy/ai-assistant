"""
SAM Desktop API and WebSocket Server Package.
"""

from server.app import create_app, app
from server.lifecycle import start_server_in_thread, stop_server
from server.auth import set_session_token, get_session_token

__all__ = [
    "create_app",
    "app",
    "start_server_in_thread",
    "stop_server",
    "set_session_token",
    "get_session_token",
]

