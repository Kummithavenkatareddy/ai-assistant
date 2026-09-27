# Sam / Buddy Architecture Inspection & Harness Mapping Report

---

## 1. Current Runtime Architecture

The diagram below reflects the **actual running code paths** verified across the codebase and runtime execution logs:

```
[ Microphone Audio ]
        │
        ▼
[ AudioInputRuntime ] ── (Ring buffer / VAD / ONNX WakeWordDetector)
        │
        ▼
[ ConversationSession ] (voice_runtime/conversation_session.py)
        │  ↳ IntentionalSpeechGate (filters ambient speech)
        │  ↳ Turn & state management (LISTENING → PROCESSING)
        ▼
[ UnifiedInputPipeline ] (core/unified_input_pipeline.py)
   (Also receives typed input from CommandController / UI)
        │  ↳ Sub-10ms synchronous acceptance
        │  ↳ Emits STATE: INPUT_ACCEPTED (task_id, req_id)
        ▼
[ TaskScheduler ] (core/task_scheduler.py)
        │  ↳ Runs fast_classify_intent(command) via FastRouter (core/fast_router.py)
        │  ↳ Enqueues Task into PriorityQueue (Priority: USER_ACTION vs CHAT_GENERATION)
        │  ↳ Emits STATE: TASK_QUEUED
        │
   ┌────┴───────────────────────────────────────────────────────┐
   │ 4 Worker Threads (_worker_loop)                            │
   │ Acquires named resource locks (DESKTOP_INPUT, CHROME, etc.) │
   │ Establishes task_scope(request_id, task_id, is_foreground) │
   │ Emits STATE: TASK_STARTED                                  │
   └────┬───────────────────────────────────────────────────────┘
        │
        ├─────────────────────────────────────────────┐
        ▼ (if classification == "ACTION")             ▼ (if classification == "CHAT")
[ ExecutiveAgent ] (core/executive_agent.py)    [ ConversationManager ] (core/conversation_manager.py)
   ↳ set_goal(goal_text, plan=task.plan)           ↳ process_message(command)
   ↳ If plan provided: Bypass LLM planner          ↳ Gathers context from memory.db (6 tables)
   ↳ Else: _plan_goal() via LLM                    ↳ Builds prompt + recent history
   ↳ _execute_goal_loop_inner()                    ↳ Calls AI Gateway (OpenRouter → Gemini)
   ↳ AppIntelligence (core/app_intelligence.py)    ↳ Saves state to preferences table
   ↳ actions/app_actions.py (Win32 APIs / ctypes)  ↳ Speaks via speech.speak(response)
   ↳ Verification (PID active / Window title)      ↳ Sets TaskStatus.COMPLETED
   ↳ Outcome response:
       ↳ ConversationManager.generate_execution_response()
       ↳ Speaks via assistant.speech.speak()
       ↳ Sets goal.completion_event
        │
        ▼
[ TaskScheduler ] unblocks _await_goal_completion
        │
        ▼
[ EventBus / UIEventBus ] Emits STATE: TASK_COMPLETED
        │
        ▼
[ AudioOutput / Kokoro TTS ] Spoken feedback to user
```

---

## 2. Component Responsibility Map

| Component | File Path | Primary Responsibility | Caller(s) | Important Methods | State Owned | DB Interaction | LLM Interaction |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **UnifiedInputPipeline** | `core/unified_input_pipeline.py` | Canonical non-blocking ingress for Voice transcripts and Text commands; correlation ID generation (`req_xxx`). | `ConversationSession`, `CommandController`, WebSocket | `submit()`, `accept()`, `_dispatch_v2_text()` | None (stateless dispatcher) | None | None |
| **FastRouter** (Deterministic Router) | `core/fast_router.py` | Sub-millisecond regex & pattern matching for desktop apps, URLs, Spotify, system controls, and WhatsApp. | `TaskScheduler`, `core/intent_router.py` | `fast_classify_intent()` | None (stateless rule engine) | None | None |
| **FastRouter** (V2 Coordinator) | `core/coordinator/router.py` | V2 path router classifying requests into FAST_ACTION, FAST_PATH, PLANNING_PATH, CONFIRMATION, CANCELLATION. | `V2 Coordinator`, `Runtime` | `route()` | None | None | Optional via ModelResourceManager |
| **CommandController** | `ui/controllers/command_controller.py` | Ingests desktop GUI typed commands and push-to-talk actions; sends to `UnifiedInputPipeline`. | Desktop GUI Window (`ui/window.py`) | `submit_text_command()`, `cancel_current_action()` | None | None | None |
| **TaskScheduler** | `core/task_scheduler.py` | Prioritized async task queue, concurrency control across 4 workers, granular resource locks (`DESKTOP_INPUT`, `WHATSAPP`, `VISION`, etc.). | `UnifiedInputPipeline` | `create_task()`, `cancel_task()`, `_worker_loop()`, `_execute_task_pipeline()` | `_task_queue`, `_tasks` dict, resource locks | None | None directly (delegates to ExecutiveAgent / ConversationManager) |
| **ExecutiveAgent** | `core/executive_agent.py` | High-level Goal lifecycle manager, dependency-aware scheduler loop, step execution, recovery replanning, and verification. | `TaskScheduler`, `services/assistant_manager.py` | `set_goal()`, `_plan_goal()`, `_execute_goal_loop_inner()`, `resume_goal_with_clarification()` | `goals` dict, `_planner_cache`, `resource_locks`, active worker threads | None directly | Calls `ai.generate_chat()` for planning (`_plan_goal`), replanning (`_replan_on_failure`), and progress updates |
| **ConversationManager** | `core/conversation_manager.py` | Multi-turn dialog context management, history windowing (12 turns), prompt synthesis, and execution response synthesis. | `TaskScheduler`, `ExecutiveAgent`, `ProactiveEngine` | `process_message()`, `get_llm_context()`, `generate_execution_response()`, `load_state()`, `save_state()` | `messages`, `conversation_id`, `active_topic`, `current_task`, `recent_actions` | Reads/writes `preferences` table (`key='conversation_state'`), queries 6 memory tables | Direct LLM calls via `ai.generate_chat()` for conversational turns and execution responses |
| **MemoryManager** | `memory/memory_manager.py` | SQLite database layer managing 11 tables in `database/memory.db`. | `ConversationManager`, `EpisodicMemoryManager`, `AssistantManager` | `remember()`, `recall()`, `forget()`, `get_memory()` | SQLite connections, table helper instances | Direct SQLite CRUD on `memory.db` | None |
| **EpisodicMemoryManager** | `memory/episodic_memory.py` | Captures desktop window/app activity transitions into episode records; computes embeddings and runs semantic retrieval. | `ConversationManager`, `DesktopContextManager` | `handle_context_changed()`, `search_memories()`, `remember_explicitly()` | `current_episode` (`EpisodeState`), thread lock | Reads/writes `episodic_memories` table | Calls `ai.gateway.generate_embeddings()` |
| **DesktopContextManager** | `core/desktop_context_manager.py` | Polling desktop state: foreground app, window title, browser URL, CPU/RAM/Battery. | `ProactiveEngine`, `ExecutiveAgent`, `EpisodicMemory` | `refresh_context()`, `get_desktop_context_manager()` | Cached context dict | None | None |
| **RequestContext** | `core/request_context.py` | Thread-local correlation IDs (`request_id`, `goal_id`, `task_id`), foreground/background isolation, atomic foreground counter. | All pipeline threads | `task_scope()`, `request_scope()`, `is_foreground_active()` | Thread-local storage (`_local`), atomic `_active_foreground_count` | None | None |
| **SessionContext / TurnContext** | `core/session/context.py` | Scoped V2 context definitions separating session state, turn context, pending confirmations, and tool execution history. | V2 Coordinator, V2 Planner, Production Adapter | `build_reasoning_context()`, `add_pending_confirmation()`, `record_tool_result()` | In-memory session & turn dataclasses | None | None |
| **IntentRouter** | `core/intent_router.py` | Backward-compatible wrapper exposing `route_intent(text)` mapping `fast_classify_intent` to `IntentResult` objects. | `AssistantManager` legacy paths | `route_intent()` | None | None | None |
| **Planner (V2)** | `core/planner/planner.py` | Declarative task graph planner producing validated, dependency-ordered `PlannerOutput` using `ModelResourceManager`. | V2 Coordinator | `plan()` | None | None | LLM via `ModelResourceManager` (`HEAVY_LOCAL` role) |
| **AppIntelligence** | `core/app_intelligence.py` | Smart application mapping: registry lookup, semantic intent resolution (`APP_INTENTS`), and RapidFuzz Start Menu matching. | `ExecutiveAgent`, `ActionExecutor` | `resolve_and_launch()` | None | None | None |
| **AppActions** | `actions/app_actions.py` | Windows OS execution and verification: launches executables and verifies active PID / window title via Win32 ctypes. | `AppIntelligence`, `ExecutiveAgent` | `open_app()`, `is_pid_running()`, `find_pids_by_name()` | App registry loaded from `config/apps.json` | None | None |
| **LLM Gateway** | `ai/gateway.py` | Central LLM dispatcher: policy-based routing, cooldown tracking, request metadata diagnostics, and provider fallbacks. | `ConversationManager`, `ExecutiveAgent`, `ProactiveEngine` | `generate_chat()`, `generate_embeddings()`, `_get_fallback_queue()` | Provider cooldown timestamps (`_provider_cooldowns`) | None | Dispatches to OpenRouter, Gemini, OpenAI, or Local endpoints |
| **EventBus** | `core/event_bus.py` | Thread-safe central event pub/sub. Automatically bridges backend events to `ui/events/event_bus.py` (`UIEventBus`). | All modules, `core/events.py` | `subscribe()`, `unsubscribe()`, `publish()`, `get_event_bus()` | `_subscribers` map | None | None |

---

## 3. Real Command Trace: "Open Spotify"

Trace reconstructed from actual code execution in `conversation_session.py`, `task_scheduler.py`, `executive_agent.py`, and `app_actions.py`:

1. **Audio Capture & Wake**: User says *"Open Spotify"*. Faster-Whisper transcribes text.
2. **Intentional Speech Gate**: Evaluates transcript; returns `SpeechDecision.ACCEPT`.
3. **ConversationSession Submission**:
   - `conversation_session.py:414`: calls `UnifiedInputPipeline.submit(source="VOICE", text="Open Spotify")`.
   - Transitions state: `ACTIVE_LISTENING → PROCESSING`.
4. **UnifiedInputPipeline Ingestion**:
   - `unified_input_pipeline.py:48`: generates `req_id = req_xxxxxxxx`.
   - Calls `TaskScheduler.create_task(command="Open Spotify", source="VOICE", request_id=req_id)`.
5. **Deterministic Routing via FastRouter**:
   - `task_scheduler.py:158`: calls `fast_classify_intent("Open Spotify")`.
   - `fast_router.py:236`: matches `OPEN_APPS["spotify"]`. Returns:
     ```python
     {
         "classification": "ACTION",
         "intent_type": "open_app",
         "plan": [{"action": "open_app", "target": "spotify"}],
         "response": "Opening Spotify.",
         "required_resources": ["DESKTOP_INPUT"]
     }
     ```
   - Emits `TASK_QUEUED` with `task_id = task_xxxxxxxx`.
   - Pipeline returns `req_id` in under 6ms.
6. **TaskScheduler Execution Worker**:
   - Worker thread pulls task from queue.
   - Enters `task_scope(request_id=req_id, task_id=task_id, is_foreground=True)`.
   - Emits `TASK_STARTED`.
   - Acquires `DESKTOP_INPUT` lock.
   - Calls `_handle_action_task(task)` → `ExecutiveAgent.set_goal(task.command, plan=task.plan, request_id=task.request_id)`.
7. **ExecutiveAgent Goal Enqueueing**:
   - `set_goal()` sees `goal.task_queue` is already populated (`[{"action": "open_app", "target": "spotify"}]`).
   - **Bypasses LLM planning** (`_plan_goal`).
   - Sets `goal.status = "RUNNING"`.
   - Emits `goal_running`. Spawns `GoalExecutor` thread running `_execute_goal_loop()`.
8. **Automation & Win32 Execution**:
   - `_execute_goal_loop_inner()` pops task `{"action": "open_app", "target": "spotify"}`.
   - Calls `AppIntelligence.resolve_and_launch("spotify")`.
   - Calls `actions/app_actions.py:open_app("spotify")`.
   - Resolves executable from `config/apps.json` (`Spotify.exe` / Spotify URI / Start Menu).
   - Launches process via `subprocess.Popen` / `os.startfile`.
9. **Verification**:
   - `actions/app_actions.py:find_pids_by_name("Spotify.exe")`: calls Win32 `CreateToolhelp32Snapshot` and `OpenProcess` via ctypes.
   - Verifies process PID is active (`exit_code == 259 STILL_ACTIVE`).
   - Returns `ActionResult(success=True, verified=True)`.
10. **Loop Exit & Goal Completion**:
    - Queue is now empty. Goal transitions to `GoalStatus.COMPLETED` (`all_steps_completed_verified`).
    - Emits `goal_completed` and `ACTION_SUCCEEDED`.
11. **Response Generation (The Deterministic Bug Site)**:
    - `executive_agent.py:1106`: calls `conv_mgr.generate_execution_response(goal.goal_text, goal.execution_results, goal_status="COMPLETED")`.
    - **Calls LLM** via `ai.generate_chat()` because "Open Spotify" does not match the playback keyword check!
    - LLM returns: *"I've opened Spotify."*
12. **Speech & Completion**:
    - `assistant.speech.speak("I've opened Spotify.")` enqueues TTS playback.
    - Sets `goal.completion_event`.
    - `TaskScheduler`'s `_await_goal_completion` unblocks.
    - Emits `TASK_COMPLETED`.
    - `ConversationSession` returns to `WAITING_FOR_USER`.

---

## 4. Real LLM Request Trace: "What did I ask you earlier about X?"

1. **Ingress**: Transcribed by STT; accepted by `IntentionalSpeechGate`.
2. **UnifiedInputPipeline**: Calls `TaskScheduler.create_task()`.
3. **Intent Determination**:
   - `fast_classify_intent()` finds no keyword or regex match.
   - Returns `classification="CHAT", intent_type="chat_query", plan=[]`.
4. **Task Priority**: Assigned `TaskPriority.CHAT_GENERATION`.
5. **Scheduler Dispatch**:
   - Worker thread calls `_dispatch_task_execution(task)`.
   - Routes to `_handle_chat_task(task)` → calls `ConversationManager.process_message(task.command)`.
6. **Context Retrieval**:
   - `conversation_manager.py:358` (`get_llm_context`):
     - **Working Memory**: Queries `working_memories` table in `database/memory.db`.
     - **Episodic Memory**: Calls `episodic_mgr.search_memories(query)` (semantic cosine similarity across `episodic_memories` embeddings).
     - **Session Summaries**: Queries `session_summaries` table (last 3 summaries).
     - **Scheduler Context**: Calls `ExecutiveAgent.get_state()` for active/pending goals.
     - **Contacts & Shortcuts**: Queries `contacts` and `shortcuts` tables.
7. **History Retrieval**:
   - Appends user message to `self.messages` (windowed to last 12 messages).
   - Formats `Recent Chat History` from `self.messages[:-1]`.
8. **LLM Query**:
   - Assembles prompt with system instruction (`SYSTEM_PROMPT`).
   - Calls `ai.gateway.generate_chat(prompt=prompt, policy="cloud_agent", response_format="json")`.
   - Gateway selects provider according to policy: OpenRouter (`qwen/qwen3.8-27b:free`) → falls back to Gemini (`gemini-2.5-flash` / `gemini-3.1-flash-lite`).
9. **Result Processing & State Persistence**:
   - Extracts JSON `{ "classification": "CHAT", "response": "Earlier you asked about..." }`.
   - Records turn in `self.messages`.
   - Calls `self.save_state()` → writes serialized JSON blob to SQLite `preferences` table (`key='conversation_state'`).
10. **TTS & Completion**:
    - Invokes `speech.speak(response_text)`.
    - `TaskScheduler` sets `TaskStatus.COMPLETED`.

---

## 5. Startup LLM Bug Trace (Problem A)

### Exact Diagnostic Findings from Logs & Code

In `logs/sam.log`, lines 5770–5774:
```
2026-09-26 09:32:18,962 [INFO] [-] (assistant_manager.py:108): [STARTUP] GREETING_PLAYBACK_COMPLETED
2026-09-26 09:32:19,362 [INFO] [-] (executive_agent.py:86): [ExecutiveAgent] OS Scheduler initialized.
2026-09-26 09:32:19,370 [INFO] [-] (conversation_manager.py:319): [ConversationManager] Loaded active conversation: 098061a7-58a3-42ee-938e-342d3e846c91
2026-09-26 09:32:19,371 [INFO] [bg_f1116beb] (latency_instrumentation.py:24): [LATENCY][bg_f1116beb][MODEL_REQUEST_START] monotonic=121098.055269100
2026-09-26 09:32:19,372 [INFO] [bg_f1116beb] (openrouter_provider.py:100): [OpenRouterProvider] Querying OpenRouter chat completions (qwen/qwen3.8-27b:free)...
```

### Exact Call Chain

1. **Initiator**: `services/assistant_manager.py:327`:
   ```python
   self.proactive_engine.start()
   ```
2. **Execution Loop**: `core/proactive_engine.py:189` (`_run_loop`):
   - Waits 2.0 seconds after startup.
   - Calls `self._evaluate_observations()`.
3. **Triggering Component**: `core/proactive_engine.py:226`:
   - Calls `self.can_interrupt_urgent()`:
     - `core/proactive_engine.py:104-105`: calls `from core.executive_agent import get_executive_agent; agent = get_executive_agent()`.
     - `ExecutiveAgent.__init__` starts its scheduler thread: `logger.info("[ExecutiveAgent] OS Scheduler initialized.")` (Timestamp `19,362`).
4. **Co-occurring Restoration**:
   - `_run_llm_proactivity_check` calls `conv_mgr = get_conversation_manager()`.
   - `ConversationManager.__init__` runs `self.load_state()`:
     - `logger.info("[ConversationManager] Loaded active conversation: ...")` (Timestamp `19,370`).
5. **Why it reached the LLM**:
   - Prior to commit `2ccc598`, `_evaluate_observations` checked:
     ```python
     if now - getattr(self, "_last_llm_attempt", 0.0) >= 120.0:
         self._run_llm_proactivity_check(...)
     ```
     Because `_last_llm_attempt` was not initialized in `__init__`, `getattr(..., 0.0)` returned `0.0`. Since `now - 0.0 >= 120.0` was **immediately true**, the engine triggered an autonomous LLM request on its very first tick!
   - Inside `_run_llm_proactivity_check`:
     ```python
     with task_scope(is_foreground=False, source="BACKGROUND", trigger="PROACTIVE_TASK", ...) as bg_scope:
         chat_res = ai.generate_chat(..., request_id=bg_scope["request_id"])
     ```
   - Notice the prefix: `generate_request_id("bg")` created `bg_f1116beb`.
   - Exactly 1 millisecond after `ConversationManager` loaded (`19,371`), `ai.gateway.generate_chat` fired `MODEL_REQUEST_START` and hit OpenRouter.
6. **Nature of Behavior**:
   - **Proactive Attention Evaluation** (background monitoring), combined with a timing defect where `_last_llm_attempt` evaluated as 0.0 at boot.

---

## 6. Deterministic-Task → LLM Trace (Problem B)

### Exact Diagnostic Findings from Logs & Code

In the Spotify trace, the deterministic action completed successfully via Win32:
`FastRouter → TaskScheduler → ExecutiveAgent → AppIntelligence → Win32 → verified`

Yet immediately after:
```
AI_OUTCOME_REQUEST → ai.generate_chat() → OpenRouter/Gemini
```

### Exact Call Chain Responsible

1. `core/executive_agent.py:1091-1106`:
   When all steps in `goal.task_queue` complete and verify:
   ```python
   is_truly_completed = status in ("SUCCEEDED", "COMPLETED") and ...
   if is_truly_completed:
       get_event_bus().publish("goal_completed", goal.to_dict())
       conv_mgr = get_conversation_manager()
       spoken_response = conv_mgr.generate_execution_response(
           goal.goal_text, goal.execution_results, goal_status="COMPLETED"
       )
   ```
2. `core/conversation_manager.py:925-1024` (`generate_execution_response`):
   - Lines 962–968 define `is_spotify_playback`:
     ```python
     is_spotify_playback = (
         ("spotify" in original_command.lower() and any(w in original_command.lower() for w in ("play", "song", "listen", "search")))
         or any(isinstance(r, dict) and str(r.get("action", "")).startswith("spotify_") for r in execution_results)
     )
     ```
   - For `"Open Spotify"`, the command contains `"spotify"`, but **lacks** `"play"`, `"song"`, `"listen"`, or `"search"`.
   - The executed action was `open_app`, **not** `spotify_*`.
   - Therefore, `is_spotify_playback` evaluates to `False`.
3. **The Unconditional LLM Fallback**:
   Because `is_spotify_playback` is `False`, the method bypasses the deterministic string returns (lines 990–1011) and falls straight through to line 1012:
   ```python
   logger.info("[TRACE] AI_OUTCOME_REQUEST")
   prompt = f"""You are Sam, the intelligent personal desktop AI assistant.
   Reddy gave the command: "{original_command}"
   We executed the planned actions. Here are the structured verified execution results:
   {json.dumps(execution_results, indent=2)}
   Generate an extremely short, natural, conversational spoken response directly to Reddy explaining the outcome (under 8 words)."""
   res = ai.generate_chat(prompt=prompt, policy="cloud_agent", temperature=0.3)
   ```
4. **Summary**: The system currently decides *"action succeeded, now ask LLM how to respond"* inside `ConversationManager.generate_execution_response()`. Deterministic templates only exist for compound music playback, while pure app opening, window management, and other deterministic tasks unconditionally query the LLM for spoken feedback.

---

## 7. Database / Persistence Map

There are **two active SQLite database files**:
1. `database/memory.db` (Primary application memory)
2. `database/contacts.db` (WhatsApp verified identity database)

*(Note: `database/buddy.db` is an empty 0-byte legacy artifact).*

### `database/memory.db` Schema

Bootstrapped by `_DB._bootstrap()` in `memory/memory_manager.py:73-195`:

1. **`preferences`**:
   - Columns: `id INTEGER PRIMARY KEY`, `key TEXT UNIQUE`, `value TEXT`, `updated_at TEXT`
   - *Active Usage*: Stores the entire `ConversationManager` state as a JSON blob under `key = 'conversation_state'`.
2. **`history`**:
   - Columns: `id INTEGER PRIMARY KEY`, `command TEXT`, `action TEXT`, `params TEXT`, `result TEXT`, `timestamp TEXT`
   - *Index*: `idx_history_ts` on `timestamp DESC`.
3. **`contacts`**:
   - Columns: `id INTEGER PRIMARY KEY`, `name TEXT`, `relation TEXT`, `notes TEXT`, `created_at TEXT`, `updated_at TEXT`
   - *Index*: `idx_contacts_name` on `name COLLATE NOCASE`.
4. **`shortcuts`**:
   - Columns: `id INTEGER PRIMARY KEY`, `name TEXT UNIQUE`, `target TEXT`, `description TEXT`, `created_at TEXT`, `updated_at TEXT`
   - *Index*: `idx_shortcuts_name` on `name COLLATE NOCASE`.
5. **`projects`**:
   - Columns: `id INTEGER PRIMARY KEY`, `name TEXT UNIQUE`, `objective TEXT`, `status TEXT`, `created_at TEXT`, `updated_at TEXT`
6. **`project_tasks`**:
   - Columns: `id INTEGER PRIMARY KEY`, `project_id INTEGER`, `task_text TEXT`, `status TEXT`, `created_at TEXT`, `updated_at TEXT` (FK to `projects.id`).
7. **`session_summaries`**:
   - Columns: `id INTEGER PRIMARY KEY`, `summary_text TEXT`, `achievements TEXT`, `next_suggested_task TEXT`, `timestamp TEXT`
8. **`working_memories`**:
   - Columns: `id INTEGER PRIMARY KEY`, `project_name TEXT`, `content TEXT`, `importance REAL`, `frequency INTEGER`, `is_pinned INTEGER`, `created_at TEXT`, `updated_at TEXT`
   - *Index*: `idx_working_memories_proj` on `project_name`.
9. **`episodic_memories`**:
   - Columns: `id INTEGER PRIMARY KEY`, `timestamp TEXT`, `summary TEXT`, `people TEXT`, `applications TEXT`, `project TEXT`, `websites TEXT`, `topic TEXT`, `duration REAL`, `importance INTEGER`, `emotion TEXT`, `follow_up TEXT`, `embedding TEXT` (JSON list of floats)
   - *Index*: `idx_episodic_memories_ts` on `timestamp DESC`.
10. **`daily_summaries`**:
    - Columns: `id INTEGER PRIMARY KEY`, `date TEXT UNIQUE`, `summary_text TEXT`, `timestamp TEXT`
11. **`vision_history`**:
    - Columns: `id INTEGER PRIMARY KEY`, `timestamp TEXT`, `question TEXT`, `active_app TEXT`, `analysis TEXT`, `provider TEXT`, `metrics TEXT`
    - *Index*: `idx_vision_history_ts` on `timestamp DESC`.

### `database/contacts.db` Schema

Bootstrapped by `ContactDB._init_db()` in `whatsapp/contacts.py:92-100`:
- **`contacts`**:
  - Columns: `id INTEGER PRIMARY KEY`, `name TEXT`, `phone TEXT UNIQUE`, `aliases TEXT`, `phone_verified INTEGER`, `source TEXT`

---

## 8. Context / Memory Map

| Context Tier | Current Code Representation | Where Instantiated & Owned | Persistence Mechanism | Lifetime / Eviction |
| :--- | :--- | :--- | :--- | :--- |
| **Session Context** | `SessionContext` (`core/session/context.py`) and `ConversationSessionState` (`voice_runtime/conversation_session.py`) | In-memory within `ConversationSession` and V2 Coordinator | Purely in-memory; correlation attributes reset per restart | Session lifetime (destroyed on process exit) |
| **Conversation Context** | `ConversationManager` (`core/conversation_manager.py`) | Singleton `_instance` in `core/conversation_manager.py` | Serialized JSON blob in `preferences` table (`key='conversation_state'`) | Restored across process restarts on startup |
| **Recent History** | `ConversationManager.messages` (list of `{"role": ..., "content": ...}`) | `ConversationManager` | Included inside the `conversation_state` JSON blob | Trimmed to rolling last 12 messages |
| **Episodic Memory** | `EpisodeState` (active) + `EpisodicMemoryManager` | `memory/episodic_memory.py` | SQLite table `episodic_memories` with 1536-dim vector embeddings | Persistent across all sessions; queried via cosine similarity |
| **Long-Term Memory** | `ContactsTable`, `PreferencesTable`, `ShortcutsTable`, `working_memories` | `memory/memory_manager.py` | SQLite tables in `database/memory.db` | Permanent persistence until explicitly forgotten or deleted |
| **Desktop Context** | `DesktopContextManager.context` dict | `core/desktop_context_manager.py` | In-memory cache polled from OS | Ephemeral; refreshed periodically and before goal planning |

---

## 9. Task / Execution Lifecycle

### Identifiers and Propagation

- **`session_id`**: Generated as `csession_<hex8>` in `ConversationSession`, or `sess_<hex8>` in `core/session/identifiers.py`. Propagated through turn events.
- **`request_id`**: Generated as `req_<hex8>` synchronously upon input arrival in `UnifiedInputPipeline.submit()`. Propagated to `Task`, `task_scope`, and all latency marks.
- **`bg_<hex8>`**: Generated by `core/request_context.py` when `task_scope` is opened with `is_foreground=False`.
- **`task_id`**: Generated as `task_<hex8>` in `TaskScheduler.create_task()` or `core/session/identifiers.py`.
- **`goal_id`**: Generated as `goal_<hex8>` in `ExecutiveAgent.set_goal()`.
- **`turn_id`**: Incremented as integer `_turn_count` in `ConversationSession`, or generated as `turn_<hex8>` in `TurnContext`.

### Task State Machine (`TaskScheduler`)

```
RECEIVED → QUEUED → EXECUTING → [VERIFYING] → COMPLETED
                          │                          │
                          ├──────────→ FAILED        │
                          ├──────────→ CANCELLED     │
                          └──────────→ WAITING_FOR_CONFIRMATION
```

### Goal State Machine (`ExecutiveAgent`)

```
PENDING → PLANNING → RUNNING → [WAITING_FOR_USER] → COMPLETED
                         │                                │
                         ├─────────────────→ FAILED       │
                         └─────────────────→ CANCELLED    │
```

---

## 10. LLM Gateway Map

Located in `ai/gateway.py` and configured via `config/settings.py`.

### Architecture & Routing Policies

```
                        [ ai.gateway.generate_chat() ]
                                      │
           ┌──────────────────────────┴──────────────────────────┐
           ▼                                                     ▼
Policy: CLOUD_AGENT                                   Policy: LOCAL_VISION_AGENT
1. OpenRouter (chat completions)                      1. Local Endpoint 1 (vLLM / port 8000)
2. Gemini (generativelanguage)                        2. Local Endpoint 2 (Ollama / port 11434)
3. OpenAI (gpt-4o-mini)                               3. Gemini
                                                      4. OpenRouter
```

### Fallback Order & Cooldowns

- **Configured fallback order**: `["openrouter", "gemini", "openai", "local_1", "local_2"]` (loaded from `settings.json:llm.fallback_order`).
- **Cooldown enforcement**:
  - HTTP 429 (Rate Limit): 60-second temporary cooldown via `set_provider_cooldown()`.
  - HTTP 402 (Billing): 60-second cooldown.
  - HTTP 404 / Model Error: OpenRouter cascades through free models (`nex-agi/nex-n2.5-mini:free`, `meta-llama/llama-3.3-70b-instruct:free`) before failing over to Gemini.
- **Bypass**: Deterministic tasks bypass LLM during planning if `plan` is pre-populated by `FastRouter`, but currently re-invoke the gateway during final response generation.

---

## 11. Automation / Agent Map

The real execution pipeline for desktop automation:

1. **`FastRouter` (`core/fast_router.py`)**:
   Matches keywords and regexes against `OPEN_APPS`, `SYSTEM_ACTIONS`, `BROWSER_SITES`, and Spotify compound patterns. Emits pre-structured plan dictionary:
   `{"classification": "ACTION", "plan": [{"action": "open_app", "target": "spotify"}]}`.
2. **`TaskScheduler` (`core/task_scheduler.py`)**:
   Creates `Task`, inspects `required_resources = ["DESKTOP_INPUT"]`, queues task, and assigns to worker thread.
3. **`ExecutiveAgent` (`core/executive_agent.py`)**:
   - `set_goal(task.command, plan=task.plan)`: receives pre-populated plan, bypassing `_plan_goal()`.
   - Spawns `GoalExecutor` thread.
   - Acquires `DESKTOP_INPUT` lock.
   - Evaluates next action: `{"action": "open_app", "target": "spotify"}`.
4. **`AppIntelligence` (`core/app_intelligence.py`)**:
   - Queries `app_registry` from `config/apps.json`.
   - Resolves semantic intents (`browser`, `music`, `editor`).
   - Executes fuzzy match via RapidFuzz against cached Start Menu `.lnk` targets.
5. **`AppActions` (`actions/app_actions.py`)**:
   - Resolves executable command line.
   - Spawns process via `subprocess.Popen` or Win32 `ShellExecute`.
   - Polling verification loop: calls Win32 `CreateToolhelp32Snapshot` to verify PID exists and is `STILL_ACTIVE`.
6. **Result Normalization**:
   - Returns structured `ActionResult(success=True, verified=True)`.
   - Appended to `goal.execution_results`.
   - Evaluated by `_is_res_ok()`.

---

## 12. Harness Gap Analysis

Comparing the **Target Architecture** against the **Current Architecture**:

```
TARGET ARCHITECTURE:                    CURRENT IMPLEMENTATION:
Audio/Voice                             AudioInputRuntime / Whisper STT
    ↓                                               ↓
ConversationSession                     ConversationSession
    ↓                                               ↓
UnifiedInputPipeline                    UnifiedInputPipeline
    ↓                                               ↓
SAM HARNESS                             [ MISSING CENTRAL HARNESS ]
    ├── Context                         ↳ Scattered across SessionContext, CM, DesktopContext
    ├── Intent                          ↳ Split between FastRouter and ConversationManager
    ├── Plan                            ↳ Split between FastRouter, ExecutiveAgent, and V2 Planner
    ├── Execute                         ↳ Split between TaskScheduler, EA, and ActionExecutor
    ├── Verify                          ↳ Mixed inside AppActions, ExecutiveAgent, and CM
    └── Respond                         ↳ Trapped inside CM.generate_execution_response()
    ↓                                               ↓
Task / Agent Infrastructure             TaskScheduler & ExecutiveAgent
    ↓                                               ↓
Memory / SQLite / Filesystem            MemoryManager / memory.db
    ↓                                               ↓
TTS Response                            Kokoro TTS / AudioOutput
```

### Direct Reuse vs Scattered Responsibilities

| Responsibility | Target Harness Role | Current Implementation Component | Reusability Assessment |
| :--- | :--- | :--- | :--- |
| **Voice Ingress** | Upstream of Harness | `AudioInputRuntime` + `ConversationSession` | **Reuse 100% as-is**. Stable voice pipeline. |
| **Input Ingestion** | Entry point to Harness | `UnifiedInputPipeline` | **Reuse directly**. Harness should sit immediately behind `UnifiedInputPipeline`. |
| **Context Assembly** | Harness: `Context` | `ConversationManager.get_llm_context` & `core/session/context.py` | **Refactor into Harness Context step**. Currently tightly coupled to CM. |
| **Intent Classification**| Harness: `Intent` | `core/fast_router.py` & `ConversationManager.process_message` | **Reuse `fast_classify_intent` directly** as Tier-1 deterministic router. |
| **Planning** | Harness: `Plan` | `ExecutiveAgent._plan_goal` & `core/planner/planner.py` | **Reuse V2 Planner / ExecutiveAgent plan schemas**. |
| **Execution** | Harness: `Execute` | `TaskScheduler` + `ExecutiveAgent` + `AppIntelligence` | **Reuse directly**. Keep resource locks and worker threads. |
| **Verification** | Harness: `Verify` | `AppActions` PID checks & `ExecutiveAgent` result checks | **Reuse logic**; decouple from response generation. |
| **Response Generation**| Harness: `Respond` | `ConversationManager.generate_execution_response` | **Needs redesign**. Harness must decide whether response is deterministic or requires LLM. |

---

## 13. Proposed Harness Boundary

### What the Harness Should Own
1. **The Turn Lifecycle**: Orchestrating the sequence `Context → Intent → Plan → Execute → Verify → Respond` for every user turn.
2. **Authority on LLM Invocation**: The Harness—and **only** the Harness—must decide whether a turn requires an LLM call.
3. **Execution Routing**: Choosing between Fast-Path execution (direct tool execution) and Heavy-Path execution (Planner / ExecutiveAgent).
4. **Deterministic Response Selection**: Providing immediate, zero-latency template responses for successful deterministic actions (e.g. *"Spotify opened."*), completely bypassing the LLM.

### What the Harness Should Delegate
- **Audio / STT / TTS**: Delegated entirely to `AudioInputRuntime`, `ConversationSession`, and `KokoroTTS`.
- **Resource Locking & Thread Concurrency**: Delegated to `TaskScheduler`.
- **Desktop & OS Automation**: Delegated to `ExecutiveAgent`, `AppIntelligence`, and `AppActions`.
- **Persistence & Vector Search**: Delegated to `MemoryManager` and `EpisodicMemoryManager`.
- **External Model Endpoints**: Delegated to `ai.gateway.generate_chat` (Harness does **not** load models).

---

## 14. Risks & Duplication Points

1. **Dual FastRouters**:
   - `core/fast_router.py` (legacy runtime rule router)
   - `core/coordinator/router.py` (V2 coordinator class)
   - *Risk*: A new Harness must explicitly use `core/fast_router.py`'s rules without conflicting with V2 Coordinator conventions.
2. **Response Generation Double-Call**:
   - Both `ExecutiveAgent` and `TaskScheduler` have response hooks, and `ExecutiveAgent` calls `ConversationManager.generate_execution_response()` while `TaskScheduler` also has chat response handling.
   - *Risk*: Introducing a Harness response stage could produce duplicate TTS speech if existing hooks in `ExecutiveAgent:1106` are not properly bypassed or coordinated.
3. **Dual Session Abstractions**:
   - `voice_runtime/conversation_session.py` (`ConversationSession`)
   - `core/session/context.py` (`SessionContext`)
   - *Risk*: Mixing up session IDs (`csession_xxx` vs `sess_xxx`) or duplicating turn history.
4. **Proactive Engine Background Interruption**:
   - `ProactiveEngine` monitors desktop state in a separate thread. If the Harness does not atomically mark foreground activity, the Proactive Engine could attempt background speech while a Harness goal is running.

---

## 15. Recommended Next Implementation Step

### Smallest Safe Implementation Step

**Introduce `SamHarness` as an optional interceptor behind `UnifiedInputPipeline` for a single deterministic action category (`open_app`), while leaving all existing fallbacks untouched.**

Specifically:
1. Create `core/harness/harness.py` defining `SamHarness` with explicit `context()`, `intent()`, `plan()`, `execute()`, `verify()`, and `respond()` methods.
2. For `intent()`: Invoke existing `fast_classify_intent()`.
3. For `respond()`: For deterministic `open_app` actions, return a deterministic format string (e.g., `f"Opened {target}."`), completely bypassing `generate_execution_response()` and the LLM.
4. For all other intents: Safely delegate back to existing `TaskScheduler.create_task()`.
5. Keep all voice, STT, TTS, and database schemas completely unmodified.

---

## Inspected Source Files

The following 39 source and test files were inspected directly during this discovery phase:

1. `actions/app_actions.py`
2. `ai/gateway.py`
3. `ai/providers/gemini_provider.py`
4. `ai/providers/local_provider.py`
5. `ai/providers/openai_provider.py`
6. `ai/providers/openrouter_provider.py`
7. `config/settings.json`
8. `config/settings.py`
9. `core/app_intelligence.py`
10. `core/conversation_manager.py`
11. `core/coordinator/coordinator.py`
12. `core/coordinator/router.py`
13. `core/desktop_context_manager.py`
14. `core/event_bus.py`
15. `core/events.py`
16. `core/executive_agent.py`
17. `core/fast_router.py`
18. `core/intent_result.py`
19. `core/intent_router.py`
20. `core/planner/interfaces.py`
21. `core/planner/planner.py`
22. `core/planner/schemas.py`
23. `core/proactive_engine.py`
24. `core/request_context.py`
25. `core/session/context.py`
26. `core/session/identifiers.py`
27. `core/task_scheduler.py`
28. `core/unified_input_pipeline.py`
29. `logs/sam.log`
30. `memory/episodic_memory.py`
31. `memory/memory_manager.py`
32. `services/assistant_manager.py`
33. `tests/test_startup_no_llm.py`
34. `ui/controllers/command_controller.py`
35. `ui/events/event_bus.py`
36. `voice_runtime/audio_input_runtime.py`
37. `voice_runtime/conversation_session.py`
38. `voice_runtime/voice_session_manager.py`
39. `whatsapp/contacts.py`

---

Inspection complete — no source files modified.
