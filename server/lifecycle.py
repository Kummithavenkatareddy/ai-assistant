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
    log_level: str = "warning",
    startup_timeout: float = 60.0,
) -> uvicorn.Server:
    """
    Spawns the FastAPI application on an internal background thread.
    Allows concurrent execution alongside SAM core services.
    """
    global _server_instance, _server_thread

    if _server_thread and _server_thread.is_alive():
        raise RuntimeError("Desktop API server is already running or still shutting down")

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

    exited = threading.Event()
    failures = []

    def _run():
        logger.info(f"[SERVER_LIFECYCLE] Starting desktop API server on http://{host}:{port}")
        try:
            server.run()
        except BaseException as exc:
            # Uvicorn can raise SystemExit on bind errors in its worker thread.
            failures.append(exc)
            logger.exception("[SERVER_LIFECYCLE] Desktop API server failed")
        finally:
            server.should_exit = True
            exited.set()
            logger.info("[SERVER_LIFECYCLE] Desktop API server thread exited.")

    thread = threading.Thread(target=_run, name="FastAPIServerThread", daemon=True)
    thread.start()
    _server_thread = thread

    deadline = time.monotonic() + startup_timeout
    while time.monotonic() < deadline:
        if exited.is_set() or server.should_exit:
            stop_server()
            raise RuntimeError("Desktop API startup failed; inspect the preceding lifespan/bind error") from (failures[0] if failures else None)
        # Uvicorn sets started only after successful lifespan and socket binding.
        if server.started:
            return server
        exited.wait(min(0.05, max(0.0, deadline - time.monotonic())))
    stop_server()
    raise TimeoutError(f"Desktop API did not become ready within {startup_timeout:g}s")


def stop_server() -> None:
    """Signals the background Uvicorn server to stop."""
    global _server_instance, _server_thread
    if _server_instance:
        logger.info("[SERVER_LIFECYCLE] Signaling server shutdown.")
        _server_instance.should_exit = True
    if _server_thread and _server_thread is not threading.current_thread():
        _server_thread.join(timeout=5.0)
    if not _server_thread or not _server_thread.is_alive():
        _server_instance = None
        _server_thread = None

