# SAM — Phase 9R-A Directory Responsibility Map
## Audit Date: 2026-11-25

---

## Directory Inventory

### Root Level

| Path | Purpose | Layer | Key Files | Files | LOC | Runtime Relevance | Action | Reason |
|---|---|---|---|---|---|---|---|---|
| `/` | Repository root, entry point | Infrastructure | `main.py`, `requirements.txt`, `pytest.ini` | 24 | ~100k | ACTIVE_PRODUCTION | KEEP | Root entry point |
| `/.agents/rules/` | AGY workspace coding rules | Development | `*.md` rule files | ~3 | ~50 | DEVELOPMENT_ONLY | KEEP | AI assistant context |
| `/.sam_trash/` | Soft-delete holding area | Archive | Various deleted files | ~10 | — | DOCUMENTATION | ARCHIVE_CANDIDATE | Dated 8-Nov-2026; not production |

---

### `config/`

| Field | Value |
|---|---|
| Path | `config/` |
| Purpose | Runtime application configuration (settings, model selection, app registry) |
| Layer | Configuration |
| Key Files | `settings.py`, `settings.json`, `models_config.json`, `apps.json`, `automation.yaml` |
| Files | 6 |
| LOC | ~300 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Primary Consumers | `services/assistant_manager.py`, `providers/`, `config/settings.py` |
| Action | KEEP |
| Reason | Clean, single-purpose configuration directory |
| Coherent Purpose? | YES |
| Overlaps? | NO |

---

### `contracts/`

| Field | Value |
|---|---|
| Path | `contracts/` |
| Purpose | Shared runtime-neutral contracts: Pydantic models, enums, interfaces for all architectural boundaries |
| Layer | Contracts (runtime-neutral) |
| Key Files | `tool.py` (BaseTool), `task_state.py`, `action_result.py`, `schemas.py`, `agents/*.py` |
| Files | ~18 |
| LOC | ~2,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Primary Consumers | All layers: core, execution, security, server, tests |
| Dependency Direction | Should depend on NOTHING else in the project |
| Action | KEEP |
| Reason | Well-structured; enforces contract neutrality. `agents/` sub-namespace for agent interface contracts is appropriate |
| Coherent Purpose? | YES |
| Overlaps? | Partial overlap with `core/session/contracts.py` |

> [!IMPORTANT] `contracts/` must remain free of runtime dependencies. This is currently approximately satisfied but requires enforcement.

---

### `core/`

| Field | Value |
|---|---|
| Path | `core/` |
| Purpose | Core application logic — orchestration, scheduling, harness, state store, context, routing |
| Layer | Application Core |
| Key Files | `orchestrator.py`, `task_state_store.py`, `unified_input_pipeline.py`, `agent_harness.py` |
| Files | ~65 |
| LOC | ~25,000+ |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | SPLIT + REFACTOR |
| Reason | **`core/` is a catch-all god directory** containing both active production code AND legacy code that should be separated |
| Coherent Purpose? | **NO** — contains: active orchestrator, legacy orchestrator (executive_agent.py), legacy scheduler (task_scheduler.py), harness, state store, context, routing, planning, interaction — too many responsibilities |
| Overlaps? | YES — many overlapping responsibilities |

**Critical files inside `core/`:**

| File | LOC | Status | Action |
|---|---|---|---|
| `core/orchestrator.py` | 2,700 | ACTIVE — central Orchestrator | REFACTOR (split into focused files) |
| `core/executive_agent.py` | 3,012 | **LEGACY** — old orchestrator/goal runner | DELETE_CANDIDATE (after migration verification) |
| `core/task_scheduler.py` | 1,772 | **LEGACY** — old scheduler | DELETE_CANDIDATE (after `core/scheduler/` confirmed canonical) |
| `core/task_state_store.py` | 2,390 | ACTIVE — authoritative persistence | KEEP (refactor internal complexity) |
| `core/unified_input_pipeline.py` | 717 | ACTIVE — input ingestion | KEEP |
| `core/agent_harness.py` | 1,189 | ACTIVE — execution harness | KEEP |
| `core/harness/harness.py` | 284 | **LEGACY** — SamHarness | DELETE_CANDIDATE |
| `core/scheduler/scheduler.py` | 1,601 | ACTIVE — DeterministicScheduler | KEEP |
| `core/coordinator/coordinator.py` | 436 | ACTIVE — V2 coordinator | KEEP |
| `core/planner/` | ~400 | ACTIVE — V2 planner | KEEP |
| `core/task_graph/` | ~600 | ACTIVE — task graph model | KEEP |
| `core/workflow_engine.py` | — | REVIEW — relates to `workflows/` | REVIEW_REQUIRED |
| `core/workflow_state_machine.py` | — | LIKELY LEGACY — moved to `workflows/` | REVIEW_REQUIRED |

---

### `execution/`

| Field | Value |
|---|---|
| Path | `execution/` |
| Purpose | Execution layer: agents, tool calling, adapters, drivers, verification |
| Layer | Execution |
| Key Files | `agents/main_agent.py`, `agents/execution_agent.py`, `tools/calling_layer.py` |
| Files | ~50 |
| LOC | ~12,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP (reorganize sub-directories) |
| Reason | Well-structured execution layer with clear responsibilities |
| Coherent Purpose? | YES |
| Overlaps? | Partial — `execution/adapters/` and `capabilities/` both represent capability-specific logic |

**Sub-directories:**

| Sub-dir | Purpose | Action |
|---|---|---|
| `execution/agents/` | Production agent implementations (Main, Planner, Executor, Verifier) | KEEP |
| `execution/adapters/` | BaseTool implementations for each capability | KEEP — but consider merging with `capabilities/` |
| `execution/drivers/` | Hardware/OS drivers (Chrome, desktop, Spotify, WhatsApp) | KEEP |
| `execution/tools/` | ToolRegistry, ToolCallingLayer, ToolCallRequest | KEEP |
| `execution/verification/` | Verifier implementations per capability | KEEP |
| `execution/security/` | PathSanitizer | KEEP |

---

### `security/`

| Field | Value |
|---|---|
| Path | `security/` |
| Purpose | Security subsystem: trusted approval lifecycle, capability signing, audit ledger, permissions |
| Layer | Security |
| Key Files | `approval_manager.py`, `capability.py`, `permission_manager.py`, `audit_ledger.py` |
| Files | 6 |
| LOC | ~3,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP |
| Reason | Security must remain independent. Well-separated from agent reasoning. |
| Coherent Purpose? | YES |
| Overlaps? | None significant |

---

### `server/`

| Field | Value |
|---|---|
| Path | `server/` |
| Purpose | FastAPI REST + WebSocket server (Tauri backend) |
| Layer | Presentation/Transport |
| Key Files | `app.py`, `router.py`, `ws.py`, `lifecycle.py`, `auth.py` |
| Files | 8 |
| LOC | ~3,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP |
| Reason | Clean server layer. Well-scoped. |
| Coherent Purpose? | YES |
| Overlaps? | None |

---

### `services/`

| Field | Value |
|---|---|
| Path | `services/` |
| Purpose | Application services: AssistantManager (god class), audio, voice, TTS, STT, wake word |
| Layer | Service / Infrastructure |
| Key Files | `assistant_manager.py`, `audio/`, `voice/`, `tts_service.py`, `wake_word_service.py` |
| Files | ~30 |
| LOC | ~6,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | SPLIT + REFACTOR |
| Reason | `assistant_manager.py` (907 LOC) mixes orchestration, voice loop, audio management, session lifecycle, event routing — a god class |
| Coherent Purpose? | **PARTIALLY** — audio and voice sub-modules are well-scoped; AssistantManager is not |
| Overlaps? | YES — `services/action_executor.py` overlaps with `execution/` layer |

---

### `providers/`

| Field | Value |
|---|---|
| Path | `providers/` |
| Purpose | LLM gateway and STT provider adapters |
| Layer | Infrastructure / Adapters |
| Key Files | `llm/pydantic_ai_adapter.py`, `stt/stt_provider.py` |
| Files | ~15 |
| LOC | ~2,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP |
| Reason | Clean provider adapter pattern |
| Coherent Purpose? | YES |

---

### `pipelines/`

| Field | Value |
|---|---|
| Path | `pipelines/` |
| Purpose | Voice pipeline: STT, TTS, quality gate, speech input runtime |
| Layer | Infrastructure |
| Key Files | `voice/pipeline.py`, `voice/speech_input_runtime.py`, `voice/tts_runtime.py` |
| Files | ~10 |
| LOC | ~2,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP |
| Reason | Coherent voice pipeline. Distinct from services/audio (hardware ownership). |
| Coherent Purpose? | YES |

---

### `capabilities/`

| Field | Value |
|---|---|
| Path | `capabilities/` |
| Purpose | High-level capability modules (browser, Spotify, WhatsApp) with domain logic |
| Layer | Capability / Application |
| Key Files | `browser/capability.py`, `browser/decision_engine.py`, `spotify/capability.py` |
| Files | ~40 |
| LOC | ~5,000 |
| Runtime Relevance | ACTIVE_PRODUCTION / OPTIONAL_PRODUCTION |
| Action | KEEP (consolidate with execution/adapters/) |
| Reason | Contains important domain-specific browser intelligence; fragmented from `execution/drivers/browser/` and `execution/adapters/browser.py` |
| Coherent Purpose? | PARTIALLY — `capabilities/browser/` is comprehensive; `capabilities/spotify/` and `capabilities/whatsapp/` are thin |
| Overlaps? | YES — overlaps with `execution/adapters/`, `execution/drivers/`, and `workflows/` |

---

### `memory/`

| Field | Value |
|---|---|
| Path | `memory/` |
| Purpose | Memory subsystem: episodic memory, vector store, embeddings, hybrid retrieval |
| Layer | Persistence / Memory |
| Key Files | `memory_manager.py`, `episodic_memory.py` |
| Files | ~15 |
| LOC | ~3,000 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP |
| Reason | Coherent memory subsystem |

---

### `workflows/`

| Field | Value |
|---|---|
| Path | `workflows/` |
| Purpose | Legacy workflow state machine implementations |
| Layer | LEGACY / Orchestration |
| Key Files | `browser/workflow.py`, `whatsapp/workflow.py`, `spotify/workflow.py` |
| Files | ~12 |
| LOC | ~1,500 |
| Runtime Relevance | UNKNOWN — may be superseded by capabilities/ and task graph planner |
| Action | REVIEW_REQUIRED |
| Reason | The `Orchestrator` imports `workflow_state_machine.py` (from core), but the relationship between `workflows/` directory and the active orchestration pipeline needs verification |
| Coherent Purpose? | YES (each workflow is scoped) |
| Overlaps? | YES — overlaps with `capabilities/`, `execution/adapters/`, and `core/orchestrator.py` workflow routing |

---

### `frontend/`

| Field | Value |
|---|---|
| Path | `frontend/` |
| Purpose | React + TypeScript desktop UI (Tauri frontend) |
| Layer | Presentation |
| Key Files | `src/App.tsx` (905 LOC), audio services, WebSocket services |
| Files | ~43 TypeScript/TSX |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP (split App.tsx) |
| Reason | App.tsx at 905 LOC handles too many concerns: audio state, WebSocket, tasks, approvals, navigation |
| Coherent Purpose? | PARTIALLY — good component decomposition but App.tsx is a god component |

---

### `src-tauri/`

| Field | Value |
|---|---|
| Path | `src-tauri/` |
| Purpose | Tauri 2 Rust host: Python backend sidecar launch, native dialogs, process management |
| Layer | Native Host |
| Key Files | `Cargo.toml`, `src/main.rs`, `src/lib.rs` |
| Files | 6 |
| Runtime Relevance | ACTIVE_PRODUCTION |
| Action | KEEP |
| Coherent Purpose? | YES |

---

### `tests/`

| Field | Value |
|---|---|
| Path | `tests/` |
| Purpose | Complete test suite |
| Layer | Testing |
| Files | ~171 |
| Runtime Relevance | TEST_ONLY |
| Action | KEEP |
| Sub-directories | architecture, capabilities, contracts, core, database, e2e, execution, hardening, memory, orchestration, packaging, pipelines, planning, providers, routing, runtime, security, server, services, stt, whatsapp, workflows |

---

### `docs/`

| Field | Value |
|---|---|
| Path | `docs/` |
| Purpose | Architecture documentation, audit reports |
| Layer | Documentation |
| Action | KEEP (reorganize) |
| Reason | Root-level `.md` files (`ARCHITECTURE.md`, `DECISIONS.md`, etc.) should eventually be consolidated here |

---

### `scripts/`

| Field | Value |
|---|---|
| Path | `scripts/` |
| Purpose | Development scripts, smoke tests, benchmark tools |
| Layer | Development |
| Files | ~30 |
| Runtime Relevance | DEVELOPMENT_ONLY |
| Action | KEEP |
| Coherent Purpose? | YES |

---

### `orchestration/`

| Field | Value |
|---|---|
| Path | `orchestration/` |
| Purpose | UNCLEAR — appears to be legacy/stub directory |
| Layer | UNKNOWN |
| Files | Unknown |
| Runtime Relevance | UNKNOWN |
| Action | REVIEW_REQUIRED |
| Reason | Need to inspect contents to determine if active or legacy |

---

### `infrastructure/`

| Field | Value |
|---|---|
| Path | `infrastructure/` |
| Purpose | Infrastructure utilities |
| Layer | Infrastructure |
| Action | REVIEW_REQUIRED |
| Reason | Need to inspect contents |

---

### `build_packaging/`

| Field | Value |
|---|---|
| Path | `build_packaging/` |
| Purpose | PyInstaller spec file and build script for Tauri sidecar packaging |
| Layer | Build/Packaging |
| Key Files | `build_sidecar.py`, `sam-backend.spec` |
| Files | 2 |
| Runtime Relevance | STARTUP_ONLY (packaging time) |
| Action | KEEP |

---

## Summary of Actions Required

| Action | Directories |
|---|---|
| KEEP | `contracts/`, `security/`, `server/`, `providers/`, `pipelines/`, `memory/`, `src-tauri/`, `config/`, `tests/`, `scripts/`, `tools/`, `docs/` |
| SPLIT/REFACTOR | `core/` (too large and mixed), `services/` (AssistantManager god class) |
| MERGE (into `capabilities/`) | `execution/adapters/` (capability-specific), `workflows/` (capability-specific workflows) |
| REVIEW_REQUIRED | `orchestration/`, `infrastructure/`, `workflows/` |
| DELETE_CANDIDATE | `core/harness/` (legacy SamHarness) |
| ARCHIVE_CANDIDATE | `.sam_trash/` |
| GIT_CLEANUP | `agent/` (virtual env should be gitignored), `scratch/chrome_profile/` |
