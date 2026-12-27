# Phase V3-C.1 — 01. Dashboard Simplification

**Final Architecture Separation:**
- **Floating Dock (`ui/floating_dock.py`)** = sole conversational interaction UI (voice, text commands, responses, Permission Centre).
- **React Frontend (`frontend/src/App.tsx`)** = management, monitoring, diagnostics, history, and settings dashboard ONLY.
- **Backend (`main.py` / `AppRuntime`)** = sole audio, reasoning, execution, permission, and task-state authority.

## 1. Five Primary Navigation Sections (`frontend/src/components/common/Header.tsx`)

| Section | Purpose |
|---|---|
| **OVERVIEW** | Backend readiness & connection, model profile, active/queued task counts, safety latch & pending-request count (read-only notice directing approvals to Dock), canonical 4-agent role summary, recent task outcomes |
| **AGENTS** | `MainAgent`, `PlannerAgent`, `ExecutionAgent`, `VerifierAgent` status & assigned tasks (`AgentsView`) |
| **TASKS** | Active/queued/waiting/completed/failed/cancelled history, execution timelines, verified results, and artifacts inside `TaskDetailModal` (`TaskList`) |
| **SYSTEM** | CPU/RAM/GPU/NPU telemetry, OVMS/provider/browser/safety hook health, perception consent, read-only audio health, redacted logs (`SystemDiagnostics`) |
| **SETTINGS** | Model/provider, safety/privacy, dock & visualization preferences (`SettingsView`) |

## 2. Removed Competing Conversational & Audio Ownership

Removed completely from `frontend/src/App.tsx`:
- Chat composer (`PromptInput`), conversation view (`MessageList`), standalone `FilesView` tab, conversational landing page (`SAM` tab).
- All interactive microphone controls, `AudioInputManager` imports, `getUserMedia()` initialization, `AudioPlaybackManager` imports, `AudioContext` speech playback, and frontend TTS ACK ownership.
- Redundant **E-STOP** & **E-STOP LATCHED · RESET** safety controls preserved intentionally in `Header.tsx`.
- Task artifact access preserved inside `TaskDetailModal`.

## 3. Build & Bundle Impact

| Metric | Before (V3-C) | After (V3-C.1) | Change |
|---|---:|---:|---:|
| Modules transformed | `1,623` | **`1,609`** | `-14` |
| Main JS bundle | `446.35 kB` | **`339.42 kB`** | **`-106.93 kB (-24.0%)`** |
| Main JS gzip | `129.49 kB` | **`97.12 kB`** | **`-32.37 kB (-25.0%)`** |
| Production build time | `5.68 s` | **`2.62 s`** | **`-53.9%`** |
| Vitest suite | — | **`13/13 files, 81/81 tests passed`** | `5.66 s` |

Visual proof: `screenshots/01_simplified_dashboard_overview.png` (visually inspected — clean 5-tab layout, zero chat/mic/waveform controls).
