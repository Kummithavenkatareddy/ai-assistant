# Network Architecture & WebSocket Protocol

This document details the communication channels, API endpoints, WebSocket messages schema, and reconnection mechanisms of the Buddy AI Assistant.

---

## 1. Network Interface Topology

Buddy uses FastAPI to establish a local server (port 8000), which supports both REST API endpoints for diagnostics and a persistent WebSocket channel for full bidirectional telemetry with the React frontend.

```mermaid
sequenceDiagram
    autonumber
    actor Client as React Frontend Client
    participant Server as FastAPI server (ws/server.py)
    participant Manager as WebSocketManager
    participant AM as AssistantManager

    Client->>Server: HTTP GET /health
    Server-->>Client: Returns JSON diagnostics payload (services health)

    Client->>Server: WebSocket Connect /ws
    Server->>Manager: connect(websocket)
    Note over Manager: Stores active connection handle
    
    rect rgb(200, 240, 200)
        Server->>Client: Send initial preferences (e.g. VISION_PROVIDER_CHANGED)
        Server->>AM: trigger_startup_greeting()
    end

    loop Persistent Session
        Client->>Server: JSON Event Request (LISTEN, INJECT_TEXT, FETCH_MEMORIES)
        Server->>AM: Dispatches task asynchronously via asyncio.to_thread
        AM->>Server: Emits state events (THINKING, EXECUTING, SPEAKING, IDLE)
        Server->>Manager: broadcast(event)
        Manager-->>Client: WebSocket JSON payload
    end

    Client->>Server: Connection Disconnect
    Server->>Manager: disconnect(websocket)
    alt No connections active
        Server->>AM: Set system state to IDLE
    end
```

---

## 2. API Endpoint Specification

### 1. HTTP REST Endpoints

#### GET `/health`
* **Purpose**: Returns real-time diagnostic checks for internal models, SQLite databases, and API keys.
* **Payload Format**:
```json
{
  "status": "READY | DEGRADED | FAILED | CONNECTING",
  "services": {
    "memory.db": "ok | error message",
    "contacts.db": "ok | error message",
    "vad": "ok | error message",
    "whisper": "ok | missing",
    "ollama": "ok | offline",
    "gemini": "ok | missing_key"
  },
  "errors": [],
  "warnings": [],
  "wakeword_running": true,
  "microphone_available": true,
  "audio_frames_received": 1024,
  "vad_active": false,
  "websocket_connected": true,
  "supervisor": {
    "status": "RUNNING",
    "crash_count": 0,
    "consecutive_crashes": 0,
    "uptime_sec": 3600.0,
    "last_crash_reason": null
  },
  "wakeword_diagnostics": {
    "neural_checks": 120,
    "amplitude_avg": 0.045
  }
}
```

---

## 3. WebSocket Event Schema

### 1. Client-to-Server Requests

These JSON structures are sent by the React client over `/ws`:

* **`LISTEN`**: Triggers manual microphone VAD audio capture.
* **`SPEAK`**: Speaks enqueued text (`{"text": "message"}`).
* **`EXECUTE`**: Re-executes the last intent.
* **`INJECT_TEXT`**: Processes written input (`{"text": "command text"}`).
* **`SUGGESTION_ACCEPTED`**: User accepts a proactive alert.
* **`SUGGESTION_DISMISSED`**: User rejects a proactive alert.
* **`FETCH_MEMORIES`**: Requests list of working memories and session summaries.
* **`ADD_MEMORY`**: Creates new working memory card:
  `{"content": "fact", "project_name": "global", "importance": 5.0}`
* **`EDIT_MEMORY`**: Modifies a memory: `{"id": 1, "content": "updated fact"}`
* **`DELETE_MEMORY`**: Removes a memory: `{"id": 1}`
* **`PIN_MEMORY`**: Pins/Unpins a memory card: `{"id": 1, "is_pinned": true}`
* **`FETCH_PROJECTS`**: Requests registered projects and associated tasks.
* **`SET_ACTIVE_PROJECT`**: Selects current project: `{"name": "project_name"}`
* **`ADD_PROJECT_TASK`**: Adds a task: `{"project_name": "name", "task_text": "text"}`
* **`TOGGLE_PROJECT_TASK`**: Completes/Reopens a task: `{"id": 1}`
* **`DELETE_PROJECT_TASK`**: Removes a project task: `{"id": 1}`
* **`SET_VISION_PROVIDER`**: Swaps vision providers: `{"provider": "gemini | local"}`
* **`CAPTURE_SCREEN_MANUALLY`**: Captures screen region/monitor:
  `{"question": "query", "capture_type": "primary", "bbox": [0,0,100,100]}`

### 2. Server-to-Client Broadcasts

These JSON structures are emitted from `ws/events.py` via `manager.broadcast()`:

* **`VISION_PROVIDER_CHANGED`**: `{"provider": "gemini"}`
* **`MEMORIES_LIST`**: Returns lists of working memories and summaries.
* **`PROJECTS_LIST`**: Returns lists of projects and active task items.
* **`THINKING`**: `{"text": "input text", "source": "rule_engine | ollama"}`
* **`SPEAKING`**: `{"text": "spoken response text"}`
* **`EXECUTING`**: `{"action": "intent action name"}`
* **`GOAL_UPDATED`**: Returns the complete `ExecutiveAgent` state values block.
* **`PROACTIVE_SUGGESTION`**: Emits a proactive suggestion text card.
* **`SUGGESTION_ACCEPTED`** / `SUGGESTION_DISMISSED`: Confirmations.
* **`IDLE`**: Enters background waiting state.

---

## 4. Reconnect & Synchronization Dynamics

1. **State Synchronization**:
   - When the websocket client connects, the server immediately pushes the currently active vision provider preference configuration.
   - If it is the **first active connection** (`len(active_connections) == 1`), the server triggers the asynchronous startup greeting.
   - For secondary connections, the server emits the `"IDLE"` event.
   - Upon connection, the React frontend is responsible for immediately requesting fresh lists by sending `FETCH_MEMORIES` and `FETCH_PROJECTS` frames to update client state.
2. **Termination Cleanups**:
   - If the React client page is closed or experiences network drops, `FastAPI` handles `WebSocketDisconnect`.
   - The connection is cleanly removed from `manager.active_connections`.
   - If the connection pool reaches `0`, the assistant transitions back to an `IDLE` state to stop any active pipeline threads and release locks.
