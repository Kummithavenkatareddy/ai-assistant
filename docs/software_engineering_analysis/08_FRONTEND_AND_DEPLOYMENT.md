# 08 — Frontend, Tauri Desktop Shell, Packaging & Deployment

---

## 1. Frontend Architecture (`frontend/`)

- **Stack:** React `^19.0.0`, TypeScript `^5.7.3` (`strict: true`), Vite `^6.1.0` (dev port `5173`, `strictPort: true`), Tailwind CSS `^3.4.17`, `three@^0.187.0`, `thinking-orbs@^0.3.2`, `lucide-react@^0.475.0`, `@tauri-apps/api@^2.0.0`, `@tauri-apps/plugin-{dialog,notification,process}@^2.0.0` (`plugin-process` has 0 imports in `src/`).
- **State management:** Pure React hooks + component state + singleton service classes (`webSocketService`, `audioInputManager`, `audioPlaybackManager`). **No Redux, Zustand, React Context store, or TanStack Query.**
- **Entry & Shell (`src/main.tsx`, `src/App.tsx`, 1,235L):**
  - Tabs: `SAM`, `AGENTS`, `TASKS`, `SYSTEM`, `FILES`, `SETTINGS`.
  - Polls `fetchPendingApprovals`, `fetchPendingBrowserInteractions`, `fetchSafetyStatus` every `4000ms` (L98-143).
  - Global shortcuts: `Esc` closes drawer; `Ctrl/Cmd+K` toggles chat/timeline drawer (L177-188).
  - Auto-starts client-side WebAudio mic when permission is `READY` and WS is connected (L649-658).
- **Communication Services:**
  - `src/services/api.ts` (635L): `VITE_BACKEND_URL || "http://127.0.0.1:8765"`; calls Tauri IPC `get_session_token` & `get_backend_port`; attaches `X-Session-Token`; retries once on loopback error or `401`. Exports 28 HTTP endpoint wrappers (4 unused in UI: `submitCommand`, `readFileContent`, `modifyTask`, `setMicrophoneListening`).
  - `src/services/websocketService.ts` (306L): singleton `WebSocketService`; `VITE_WS_URL || "ws://127.0.0.1:8765/ws"`; appends `?token=...`; `binaryType = "arraybuffer"` for `SAM2`; sends `CLIENT_READY` on open + `PING` every 10s; stops reconnect on close code `4001`; exponential backoff up to `10s`.
  - `src/services/tauriBridge.ts` (112L): `isTauri()` (`window.__TAURI_INTERNALS__`), `getNativeSessionToken()`, `getNativeBackendPort()`, `openNativeFileDialog()`, `sendNativeNotification()` (with browser fallbacks).
  - `src/services/audio/`: `audioProtocol.ts` (`SAM1`/`SAM2` 32B big-endian framing), `AudioInputManager.ts` (1,167L, `AudioWorklet` + `ScriptProcessor` fallback, physical-mic preference, `localStorage` persistence, queue cap `50` frames / `1500ms`), `AudioPlaybackManager.ts` (615L, Web Audio API graph with barge-in cancellation tracking).
- **Hooks & Pure State Helpers:** `useTaskActivity.ts` (polls `/api/tasks` every `1500ms` when tab visible), `useWebSocket.ts`, `state/approvalState.ts`, `state/orbPresentation.ts`, `utils/formatters.ts`.

### React Component Inventory (`frontend/src/components/`)

| Component | Role | Backend Calls / Notable Findings |
|---|---|---|
| `common/Header.tsx` | Top nav bar, status badges, `E-STOP` / `RESET` button | Callbacks to `triggerEmergencyStop` / `resetSafetyLatch` |
| `voice/OperationalOrb.tsx` | Animated `ThinkingOrb`, aria-live status, background task list | Driven by `useTaskActivity` + `selectOrbPresentation` |
| `voice/VoiceOrb.tsx` | **Type-only file** (`VoiceState` union, 13L) | No React component exported |
| `visual/ParticleBackground.tsx` | Canvas 2D reactive particle background | DPR capped at 2.0 |
| `conversation/MessageList.tsx` | Renders chat & task terminal messages + attachment chips | Pure display |
| `conversation/PromptInput.tsx` | Command composer + attachment picker | `openNativeFileDialog`, `scopeFiles`, `getFileMetadata` *(cosmetic fallback treats failed scope as `scoped: true`)* |
| `timeline/ActivityTimeline.tsx` | Chronological execution timeline over 26 event types | Pure display |
| `approvals/ApprovalCard.tsx` | Risk-styled HITL approval card | Calls `fetchFileDiff` when `file_path` + `content` present |
| `approvals/BrowserInteractionCard.tsx` | Browser profile selection & human verification prompt | Calls `focusBrowserWindow` |
| `tasks/TaskList.tsx` | Filtered task list (`ALL`/`ACTIVE`/`COMPLETED`/`FAILED`/`CANCELLED`) | `fetchTasks`, `cancelTask` |
| `tasks/TaskDetailModal.tsx` | Step/plan/event/browser progress detail modal | `fetchTaskDetail`, `fetchTaskEvents`, `cancelTask` |
| `agents/AgentsView.tsx` | Agent & worker telemetry panel (polls every 3s) | `fetchAgents`. **Stale UI diagram (L152-160):** displays retired `Coordinator → Planner (DAG) → AgentPool Workers → Verifier` |
| `diagnostics/SystemDiagnostics.tsx` | System telemetry & health (polls every 5s) | `fetchTelemetry`, `fetchHealth`. **Hardcoded labels (L169-225):** static strings (`AudioInputRuntime (Exclusive)`, `OpenVINO Whisper Large-v3`, `Kokoro TTS`, `database/memory.db`) not queried from backend |
| `files/FilesView.tsx` | Scoped filesystem grants & audit viewer | `fetchFilePermissions` *(queries non-existent `trusted_audit_ledger` on backend)* |
| `settings/SettingsView.tsx` | Runtime & browser visualization settings | `fetchSettings`, `updateSettings`, `fetchMicrophoneStatus`, `fetchBrowserPreferences`, `updateBrowserPreferences`. **Bug (L186-200, L356-367):** sends lowercase `"kokoro"`/`"cloud"`/`"sarvam"` while backend `ConfigManager.set_voice_provider()` only accepts `("LOCAL", "SARVAM", "GEMINI")`; `llm_provider` dropdown omits `"OPENROUTER"`. |

---

## 2. Tauri 2 Desktop Shell (`src-tauri/`)

- **Crate:** `sam-desktop` v`2.0.0` (Rust 2021), deps `tauri 2`, `tauri-plugin-dialog 2`, `tauri-plugin-notification 2`, `tauri-plugin-process 2` (unused), `serde`, `serde_json`, `tokio`, `reqwest`, `uuid`.
- **Bundle (`tauri.conf.json`):** Window 1280×840 (min 960×640), Windows NSIS installer (`targets: ["nsis"]`, `installMode: "currentUser"`), bundles `binaries/sam-backend` → `sam-backend`. Unused `android/` and `ios/` icon trees remain in `src-tauri/icons/`.
- **Capabilities (`capabilities/default.json`):** `windows: ["main*"]`, `core:default`, `dialog:default`, `dialog:allow-open`, `notification:default`, `process:default`.
- **Process Lifecycle (`src-tauri/src/lib.rs`, `src-tauri/src/backend.rs`):**
  1. Generates token `sam_<uuid_v4_simple>`.
  2. Constructs `PythonBackendManager::new(8765, token, None)` (**note:** passes `resource_dir: None` instead of resolving Tauri's `app.path().resource_dir()`).
  3. Spawns `<target> --server --port <port> --headless` with `SAM_AUTH_TOKEN` (and `SAM_DATA_DIR`, `SAM_LOG_DIR`, `SAM_CONFIG_DIR`, `SAM_DATABASE_PATH`, `SAM_TRASH_DIR` under `%LOCALAPPDATA%\SAM` in standalone mode). Skips spawn if `SAM_DISABLE_INTERNAL_BACKEND=1`.
  4. Falls back to ephemeral port `0` if `8765` is busy.
  5. Exposes 4 IPC commands: `ping`, `get_backend_status`, `get_backend_port`, `get_session_token`.
  6. Never calls `wait_for_ready()`; kills child abruptly via `child.kill()` + `wait()` on `WindowEvent::Destroyed` (no graceful shutdown signal).
- **Hardcoded Windows / Python 3.14 Assumptions:**
  - `is_valid_onedir()` (`backend.rs:67-76`) checks `parent/_internal/python314.dll`.
  - Always looks for `sam-backend.exe`.
  - Release builds fail closed if sidecar missing.

---

## 3. Packaging & Backend Startup Sequence (`build_packaging/`, `main.py`)

- **PyInstaller Builder (`build_packaging/build_sidecar.py`):** runs `PyInstaller --noconfirm build_packaging/sam-backend.spec`, stages `dist/sam-backend/` → `src-tauri/binaries/sam-backend/`. Optional `--verify` smoke-tests `/health` on port `9876` for 15s.
- **PyInstaller Spec (`build_packaging/sam-backend.spec`, 330L):** onedir spec targeting `main.py` (`console=True`, `upx=True`, `excludes=["tkinter", "matplotlib", "notebook"]`). All `211` internal `hidden_imports` exist on disk. **Caution:** bundles the entire `config/` directory into `datas` (including `config/settings.json`).
- **Backend Startup Sequence (`main.py:52-192`):**
  1. `load_dotenv()`, install `sys.excepthook` & `threading.excepthook`, log PID/thread/paths.
  2. Optional CLI utilities: `--setup-local-conversation-model`, `--conversation-model-smoke-test`.
  3. Unless `--no-server`, start FastAPI Uvicorn on daemon thread `FastAPIServerThread` (`127.0.0.1:8765` by default). FastAPI `lifespan` runs `bootstrap.lifecycle.startup(adopt_existing=True)` → `build_runtime()` → `approval_manager.startup_crash_recovery_sweep()` → `orchestrator.recover_durable_queue()` → `input_arbiter.start()` (if enabled).
  4. `assistant.start()` boots voice, audio runtime, `ConversationSession`, `DesktopContextManager`, `WakeWordService`, `ProactiveEngine`.
  5. Enters `shutdown_event.wait(timeout=1.0)` loop; terminates with Steps 1–8 clean shutdown.

---

## 4. Configuration Files & Environment Variables (Names Only — Zero Values)

- **`config/` files:** `apps.json`, `automation.yaml`, `config_schema.json` (JSON Schema Draft-07), `models_config.json`, `settings.json`, `settings.py` *(1,089L — missing `from typing import Optional, List` and `from __future__ import annotations`; breaks on Python 3.10–3.13)*.
- **`.env.example` variables (31 keys):** `OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL`, `GEMINI_API_KEY`, `SARVAM_API_KEY`, `OPENAI_API_KEY`, `SAM_REASONING_BASE_URL`, `SAM_REASONING_MODEL`, `SAM_VISION_BASE_URL`, `SAM_VISION_MODEL`, `SAM_LOCAL_TIMEOUT_SEC`, `SAM_ALLOW_CLOUD_FALLBACK`, `SAM_ALLOW_PAID_FALLBACK`, `LOCAL_LLM_ENDPOINT`, `LOCAL_LLM_MODEL`, `LOCAL_LLM_API_KEY`, `CHROME_CDP_URL`, `TELEMETRY_REFRESH_INTERVAL`, `ENABLE_FRONTEND`, `SAM_ENABLE_CONTINUOUS_PERCEPTION`, `SAM_PERCEPTION_ACTIVE_FPS`, `SAM_PERCEPTION_LOW_ACTIVITY_FPS`, `SAM_PERCEPTION_RING_MAX_FRAMES`, `SAM_PERCEPTION_RING_MAX_BYTES`, `SAM_PERCEPTION_HEARTBEAT_SECONDS`, `SAM_PERCEPTION_MAX_IMAGE_EDGE`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION`, `SAM_ENABLE_INPUT_ARBITRATION`, `SAM_ENABLE_EMERGENCY_STOP_HOOK`, `SAM_EMERGENCY_STOP_DOUBLE_ESCAPE_SECONDS`, `SAM_USER_TAKEOVER_ENABLED`, `SAM_REQUIRE_HEALTHY_INPUT_ARBITER_FOR_NATIVE_GUI`.
- **Additional runtime/env variables observed in code:** `SAM_AUTH_TOKEN`, `SAM_SERVER_USER_ID`, `SAM_DATA_DIR`, `SAM_LOG_DIR`, `SAM_CONFIG_DIR`, `SAM_DATABASE_PATH`, `SAM_MEMORY_DATABASE_PATH`, `SAM_CONTACTS_DATABASE_PATH`, `SAM_VECTOR_DIR`, `SAM_TRASH_DIR`, `SAM_DISABLE_INTERNAL_BACKEND`, `SAM_PYTHON_EXE`, `LOCALAPPDATA`, `SAM_MODEL_PROFILE`, `SAM_LLM_MODE`, `SAM_LOCAL_ENDPOINT_MODE`, `SAM_LOCAL_INPROCESS_FALLBACK`, `SAM_ENABLE_LAYA_VOICE`, `SAM_USE_PLAYWRIGHT_ARIA_REF`, `SAM_DEBUG_AUDIO_DUMP`, `SAM_DIAGNOSTIC_LOG_CONTENT`, `SAM_DISABLE_BACKGROUND_EPISODIC_LLM`, `TESTING`, `PYTEST_CURRENT_TEST`, `XAI_API_KEY`, `LOCAL_CONVERSATION_DEVICE`.
- **Frontend Vite env vars:** `VITE_BACKEND_URL`, `VITE_WS_URL`, `TAURI_DEV_HOST`.
- **Additional keys present in local `.env` (values NOT read/exposed):** `AI_PROVIDER`, `LOCAL_MODEL_PROFILE`, `GROQ_API_KEY`, `CHAT_MODEL`, `VISION_MODEL`, `EMBEDDING_MODEL`, `CONTINUOUS_LISTEN`, `ELEVEN_LABS_API_KEY` *(note: `GROQ_API_KEY` and `ELEVEN_LABS_API_KEY` have no active provider implementations verified in `providers/`)*.
- **Operating System Assumptions:** Strongly **Windows-specific** (`pywin32`, `comtypes`, `SendInput`, `WH_KEYBOARD_LL`/`WH_MOUSE_LL`, `PrintWindow`, `GetFinalPathNameByHandleW`, NSIS installer, `python314.dll`, `sam-backend.exe`, `%LOCALAPPDATA%\SAM`). No Docker/Kubernetes/CI deployment manifests exist.
