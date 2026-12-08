# Phase 9R-FC — Final Directory Purpose Inventory & Before/After Measurements (`06`)

---

## 1. Before-and-After Repository Source Measurements (`scratch/rfc_final_metrics.json`)

*(Identical scope: excludes `agent/`, `node_modules/`, `target/`, `database/`, `.env`, `scratch/`, and model weights.)*

| Metric | Before `9R-FC` (`rfc_baseline_inventory.json`) | After `9R-FC` (`rfc_final_metrics.json`) | Delta |
| :--- | :---: | :---: | :---: |
| Total First-Party Scanned Files | **1,003** | **996** *(+`9R-FC` audit deliverables separate)* | **-7 deleted** |
| Production Python Modules (`py_prod_modules`, incl. `5` protected `models/resource_manager/*.py`) | **413** | **408** (`403` active + `5` mirror) | **-5 modules** |
| Production Python LOC | **111,525** | **110,512** | **-1,013 LOC** |
| Frontend Source Files (`frontend/src/`) | **45** | **44** | **-1 file** |
| Frontend Source LOC | **8,033** | **7,897** | **-136 LOC** |
| Test Files (`tests/*.py`) | **192** (`51,835` LOC) | **192** (`51,818` LOC) | `0` files (`-17` LOC legacy removal) |
| Exact Duplicate `.py` Groups | `2` (`models/resource_manager` mirror) | `2` (same protected mirror only) | `0` unintended |
| Empty Directories | `2` (`cache/`, `.agents/rules/`) | **`0` source empty dirs** | **-2 removed** |
| Stale Generated Root Dirs Removed | `.sam_trash/` (`31`), `build/` (`18`), `dist/` (`10,680`) | **0 remaining** | **-10,729 generated files removed** |
| `__pycache__/` Dirs Cleaned in Batch 1 | `107` | Cleaned `106` pre-run (only active dirs recreated by test verification) | Clean |

---

## 2. Surviving Top-Level Directory Purpose Inventory (`scratch/rfc_dir_counts.json`)

| Directory | Classification | First-Party Files (`.py` / Total) | Source LOC | Purpose & Architectural Justification |
| :--- | :--- | :---: | :---: | :--- |
| **`agents/`** | Production | `6 / 6` | `3,805` | Sole canonical reasoning agents (`MainAgent`, `PlannerAgent`, `ExecutionAgent`, `VerifierAgent`) + `BoundedAgentCallRunner` |
| **`bootstrap/`** | Production | `4 / 4` | `816` | Composition root (`build_runtime`), capability/verifier wiring, ordered `startup()`/`shutdown()` lifecycle |
| **`contracts/`** | Production | `28 / 28` | `6,793` | Pure runtime-neutral Pydantic contracts, ABCs (`ToolContract`, `agents/*`), `Capability` specs, `EventEnvelope` |
| **`orchestration/`** | Production | `33 / 33` | `9,538` | `Orchestrator`, `DeterministicScheduler`, `TaskGraph`, `Planner`, `fast_path/`, `lifecycle/`, `recovery/`, `cancellation/` |
| **`execution/`** | Production | `15 / 15` | `4,235` | Domain-neutral execution framework (`AgentHarness`, `BaseTool`, `ToolCallingLayer`, `ToolRegistry`, `VerificationRegistry`, `resources/`) |
| **`capabilities/`** | Production | `127 / 127` | `33,190` | 9 consolidated domain packages (`antigravity`, `browser`, `desktop`, `filesystem`, `spotify`, `terminal`, `utilities`, `vscode`, `whatsapp`) |
| **`security/`** | Production | `8 / 8` | `3,089` | `ApprovalManager`, `CapabilitySigner`, pure `PermissionManager`, pure `terminal_policy`, `filesystem_policy`, audit ledger & redaction |
| **`persistence/`** | Production | `8 / 8` | `3,675` | `TaskStateStore`, canonical SQLite path resolver (`database.py`), versioned migrations (`v001`–`v003`) |
| **`events/`** | Production | `9 / 9` | `1,351` | Single canonical `EventBus` (with coalesced overflow listener), `RuntimeState`, `TelemetryCollector`, `user_stream`, `projections/` |
| **`interaction/`** | Production | `38 / 38` | `12,912` | `UnifiedInputPipeline`, `sessions/`, `context/`, `routing/`, `pending/`, `conversation/`, `voice/` turn coordination |
| **`memory/`** | Production | `12 / 12` | `4,750` | `MemoryManagerV2`, `LayeredMemoryManager`, `EpisodicMemoryManager`, embeddings, retrieval & storage |
| **`providers/`** | Production | `38 / 38` | `8,741` | External/local provider adapters (`llm/` gateway, `resource_manager/`, `stt/`, `vision/`, `voice/`, `wakeword/`) |
| **`server/`** | Production | `9 / 9` | `2,559` | FastAPI desktop server (`app.py`, `router.py`, `ws.py`, `auth.py`, `audio_ingress.py`, `schemas.py`) |
| **`core/`** *(justified transitional/shared)* | Production Shared | `29 / 29` | `6,032` | Preserved shared primitives (`cancellation/token`, `skills/*`, `system_events/*`, `task_context`, `slot_types`, `app_resolver`, `vision_manager`, `desktop_context_manager`, `proactive_engine`, etc.) after retiring `execution_failure.py` & `task_lifecycle.py` |
| **`services/`** *(justified hardware/OS layer)* | Production OS Services | `37 / 37` | `7,301` | Genuine hardware/perception/orchestration runtime services (`audio/` PortAudio & locks, `vision/` screen capture & UI grounding, `wakeword/` engine & speaker verification, `AssistantManager`, `ConfigManager`, `SpeechService`) |
| **`workflows/`** *(justified shared FSM base)* | Production FSM Base | `4 / 4` | `766` | Shared `BaseWorkflowStateMachine` + workflow `compiler` imported by capability workflows and `Orchestrator` |
| **`frontend/`** | Production UI | `0 / 58` *(44 `src/`)* | `12,367` | React + TypeScript UI, WebSocket/audio services, approval & task state, Vitest suite |
| **`src-tauri/`** | Production Host | `0 / 66` | `5,644` | Rust Tauri v2 native desktop shell, capabilities ACLs, icons |
| **`build_packaging/`** | Packaging | `1 / 2` | `135` | `sam-backend.spec` (`250` verified hidden imports) & `build_sidecar.py` |
| **`config/`** & **`assets/`** | Config / Assets | `1 / 6` + `0 / 1` | `1,113` | `config/settings.py` + YAML/JSON configs (`apps.yaml`, etc.); `assets/icon.ico` |
| **`logs/`** | Logging + Ignored Runtime Logs | `1 / 8` | `82` | Canonical `logs/logger.py` (only tracked file; `*.log` runtime logs gitignored) |
| **`tests/`** | Verification | `192 / 192` | `51,818` | Complete offline/integration/security/architecture test suite |
| **`scripts/`** & **`tools/`** | Dev / Hardware Tooling | `13 / 14` + `10 / 25` | `2,630` + `2,520` | Acceptance harnesses (`run_acceptance_9rc9.py`, `run_acceptance_9rd.py`), smoke scripts, wakeword training/eval tooling |
| **`docs/`** | Documentation | `0 / 210+` | `30,503` | Architecture reference, PRDs, `docs/implementation/`, `docs/audits/historical/` (`11` moved root docs), `docs/audits/phase9*` |

*Protected Local / Unscanned Roots Preserved Intact:* `.env`, `database/`, `models/` (weights + `models/resource_manager/` mirror), `scratch/` (local Chrome profile, backups, verification harnesses), `agent/` Python virtualenv, `frontend/node_modules/`.
