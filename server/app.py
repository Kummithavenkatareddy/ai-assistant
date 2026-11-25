"""
FastAPI Application Factory for SAM Desktop Backend.
Provides CORS configuration, lifespan events, REST routes, and WebSocket endpoints.
"""

import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from typing import Optional

from logs.logger import logger
from server.router import router
from server.ws import ws_manager


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifecycle manager for the FastAPI desktop server."""
    loop = asyncio.get_running_loop()
    app.state.execution_ready = False
    ws_manager.set_loop(loop)

    # Recovery queries tables owned by TaskStateStore, including on a fresh install.
    from core.task_state_store import get_task_state_store
    get_task_state_store()

    # Execute deterministic startup crash recovery sweep across trusted approval & attempt state
    try:
        from security.approval_manager import get_approval_manager
        am = get_approval_manager()
        sweep_stats = am.startup_crash_recovery_sweep()
        logger.info(f"[FASTAPI] Startup crash recovery sweep completed: {sweep_stats}")
    except Exception as exc:
        logger.error("Trusted recovery failed; execution startup refused")
        raise RuntimeError("Trusted recovery failed") from exc

    from core.orchestrator import get_orchestrator
    orchestrator = get_orchestrator()
    await asyncio.to_thread(orchestrator.recover_durable_queue)
    app.state.execution_ready = True

    logger.info("[FASTAPI] SAM Desktop Backend Server started successfully.")
    try:
        yield
    finally:
        app.state.execution_ready = False
        orchestrator.get_scheduler().shutdown(wait=False)
        logger.info("[FASTAPI] SAM Desktop Backend Server shutting down; active work remains durable.")


def create_app() -> FastAPI:
    """Factory creating and configuring the desktop FastAPI application."""
    app = FastAPI(
        title="SAM AI Assistant — Desktop Integration API",
        version="2.0.0",
        description="FastAPI + WebSocket bridge powering the Tauri 2 React desktop interface.",
        lifespan=lifespan,
    )

    # Scoped CORS middleware allowing Vite dev server and Tauri native webview origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:1420",
            "http://127.0.0.1:1420",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ],
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|tauri\.localhost)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Mount REST routes
    app.include_router(router)

    # Mount WebSocket endpoint
    @app.websocket("/ws")
    async def websocket_endpoint(
        websocket: WebSocket,
        token: Optional[str] = Query(None)
    ):
        try:
            connected = await ws_manager.connect(websocket, token=token)
            if not connected:
                return

            while True:
                message = await websocket.receive()
                msg_type = message.get("type")
                if msg_type == "websocket.disconnect":
                    raise WebSocketDisconnect(message.get("code", 1000))

                if "text" in message and message["text"] is not None:
                    await ws_manager.handle_client_message(websocket, message["text"])
                elif "bytes" in message and message["bytes"] is not None:
                    await ws_manager.handle_client_binary(websocket, message["bytes"])
        except WebSocketDisconnect:
            pass
        except Exception as e:
            logger.debug(f"[WS_ENDPOINT] Connection closed with error: {e}")
        finally:
            ws_manager.disconnect(websocket)

    return app


# Export default app instance
app = create_app()

