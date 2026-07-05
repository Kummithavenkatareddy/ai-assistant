# Concurrency & Threading Model

This document specifies the thread architecture of the Buddy AI Assistant. It maps every background thread, its synchronization primitives, shared resources, communication channels, and potential race conditions.

---

## 1. Concurrency Architecture

Buddy runs a multi-threaded architecture to separate high-overhead operations (like polling, speech recognition, speech synthesis, and database operations) from the main user interface.

```mermaid
graph TD
    subgraph Process [Buddy Process]
        Main[Main Thread: pystray tray UI]
        Uvicorn[UvicornServerThread: FastAPI]
        Loop[AssistantLoopThread: WW & VAD]
        Monitor[WakeWordSupervisorMonitor]
        Context[DesktopContextPollingThread]
        Speech[SpeechWorkerThread: TTS Engine]
        Proactive[ProactiveEngineThread: Attention]
        Health[HealthCheckThread: Diagnostic script]
        Greeting[StartupGreetingThread: Greeting runner]
        Commit[CommitEpisodeThread: DB writes]
        Fallback[Keyword Fallback Thread: sr.Recognizer]
    end

    Main -->|Spawns| Uvicorn
    Main -->|Launches| Loop
    Loop -.->|Monitored by| Monitor
    Loop -.->|Acquires| Lock[audio_device_lock]
    Fallback -.->|Acquires| Lock
    Context -.->|COM Initialization| CO[CoInitialize]
    Speech -->|Uses| Queue[TTS speech queue]
    Uvicorn -->|Spawns| Health
    Uvicorn -->|WS Connection| Greeting
    Loop -->|Commit| Commit
```

---

## 2. Thread Profiles

### 1. Main Thread
* **Purpose**: Native OS window handle and tray icon event loop container.
* **Owner**: Python runtime / `TrayService`.
* **Creation Point**: Process launch.
* **Stop Condition**: Selecting "Quit" in the system tray menu (`TrayService.on_quit`), which terminates the pystray loop and exits the process.
* **Shared Resources**: Config data, AssistantManager state.
* **Synchronization**: None directly. Blocks on `pystray.Icon.run()`.
* **Communication**: Triggers Tkinter window UI thread callbacks on settings or log selection.
* **Expected Lifetime**: Matches process runtime.

### 2. UvicornServerThread
* **Purpose**: Runs the Uvicorn web server to host FastAPI endpoints and WebSockets.
* **Owner**: `main.py`
* **Creation Point**: Inside `main.py:main()` function before starting system tray.
* **Stop Condition**: Process termination.
* **Shared Resources**: WebSocket connection pools, health status dictionary.
* **Synchronization**: Asyncio event loop tasks.
* **Communication**: Broadcasts websocket event payloads from `event_queue`.
* **Expected Lifetime**: Matches process runtime.

### 3. AssistantLoopThread
* **Purpose**: Coordinates wake word detection and speech listening loops.
* **Owner**: `WakeWordSupervisor` / `AssistantManager`.
* **Creation Point**: Spelled out in `AssistantManager.start()` which runs the supervisor.
* **Stop Condition**: `AssistantManager.stop()` sets `self._running = False` which breaks the loop on the next iteration.
* **Shared Resources**: Microphone input stream, pyaudio devices.
* **Synchronization**: Acquires the global `audio_device_lock` during wake-word detection.
* **Communication**: Invokes `listen_and_process()` which sends text commands to the `ConversationManager`.
* **Expected Lifetime**: Lifetime of the active assistant session.

### 4. WakeWordSupervisorMonitor
* **Purpose**: Heartbeat monitor checking if `AssistantLoopThread` is alive and active.
* **Owner**: `WakeWordSupervisor`.
* **Creation Point**: Inside `WakeWordSupervisor.start()`.
* **Stop Condition**: Supervisor shutdown (`WakeWordSupervisor.stop()`).
* **Shared Resources**: Supervisor health state indicators.
* **Synchronization**: Uses `self._lock` (thread Lock) to read/write supervisor status safely.
* **Communication**: Logs status reports.
* **Expected Lifetime**: Active while the assistant session is running.

### 5. ProactiveEngineThread
* **Purpose**: Runs proactive observations checks on desktop metrics to determine when to speak.
* **Owner**: `ProactiveEngine`.
* **Creation Point**: Inside `ProactiveEngine.start()`.
* **Stop Condition**: Engine shutdown (`ProactiveEngine.stop()`).
* **Shared Resources**: Desktop context dictionary, proactive learning file (`logs/proactive_learning.json`).
* **Synchronization**: Uses `self._lock` (thread Lock) to read/write suggestion cooldown times.
* **Communication**: Triggers `speak_initiative` which calls the speech service.
* **Expected Lifetime**: Active while the assistant session is running.

### 6. DesktopContextPollingThread
* **Purpose**: Periodically polls Windows OS handles and COM interfaces for user context.
* **Owner**: `DesktopContextManager`.
* **Creation Point**: Inside `DesktopContextManager.start()`.
* **Stop Condition**: Subsystem shutdown (`DesktopContextManager.stop()`).
* **Shared Resources**: Desktop context values cache.
* **Synchronization**: Uses `self._lock` (thread Lock) to safeguard context reads and writes.
* **Communication**: Invokes callback functions registered by subscribers (e.g. `EpisodicMemoryManager`).
* **Expected Lifetime**: Matches process runtime.

### 7. SpeechWorkerThread
* **Purpose**: Asynchronous queue processor for speech synthesis (TTS).
* **Owner**: `SpeechWorker`.
* **Creation Point**: Instantiated during `SpeechWorker` constructor.
* **Stop Condition**: Process termination.
* **Shared Resources**: `pyttsx3` active engine.
* **Synchronization**: 
  - `self.queue` (thread-safe Queue) handles enqueued strings.
  - `self.engine_lock` (thread Lock) serializes access to `pyttsx3`.
  - `self.interrupt_event` (thread Event) stops current playback immediately.
* **Communication**: Receives text to speak via queue payloads.
* **Expected Lifetime**: Matches process runtime.

### 8. HealthCheckThread
* **Purpose**: One-shot background thread to diagnose database connection and models.
* **Owner**: `ws/server.py` lifespan block.
* **Creation Point**: FastAPI startup lifespan trigger.
* **Stop Condition**: Spontaneous exit when health check calculations complete.
* **Shared Resources**: Writes to the global `health_report` dict.
* **Expected Lifetime**: Only active for ~5-10 seconds on startup.

### 9. StartupGreetingThread
* **Purpose**: Dynamically compiles and plays the initial startup audio greeting.
* **Owner**: `AssistantManager`.
* **Creation Point**: Triggered on first WebSocket connection to `/ws`.
* **Stop Condition**: Spontaneous exit when greeting playback concludes.
* **Shared Resources**: Speech worker queues.
* **Expected Lifetime**: Exits after completion (duration ~5-10 seconds).

### 10. CommitEpisodeThread
* **Purpose**: Commits memory episode, generates text embeddings via API, and writes to SQLite database.
* **Owner**: `EpisodicMemoryManager`.
* **Creation Point**: Spawned dynamically when an episode concludes (e.g. coding session ends).
* **Stop Condition**: Spontaneous exit when database transactions finish.
* **Shared Resources**: SQLite database connections.
* **Expected Lifetime**: Short-lived worker (active for ~2-5 seconds).

### 11. Keyword Fallback Check Thread
* **Purpose**: Runs SpeechRecognition via Google STT on audio buffers to detect wake words like 'buddy'.
* **Owner**: `WakeWordDetector`.
* **Creation Point**: Spawned dynamically inside `wait_for_wake_word` loop every 2 seconds.
* **Stop Condition**: Spontaneous exit when transcription API returns.
* **Shared Resources**: Audio buffer chunks copy.
* **Synchronization**: Uses `self._kw_lock` to coordinate fallback status indicators.
* **Expected Lifetime**: Short-lived task thread (active for ~1-2 seconds per execution).

---

## 3. Synchronization & Race Conditions

### 1. Microphone Allocation (Critical Resource)
* **Risk**: Concurrent access to the PyAudio input device between `AssistantLoopThread` (waiting for wake word) and `KeywordFallbackThread` (checking SpeechRecognition fallback) can trigger device allocation failures on Windows.
* **Resolution**: Protected by the global context manager `acquire_microphone()` in `speech/audio_lock.py` which serializes access via `audio_device_lock`.

### 2. TTS Interruptions
* **Risk**: If the user speaks during assistant speech playback, a thread block could occur if `pyttsx3` is not stopped cleanly.
* **Resolution**: The `SpeechWorkerThread` registers a callback `on_word` which constantly monitors the state of `self.interrupt_event`. When set, it calls `engine.stop()`, instantly aborting the `runAndWait()` loop.
