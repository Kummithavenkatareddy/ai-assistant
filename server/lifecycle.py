"""
Server Lifecycle Manager for SAM Desktop Integration.
Manages running the Uvicorn ASGI server in background threads or dedicated processes.
"""

import threading
import time
from typing import Optional
import uvicorn
from logs.logger import logger
from server.app import create_app
from server.auth import set_session_token

_server_instance: Optional[uvicorn.Server] = None
_server_thread: Optional[threading.Thread] = None


def start_server_in_thread(
    host: str = "127.0.0.1",
    port: int = 8765,
    token: Optional[str] = None,
    log_level: str = "warning"
) -> uvicorn.Server:
    """
    Spawns the FastAPI application on an internal background thread.
    Allows concurrent execution alongside SAM core services.
    """
    global _server_instance, _server_thread

    if token:
        set_session_token(token)

    app = create_app()
    config = uvicorn.Config(
        app=app,
        host=host,
        port=port,
        log_level=log_level,
        access_log=False,
    )
    server = uvicorn.Server(config)
    _server_instance = server

    def _run():
        logger.info(f"[SERVER_LIFECYCLE] Starting desktop API server on http://{host}:{port}")
        server.run()
        logger.info("[SERVER_LIFECYCLE] Desktop API server thread exited.")

    thread = threading.Thread(target=_run, name="FastAPIServerThread", daemon=True)
    thread.start()
    _server_thread = thread

    # Brief settle wait
    time.sleep(0.3)
    return server


def stop_server() -> None:
    """Signals the background Uvicorn server to stop."""
    global _server_instance
    if _server_instance and _server_instance.started:
        logger.info("[SERVER_LIFECYCLE] Signaling server shutdown.")
        _server_instance.should_exit = True

