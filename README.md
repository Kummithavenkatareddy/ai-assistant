# Sam — Windows Desktop AI Assistant

**Sam** is a modular Windows desktop AI agent and automation framework built on a FastAPI/Python agentic runtime, a React + TypeScript frontend (`frontend/`), and a Tauri 2 desktop shell (`src-tauri/`).

---

## Architecture Overview

Detailed package boundaries and canonical ownership are documented in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [AGENTS.md](AGENTS.md).

Canonical task execution pipeline:

```text
UnifiedInputPipeline -> MainAgent -> Orchestrator -> PlannerAgent
  -> TaskStateStore -> DeterministicScheduler -> PydanticAIExecutionAgent
  -> AgentHarness -> ToolCallingLayer -> BaseTool.execute -> VerifierAgent
```

- **Backend Runtime (`bootstrap/`, `agents/`, `orchestration/`, `execution/`, `capabilities/`, `interaction/`, `events/`, `persistence/`, `security/`, `providers/`):** Modular capability packages, PydanticAI structured agents under bounded concurrency, fail-closed capability enforcement, durable SQLite state & migrations, and read-only WebSocket/REST state projections (`server/`).
- **Desktop Frontend (`frontend/`):** React + TypeScript + Vite interface with WebSocket reconnection/`SYNC_REQUIRED` snapshot resync, approval queue lifecycle, and WebAudio capture/playback managers.
- **Native Shell (`src-tauri/`, `build_packaging/`):** Tauri 2 desktop container bundling the PyInstaller Python sidecar (`sam-backend`).

---

## Getting Started

### 1. Prerequisites
- Windows 10/11 (64-bit)
- Python 3.10+ (verified with Python 3.14)
- Node.js 20+ and Rust/Cargo (for frontend & Tauri desktop shell)

### 2. Environment Setup
```powershell
.\agent\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure `.env`
Copy `.env.example` to `.env` and configure API keys / external model endpoints (`OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `SARVAM_API_KEY`, `LOCAL_LLM_ENDPOINT`).

### 4. Running Sam
```powershell
# Run desktop backend server & runtime
.\agent\Scripts\python.exe main.py

# Or headless mode without HTTP server
.\agent\Scripts\python.exe main.py --headless --no-server
```

---

## Running Verification Suites

```powershell
# Full offline guarded backend regression suite
$env:TESTING="1"
.\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" -q --tb=short

# Architecture boundary & governance tests
.\agent\Scripts\python.exe -m pytest tests/architecture/ -q

# Cumulative offline acceptance suite
.\agent\Scripts\python.exe scripts/run_acceptance_9rc9.py

# Frontend tests & production build
cd frontend
npm test -- --run
npm run build
```
