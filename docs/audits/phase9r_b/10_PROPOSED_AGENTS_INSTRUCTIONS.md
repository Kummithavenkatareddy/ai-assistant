# Phase 9R-B — Proposed `AGENTS.md` / Agent Governance Instructions (`10_PROPOSED_AGENTS_INSTRUCTIONS.md`)

**Target Deployment (Phase `9R-D`):** Save as repository root `AGENTS.md` (and/or `.agents/rules/sam_architecture.md`) once `9R-C` consolidation completes.

---

```markdown
# SAM — Repository & Architecture Governance Rules (`AGENTS.md`)

## 1. Architecture & Canonical Ownership
SAM is a **Modular Monolith** structured around Clean Architecture + Ports & Adapters.
Every concern has **one canonical owner**:
- **Entry & Wiring:** `main.py` -> `bootstrap/`
- **Configuration:** `config/`
- **Pure Schemas & Interfaces:** `contracts/` (0 runtime imports; never import runtime layers here)
- **Pub/Sub & Telemetry Events:** `events/` (`events/bus.py`, `events/state.py`, `events/user_stream.py`)
- **SQLite Persistence:** `persistence/` (`persistence/database.py` is the SOLE resolver for `SAM_DATABASE_PATH` / DB files)
- **Memory & Prompt Assembly:** `memory/` (`MemoryManager`, `AuthoritativeMemoryStore`, `ContextAssembler`, `PromptBuilder`)
- **AI / Voice Providers & Resource Arbiter:** `providers/` (`providers/llm/gateway.py`, `providers/resource_manager/`)
- **Security & HITL Approvals:** `security/` (`ApprovalManager`, `CapabilitySigner`, `PermissionManager`, `AuditLedger`, `PathSanitizer`)
- **Domain Capabilities:** `capabilities/` (`browser/`, `whatsapp/`, `terminal/`, `spotify/`, `desktop/`, `filesystem/`, `vscode/`, `weather/`, `antigravity/`)
- **Tool Runtime:** `execution/` (`ToolCallingLayer`, `ToolRegistry`, `BaseTool`, `AgentHarness`, `vision/`)
- **PydanticAI Agents:** `agents/` (`MainAgent`, `PlannerAgent`, `ExecutionAgent`, `VerifierAgent`)
- **Orchestration & Scheduling:** `orchestration/` (`UnifiedInputPipeline`, `Orchestrator`, `DeterministicScheduler`, `task_graph/`, `resources/`, `cancellation/`)
- **Conversation & Voice Surface:** `interaction/` (`PendingInteractionManager`, `ConversationTaskRouter`, `interaction/voice/`)
- **HTTP / WebSocket API & Frontend:** `server/` (FastAPI), `frontend/` (React/TS), `src-tauri/` (Tauri 2)

## 2. Strictly Banned Legacy Patterns & Imports
- **NEVER** recreate or import deprecated subsystems: `ExecutiveAgent`, `TaskScheduler` (`core.task_scheduler`), `SamHarness`, `ActionExecutor`, `core.fast_router`, `core.intent_router`, `core.llm_router`, `core.multi_level_decision_router`, `core.workflow_engine`, `core.workflow_planner`, `workflows.whatsapp.langgraph_workflow`, or `core.coordinator`.
- **NEVER** call LLM providers or UIA drivers directly from `security/` or `server/`.
- **NEVER** override `BaseTool.execute()` in capability/tool subclasses — always implement `_do_execute()` so fail-closed `ExecutionCapability` verification executes on every call.
- **NEVER** hardcode relative SQLite paths (`"database/memory.db"`, `"database/sam.db"`). Always call `persistence/database.py` helpers so `SAM_DATABASE_PATH` / `TESTING=1` isolates every test run.
- **NEVER** write debug `.wav` files at repository root (`TTSRuntime` dumps must stay gated behind `SAM_DEBUG_AUDIO_DUMP=1`).

## 3. Repository Hygiene & Safety Rules
- **NEVER** track or commit virtualenvs (`agent/`), model weights/caches (`models/`), runtime `.db` / `-wal` / `-shm` files (`database/`), `.env`, or Chrome user profiles (`scratch/chrome_profile/`).
- **NEVER** run hardware-side-effecting scripts or live WhatsApp/Spotify/Chrome drivers in unit/CI test runs (`TESTING=1`). Use isolated `%TEMP%` SQLite paths and mocked ports.
- Always use `agent\Scripts\python.exe` on Windows when executing Python tooling or pytest.

## 4. Mandatory Change Gates
1. Any new module must fit one canonical package and obey the `importer -> imported_module` layer matrix (`09_DEPENDENCY_AND_ARCHITECTURE_RULES.md`).
2. Before deleting any file, verify `0` static importers, `0` dynamic callers, migrated/retired tests, and migrated unique helpers.
3. Every structural change must keep these checks green in isolated `%TEMP%`:
   - `pytest tests/architecture/test_architecture_rules.py`
   - Combined Phase 9D backend suite (`494+` tests)
   - `frontend/`: `npm test -- --run` and `npm run build`
```
