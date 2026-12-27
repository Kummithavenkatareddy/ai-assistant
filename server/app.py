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
    """Lifecycle manager for the FastAPI desktop server.

    Delegates all singleton construction and ordered startup to the canonical
    ``bootstrap.lifecycle`` module so that the composition root is not
    duplicated inside the server factory.
    """
    from bootstrap.lifecycle import startup, shutdown as bootstrap_shutdown  # noqa: PLC0415

    loop = asyncio.get_running_loop()
    app.state.execution_ready = False
    ws_manager.set_loop(loop)

    # Ordered startup: Config → Persistence → Security sweep (fail-closed)
    # → Durable queue recovery → Ready.
    runtime = await startup(adopt_existing=True)
    app.state.execution_ready = True
    app.state.runtime = runtime
    ws_manager.set_loop(loop)

    logger.info("[FASTAPI] SAM Desktop Backend Server started successfully.")
    try:
        yield
    finally:
        app.state.execution_ready = False
        ws_manager.clear_subscriptions()
        bootstrap_shutdown(runtime)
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
        token: Optional[str] = Query(None),
        session_id: Optional[str] = Query(None),
        client_role: Optional[str] = Query(None),
    ):
        connected = False
        try:
            connected = await ws_manager.connect(
                websocket,
                token=token,
                session_id=session_id,
                client_role=client_role,
            )
            if not connected:
                return

            while True:
                message = await websocket.receive()
                msg_type = message.get("type")
                if msg_type == "websocket.disconnect":
                    raise WebSocketDisconnect(message.get("code", 1000))

                if "text" in message and message["text"] is not None:
                    await ws_manager.handle_client_text_dispatch(websocket, message["text"])
                elif "bytes" in message and message["bytes"] is not None:
                    await ws_manager.handle_client_binary(websocket, message["bytes"])
        except WebSocketDisconnect:
            pass
        except Exception as e:
            logger.debug(f"[WS_ENDPOINT] Connection closed with error: {e}")
        finally:
            if connected:
                ws_manager.disconnect(websocket)

    return app


# Export default app instance
app = create_app()

