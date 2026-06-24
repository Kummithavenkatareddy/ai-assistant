from fastapi import WebSocket
from logs.logger import logger

class WebSocketManager:
    """Manages WebSocket connections and broadcasts."""
    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.info(f"[WS] Client connected. Total active connections: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        logger.info(f"[WS] Client disconnected. Total active connections: {len(self.active_connections)}")

    async def broadcast(self, message: dict):
        """Broadcasts a JSON message to all active connections."""
        if not self.active_connections:
            return  # Fallback mode: discard messages if no client is connected
        
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception as e:
                logger.warning(f"[WS] Failed to send message, marking client for removal: {e}")
                disconnected.append(connection)
                
        # Clean up any failed connections
        for conn in disconnected:
            self.disconnect(conn)
