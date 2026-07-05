# Architecture Specification v2.0 (Buddy AI Assistant)

This document provides the definitive architectural blueprint of the Buddy AI Assistant. It reverse-engineers the application's components, startup lifecycle, and component ownership directly from the actual implementation.

---

## 1. Startup Lifecycle

The startup sequence of Buddy is deterministic, starting from the developer's execution of `main.py` until the assistant enters an active listening and greeting state. Below is a detailed mapping of every stage in this lifecycle.

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant Main as main.py
    participant AM as AssistantManager
    participant DCM as DesktopContextManager
    participant WWS as WakeWordSupervisor
    participant PE as ProactiveEngine
    participant WS as FastAPI WS Server
    participant Tray as TrayService
    participant Client as Frontend Client (WS)

    Dev->>Main: python main.py
    Note over Main: Loads .env & imports ws.server:assistant
    Main->>AM: assistant.start()
    
    rect rgb(200, 220, 240)
        Note over AM: Initialize core subsystems
        AM->>DCM: get_desktop_context_manager().start()
        Note over DCM: Spawns DesktopContextPollingThread
        AM->>DCM: subscribe(EpisodicMemoryManager)
    end

    rect rgb(220, 240, 200)
        Note over AM: Initialize Wake Word Detection
        AM->>WWS: Instantiate & start()
        Note over WWS: Spawns AssistantLoopThread & WakeWordSupervisorMonitor
    end

    rect rgb(240, 220, 200)
        Note over AM: Initialize Attention Engine
        AM->>PE: start()
        Note over PE: Spawns ProactiveEngineThread
    end

    Main->>WS: Spawn UvicornServerThread (FastAPI + uvicorn)
    Note over WS: Lifespan runs event_broadcaster_task & HealthCheckThread
    
    Main->>Tray: Instantiate & start()
    Note over Tray: Blocks Main Thread on pystray.Icon.run()
    
    Client->>WS: WebSocket Connect (/ws)
    WS->>AM: trigger_startup_greeting()
    Note over AM: Spawns StartupGreetingThread
    AM->>Client: Emit STARTUP_GREETING & SESSION_ANALYZED
    AM->>Client: TTS Greeting Playback & Enter Conversation Mode
```

### Stage-by-Stage Breakdown

#### 1. Entry Point (`main.py`)
* **File**: [main.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/main.py)
* **Classes/Functions**: `main()`
* **Thread**: Main Thread
* **Execution**: 
  - Imports `sys`, `logs.logger`, `services.assistant_manager.AssistantManager`, and `services.tray_service.TrayService`.
  - Executes `from ws.server import assistant` which instantiates the singleton `AssistantManager`.
  - Calls `assistant.start()` to spin up core services.
* **Failure Handling**: Standard exception logs. If database or library loads fail during import, the process terminates immediately with an error exit code.

#### 2. Environment & Config Loading
* **File**: [services/config_manager.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/services/config_manager.py), `main.py`
* **Classes/Functions**: `ConfigManager`
* **Thread**: Main Thread
* **Execution**:
  - The dotenv file `.env` is loaded by python-dotenv (implicit environment lookup) on import of provider gateways.
  - `ConfigManager(config_dir="config")` is instantiated inside `AssistantManager.__init__()`. It loads `config/settings.json` and `config/apps.json` using standard JSON files read.
* **Failure Handling**: Fallback settings are loaded in memory if configuration files are missing or malformed.

#### 3. Core Subsystem Initialization
* **File**: [services/assistant_manager.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/services/assistant_manager.py)
* **Classes/Functions**: `AssistantManager.__init__()`
* **Thread**: Main Thread
* **Dependencies**:
  - `ConfigManager` loads settings.
  - `WakeWordService` initializes detector hooks.
  - `SpeechService` initializes pyaudio hooks and loads the faster-whisper `WhisperModel` on CPU in `int8` format (utilizing the model size key `WHISPER_MODEL_SIZE` from settings).
  - `ActionExecutor` maps intent executors and loads permissions via `get_permission_manager()`.
  - `LifecycleManager` initializes the inactive state status.
  - `ProactiveEngine` initializes the attention scorer and loads feedback learning thresholds from `logs/proactive_learning.json`.
  - `ProjectTracker` tracks directory names.
* **Failure Handling**: If the Whisper model fails to load, `whisper_model` is set to `None`, logging an error, and the startup continues in a degraded state (verified in background health checks).

#### 4. Desktop Context Startup
* **File**: [core/desktop_context_manager.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/core/desktop_context_manager.py)
* **Classes/Functions**: `DesktopContextManager.start()`, `get_desktop_context_manager()`
* **Thread**: Spawns `DesktopContextPollingThread` (daemonic).
* **Execution**:
  - `assistant.start()` calls `desktop_mgr.start()`.
  - Spawns `DesktopContextPollingThread` which calls `ctypes.windll.ole32.CoInitialize(None)` to initialize COM interfaces.
  - Polls foreground window HWND, browser URLs (via UI Automation CLSID `{ff48dba4-ae3c-4f71-947b-965025990d76}`), VS Code title tags, Explorer folder paths, Spotify song titles, and system specifications (CPU, RAM, Battery, Network status) every 1000ms.
  - Registers the episodic memory subscriber callback: `desktop_mgr.subscribe(get_episodic_memory_manager().handle_context_changed)`.
* **Failure Handling**: Catches internal OLE and UI Automation exceptions, logging them to debug, and continues polling.

#### 5. Wake Word Supervisor & Threads
* **File**: [wakeword/supervisor.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/wakeword/supervisor.py), [services/assistant_manager.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/services/assistant_manager.py)
* **Classes/Functions**: `WakeWordSupervisor`, `AssistantManager._run_loop`
* **Threads**: Spawns `AssistantLoopThread` (managed worker) and `WakeWordSupervisorMonitor` (health checker).
* **Execution**:
  - Initializes `WakeWordSupervisor(self._run_loop)` and calls `.start()`.
  - `_start_thread()` starts `AssistantLoopThread` running `AssistantManager._run_loop()`.
  - Spawns `WakeWordSupervisorMonitor` checking thread liveness every 5.0 seconds. If dead, it performs an exponential backoff sleep (max 30s) and attempts to recreate the loop thread.
* **Failure Handling**: Maximum of 5 consecutive crashes enters a `DEGRADED` supervisor state.

#### 6. Attention / Proactive Engine Startup
* **File**: [core/proactive_engine.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/core/proactive_engine.py)
* **Classes/Functions**: `ProactiveEngine.start()`
* **Thread**: Spawns `ProactiveEngineThread` (daemonic).
* **Execution**:
  - Spawns `ProactiveEngineThread` running `_run_loop()`.
  - Runs evaluation loop every 5.0 seconds checking for deterministic alerts (battery, network offline, CPU) and throttles general LLM-based proactivity checks to once every 120 seconds.
* **Failure Handling**: Safe catch-all exceptions blocks.

#### 7. FastAPI Web Server
* **File**: [ws/server.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/ws/server.py)
* **Classes/Functions**: `lifespan(app)` context manager, `run_server()`
* **Thread**: Spawns `UvicornServerThread` (daemonic).
* **Execution**:
  - Main thread starts `UvicornServerThread` running `uvicorn.run("ws.server:app", host="0.0.0.0", port=8000)`.
  - The `lifespan` context manager calls `set_loop(asyncio.get_running_loop())`.
  - Creates the asyncio task `event_broadcaster_task()` to consume from `event_queue` and write to active WebSockets.
  - Spawns `HealthCheckThread` which checks database structures, Whisper loading, Ollama ping, and Gemini credentials.
* **Failure Handling**: If port 8000 is occupied, logs the traceback and startup terminates.

#### 8. System Tray Activation
* **File**: [services/tray_service.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/services/tray_service.py)
* **Classes/Functions**: `TrayService.start()`
* **Thread**: Main Thread
* **Execution**:
  - Main thread instantiates `TrayService(assistant)` and calls `tray.start()`.
  - Calls `self.icon.run()` which starts the native Windows event queue handler. This blocks the main thread, keeping the process alive.

#### 9. Frontend Connection & Greeting
* **File**: [ws/server.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/ws/server.py), [services/assistant_manager.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/services/assistant_manager.py)
* **Classes/Functions**: `websocket_endpoint()`, `trigger_startup_greeting()`
* **Thread**: Spawns `StartupGreetingThread` (one-shot).
* **Execution**:
  - User opens the React client which establishes connection to `ws://localhost:8000/ws`.
  - If it is the first connection, it triggers `assistant.trigger_startup_greeting()`.
  - Spawns `StartupGreetingThread` running `_run_startup_greeting()` which:
    - Gathers system context (uptime, CPU, RAM, battery, network).
    - Resolves active workspace details.
    - Loads the previous session summary.
    - Emits events and generates greeting text via `GreetingEngine`.
    - Asynchronously speaks the greeting via the TTS queue and transitions to `Conversation Mode`.

---

## 2. Component Ownership

Every system component has a distinct owner and designated lifetime scope, mapped as follows:

| Subsystem Component | Owner / Manager Class | Lifetime Scope | Native Thread Identifier |
| :--- | :--- | :--- | :--- |
| **System Tray Icon** | `TrayService` | Matches application runtime (blocks Main Thread) | `MainThread` (Blocks on pystray loop) |
| **Lifecycle Broker** | `LifecycleManager` | Instantiated in `AssistantManager`; active on session | `MainThread` |
| **Web Server App** | `FastAPI` / `uvicorn` | Daemonic runtime | `UvicornServerThread` |
| **Wake Word Detector** | `WakeWordService` / `WakeWordDetector` | Active while assistant session is running | `AssistantLoopThread` |
| **Supervisor Daemon** | `WakeWordSupervisor` | Active while assistant session is running | `WakeWordSupervisorMonitor` |
| **Perception (VAD / STT)** | `SpeechService` / `listen.py` | Transient (invoked during LISTENING state) | `AssistantLoopThread` (pyaudio streaming) |
| **Microphone Locker** | `audio_lock.py` | Transient context manager | `AssistantLoopThread` / `KeywordFallbackThread` |
| **Speech Worker (TTS)** | `SpeechWorker` | Singleton (created on boot, runs loop) | `SpeechWorkerThread` |
| **Attention Engine** | `ProactiveEngine` | Spun up during assistant session | `ProactiveEngineThread` |
| **Context Collector** | `DesktopContextManager` | Active while assistant session is running | `DesktopContextPollingThread` |
| **Memory Database** | `MemoryManager` / `_DB` | Shared Singleton | Instantiated on `MainThread`, accessed across threads |
| **Episodic Logger** | `EpisodicMemoryManager` | Session scope | Commits spawn `CommitEpisodeThread` |
| **Planner & Router** | `ConversationManager` | Active during conversation mode | `AssistantLoopThread` / `UvicornServerThread` |
| **Action Executor** | `ActionExecutor` | Command evaluation scope | `AssistantLoopThread` (sequential execution) |
| **AI provider Factory** | `ai/gateway.py` | Contextual gateway wrapper | Executes on calling thread |
