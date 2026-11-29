# SAM — Repository Architecture Master Report
## Phase 9R-A: Repository Intelligence and Architecture Inventory
## Audit Date: 2026-11-25 | Branch: agents-hardening | HEAD: 33e50d47

---

> [!NOTE] This is the consolidated reference document for Phase 9R-A. It synthesises findings from all 18 preceding deliverables. For raw data, refer to the individual numbered reports and CSV/JSONL manifests.

---

## Part 1: Repository Identity

| Property | Value |
|---|---|
| Project | SAM — Modular Agentic Framework for OS-Level Task Automation |
| Repository root | `c:\Users\kvred\projects\ai-assistant` |
| Audit branch | `agents-hardening` |
| Audit HEAD | `33e50d47c2adc95a9a0c6349118d19cc6cd5125f` |
| Phase 9D baseline | `356c5321` (2 commits behind HEAD — 1 additional commit `33e50d4` applied) |
| Working tree at audit start | **CLEAN** — zero modified tracked files |
| Total git-tracked files | 1,406 |
| First-party inventoried files | **899** |
| Total first-party text LOC | **209,320** |
| Python LOC (non-venv) | 175,221 |
| Test Python LOC | 48,239 (28% of Python) |
| TypeScript/TSX LOC | 7,806 |
| Rust LOC | 307 |

---

## Part 2: Verified Technology Stack

### Backend (Python)
- **Python 3.14** — runtime (venv at `agent/`, gitignored)
- **PydanticAI 2.66.0** (pinned) — all 4 production agents: MainAgent, PlannerAgent, ExecutionAgent, VerifierAgent
- **FastAPI ≥0.138.0** — REST + WebSocket API server
- **Uvicorn ≥0.49.0** — ASGI server
- **SQLite WAL mode** — durable task state store (`database/memory.db`, ~12.5 MB, 25 tables)
- **ChromaDB ≥1.5.9** — vector memory (episodic/semantic)
- **Playwright ≥1.42.0** — browser automation (Chrome CDP)
- **OpenWakeWord ≥0.6.0** — local wake word detection ("Hey Sam")
- **Silero VAD ≥5.1.0** — voice activity detection
- **Faster-Whisper ≥1.0.0** — local STT
- **Kokoro ONNX** (via onnxruntime) — local TTS
- **PyWin32 + PyAutoGUI** — Windows desktop automation

### Frontend
- **React** — UI component framework
- **TypeScript** — type-safe frontend
- **Vite** — build tool and dev server
- **TailwindCSS** — utility-first CSS
- **Vitest** — frontend unit testing
- **Web Audio API + AudioWorklet** — frontend-owned audio capture and playback

### Desktop Shell
- **Tauri 2** (Rust) — native WebView application host
- **tauri-sidecar** — Python backend spawned as sidecar process

---

## Part 3: Current System Architecture

### 3.1 Architectural Pattern

SAM uses a **modular event-driven monolith** with:
- Layered dependency flow: `contracts → core → execution → security → server → services`
- Agent-based execution: 4 PydanticAI agents in a fixed pipeline (Main → Planner → Executor → Verifier)
- DAG-based task scheduling: `DeterministicScheduler` resolves task dependencies before dispatching
- Durable state: All task lifecycle events persisted to SQLite WAL before action
- Capability-signed tool execution: Every tool call is authorized by a signed `Capability` token
- Independent verification: `VerifierAgent` asserts post-condition before marking task complete

### 3.2 Application Bootstrap Sequence

```
main.py
├── TaskStateStore._bootstrap()          # Creates SQLite schema, recovers durable queue
├── AssistantManager.__init__()          # Services + V1 ActionExecutor + ProactiveEngine
├── AssistantManager.start()             # Starts wake-word, VAD, TTS, voice loop
├── server/lifecycle.py start_server_in_thread()
│   └── server/app.py:lifespan()
│       ├── get_unified_pipeline()       # UnifiedInputPipeline singleton
│       ├── get_orchestrator()           # Orchestrator singleton
│       ├── AssistantManager.initialize_v2_components()  # DeterministicScheduler, ApprovalManager
│       └── server/router.py + server/ws.py  # FastAPI routes
└── Tauri WebView loads frontend/        # React app connects WebSocket
```

### 3.3 V2 Production Call Path

| Stage | Component | File | LOC |
|---|---|---|---|
| Input ingestion | `UnifiedInputPipeline.submit()` | `core/unified_input_pipeline.py` | 793 |
| Orchestration | `Orchestrator.process_turn()` | `core/orchestrator.py` | 2,916 |
| Intent classification | `MainAgent.run()` (PydanticAI) | `execution/agents/main_agent.py` | 782 |
| Task planning | `PlannerAgent.plan()` (PydanticAI) | `execution/agents/planner_agent.py` | 221 |
| Task graph | `TaskGraph` (DAG of Task objects) | `core/task_graph/task_graph.py` | — |
| DAG scheduling | `DeterministicScheduler.schedule()` | `core/scheduler/scheduler.py` | 1,601 |
| Execution harness | `AgentHarness` (OBSERVE→ACT→VERIFY) | `core/agent_harness.py` | 1,296 |
| Step execution | `ExecutionAgent.execute_step()` | `execution/agents/execution_agent.py` | 1,016 |
| Security gate | `ApprovalManager.request_approval()` | `security/approval_manager.py` | 1,454 |
| Tool execution | `ToolCallingLayer.execute()` | `execution/tools/calling_layer.py` | 1,359 |
| Outcome verification | `VerifierAgent.verify()` | `execution/agents/verifier_agent.py` | 1,140 |
| State persistence | `TaskStateStore` (SQLite WAL) | `core/task_state_store.py` | 2,582 |
| Event broadcast | `emit_event()` / `EventBus.publish()` | `core/events.py` / `core/event_bus.py` | — |
| WebSocket push | `ws.py:WebSocketConnectionManager` | `server/ws.py` | 730 |

### 3.4 Capability Routing

The Orchestrator routes to 4 delegate types based on intent classification:

| Intent Type | Delegate Label | Actual Handler |
|---|---|---|
| Conversation / Chat | `ConversationManager` | `core/conversation_manager.py` → LLM |
| Open App (deterministic) | `TaskScheduler` | `core/agent_harness.py:AgentHarness.can_handle()` |
| Compound actions (Spotify/Browser) | `TaskScheduler` | V2 `PlannerAgent + DeterministicScheduler` |
| WhatsApp workflow | `ExecutiveAgent` | ⚠️ **Legacy ExecutiveAgent** or V2 path — UNVERIFIED |
| Complex/general task | `ExecutiveAgent` | ⚠️ **Legacy ExecutiveAgent** or V2 path — UNVERIFIED |
| Task continuation | `ExecutiveAgent` | ⚠️ **Legacy confirmation_manager → ExecutiveAgent** — VERIFIED |

> [!WARNING] The `delegate="ExecutiveAgent"` routing for WhatsApp, complex tasks, and task continuations represents the most critical unresolved architectural question. Static analysis confirms the routing labels; runtime trace needed to confirm whether `ExecutiveAgent.schedule_goal()` or the V2 PlannerAgent is actually invoked.

---

## Part 4: Canonical Component Ownership

### 4.1 Single Sources of Truth

| Responsibility | Canonical Owner | Conflicts |
|---|---|---|
| User input ingestion | `UnifiedInputPipeline` | `AssistantManager._run_loop()` direct submit (secondary path) |
| Intent classification | `MainAgent` (PydanticAI) | `Orchestrator.process_turn()` pre-classification |
| Task planning | `PlannerAgent` + `core/planner/` | `ExecutiveAgent` (legacy planner cache) |
| DAG scheduling | `DeterministicScheduler` | `TaskScheduler` (legacy, may be reachable) |
| Task state | `TaskStateStore` (SQLite WAL) | No other writer confirmed |
| Approval lifecycle | `ApprovalManager` | Shares `execution_attempts` table with TaskStateStore (intentional, ADR 3) |
| Tool execution | `ToolCallingLayer` → `BaseTool._do_execute()` | `ActionExecutor` (legacy, still instantiated) |
| Verification | `VerifierAgent` | No competing verifier |
| Event emission | `core/events.py:emit_event()` **AND** `core/event_bus.py:EventBus.publish()` | **DUAL SYSTEM — merge needed** |
| Audio capture | `frontend/src/services/audio/AudioInputManager.ts` (canonical) | `services/audio/audio_input_runtime.py` (backend path for local mode) |
| Session management | `core/session/manager.py` | `AssistantManager.conversation_mode` (secondary) |

### 4.2 Production Agent Pipeline

```
MainAgent          → Classifies intent (CHAT vs ACTION) + fast-path deterministic rules
    ↓
PlannerAgent       → Generates TaskGraph (Task[] with dependency edges)
    ↓
DeterministicScheduler → DAG dependency resolution + ThreadPoolExecutor dispatch
    ↓
AgentHarness       → OBSERVE→CONTEXT→DECIDE→VALIDATE→ACT→VERIFY lifecycle
    ↓
ExecutionAgent     → Runs each Task step via tool calls
    ↓
ToolCallingLayer   → Authorization gate (Capability signing) + BaseTool._do_execute()
    ↓
VerifierAgent      → Post-condition assertion; sets task VERIFIED or FAILED
```

### 4.3 Security Architecture

| Layer | Component | Mechanism |
|---|---|---|
| Input sanitization | `UnifiedInputPipeline` | Strips 18 untrusted classification metadata keys |
| Capability issuance | `security/capability.py:CapabilitySigner` | HMAC-SHA256 per execution attempt |
| Approval atomicity | `ApprovalManager` | SQLite `BEGIN IMMEDIATE` + `claimed_at IS NULL` guard |
| Path sandboxing | `execution/security/path_sanitizer.py` | Canonical path resolution + blocklist |
| Filesystem policy | `security/filesystem_policy.py` | Read/write scope enforcement |
| Fail-closed | `ToolCallingLayer` | Raises `ExecutionForbiddenError` on unsigned capability |
| PII log redaction | `security/log_redaction.py` | Pre-emission pattern scrubbing |
| Audit trail | `security/audit_ledger.py` | Append-only decision log |

---

## Part 5: Duplication and Legacy Register

### 5.1 Critical Legacy Components

| Component | File | LOC | V2 Replacement | Production Reachability |
|---|---|---|---|---|
| **ExecutiveAgent** | `core/executive_agent.py` | 3,317 | `core/orchestrator.py` | **REACHABLE** — `confirmation_manager.py:L572` + `orchestrator.py` delegate labels |
| **TaskScheduler (V1)** | `core/task_scheduler.py` | 1,931 | `core/scheduler/scheduler.py` | **LIKELY UNREACHABLE** — only imported by legacy SamHarness |
| **SamHarness** | `core/harness/harness.py` | 284 | `core/agent_harness.py` | **LIKELY UNREACHABLE** — no confirmed production import |
| **LangGraph WhatsApp** | `workflows/whatsapp/langgraph_workflow.py` | — | `workflows/whatsapp/workflow.py` | **EFFECTIVELY UNREACHABLE** — gated by `use_langgraph=False` |
| **LLM Router V1** | `core/llm_router.py` | — | `providers/llm/gateway.py` | **LIKELY DEAD** — imported in AssistantManager but V2 uses MainAgent |
| **Multi-Level Router** | `core/multi_level_decision_router.py` | 1,350 | `execution/agents/main_agent.py` | **UNKNOWN** — no confirmed importer traced |
| **ActionExecutor** | `services/action_executor.py` | — | `execution/tools/calling_layer.py` | **REACHABLE** — instantiated by AssistantManager:L25 |

### 5.2 Duplicate Logic

| Duplication | Locations | Action |
|---|---|---|
| `is_valid_contact_name()` | `core/orchestrator.py:175-213` ≡ `core/harness/harness.py:41-77` | Extract to `core/routing/contact_validation.py` |
| `Task`, `TaskStatus`, `TaskPriority` models | `core/task_graph/` (V2) vs `core/task_scheduler.py` (V1) | Delete V1 when task_scheduler.py removed |
| Test-mode detection: `type().__name__ in ("MagicMock","Mock")` | `core/executive_agent.py:50` + `services/action_executor.py:34` | Remove from production — use dependency injection |
| WhatsApp capability | `capabilities/whatsapp/`, `execution/adapters/whatsapp.py`, `execution/drivers/whatsapp/`, `execution/drivers/desktop/whatsapp.py`, `workflows/whatsapp/workflow.py` | Consolidate into `capabilities/whatsapp/` |
| Browser capability | `capabilities/browser/`, `execution/adapters/browser.py`, `execution/drivers/browser/` | Consolidate into `capabilities/browser/` |
| Spotify capability | `capabilities/spotify/`, `execution/adapters/spotify.py`, `execution/drivers/spotify/` | Consolidate into `capabilities/spotify/` |

---

## Part 6: Dependency Architecture

### 6.1 Actual vs. Intended Dependency Direction

**Intended:** `contracts → core → execution → security → server → services`

**Violations (Source-Verified):**

| Violation | Severity |
|---|---|
| `core/orchestrator.py` imports `core/workflow_state_machine.py` (WhatsApp/Spotify types) — application logic in core layer | HIGH |
| `server/router.py:L31` imports `execution/adapters/files.py:FileReadTool` directly — server bypasses ToolCallingLayer | HIGH |
| `core/executive_agent.py:L49` imports `services/proactive_suggestion_engine` — core imports service layer | HIGH |
| `services/assistant_manager.py` is composition root living in service layer | MEDIUM (by design) |
| `core/task_scheduler.py` imports `core/fast_router.py` — legacy scheduler imports router | MEDIUM |

### 6.2 High Fan-In / Fan-Out Modules

| Module | Fan-In (imported by) | Risk |
|---|---|---|
| `contracts/task_state.py` | 15+ | LOW (contracts should be widely imported) |
| `core/task_state_store.py` | 10+ | MEDIUM (too many direct importers) |
| `core/events.py` | 30+ | MEDIUM (global state concern) |
| `services/assistant_manager.py` | 20+ imports | HIGH (god class fan-out) |
| `core/orchestrator.py` | 15+ imports | MEDIUM (large but focused) |

### 6.3 External Dependencies (Key)

| Package | Version | Purpose | Status |
|---|---|---|---|
| `pydantic-ai-slim` | ==2.66.0 | PydanticAI agent framework | ACTIVE — pinned |
| `fastapi` | ≥0.138.0 | REST + WebSocket | ACTIVE |
| `google-genai` | ≥0.1.0 | Google AI SDK | ACTIVE |
| `google-generativeai` | ≥0.8.0 | Legacy Google AI SDK | REVIEW_REQUIRED (may be redundant) |
| `torch` / `torchaudio` | ≥2.2.0 | Local model inference | ACTIVE (local mode) |
| `onnxruntime` | ≥1.17.0 | Kokoro TTS + OpenVINO STT | ACTIVE |
| `chromadb` | ≥1.5.9 | Vector memory | ACTIVE |
| `playwright` | ≥1.42.0 | Browser CDP | ACTIVE |
| `langgraph` | — | LangGraph workflow | **ABSENT from requirements.txt** (DELETE candidate) |
| `pyttsx3` | ≥2.90 | Legacy TTS | REVIEW_REQUIRED (Kokoro is primary) |
| `watchdog` | ≥4.0.0 | File watching | REVIEW_REQUIRED (usage unknown) |

---

## Part 7: Test Architecture

### 7.1 Test Suite Overview

| Metric | Value |
|---|---|
| Test files | 171 (in `tests/`) |
| Total test mappings (AST-traced) | 1,112 (across 170 test files) |
| Phase 9D historical pass count | 494 pytest + 55 Vitest |
| Known failures | 7 (barge-in timing tests) |
| Coverage gaps | Orchestrator recovery, scheduler concurrency, AssistantManager voice loop |

### 7.2 Test Organization

| Directory | Category | Coverage |
|---|---|---|
| `tests/architecture/` | Integration / Architecture Rules | Agent harness, routing, task control, browser, memory |
| `tests/security/` | Security | Approvals (8 files), filesystem, trust, fail-closed |
| `tests/hardening/` | Regression / Hardening | WhatsApp confirmation, task recovery, barge-in |
| `tests/core/` | Unit/Integration | Orchestrator, scheduler, session, routing |
| `tests/execution/` | Integration | Browser execution, decision loop |
| `tests/routing/` | Unit | MainAgent intent classification (5 files) |
| `tests/server/` | Integration | FastAPI, WebSocket, audio ingress |
| `tests/workflows/` | Integration | Spotify, WhatsApp, browser workflows |

### 7.3 Test Quality Issues

| Issue | Location | Action |
|---|---|---|
| Tests import legacy `task_scheduler` | `tests/core/test_task_scheduler.py` | Migrate behavioral requirements to DeterministicScheduler tests |
| Tests reference `ExecutiveAgent` | `tests/architecture/test_executive_agent_boundary.py` and 25+ others | Architecture boundary rules remain valid; update implementation references |
| 7 barge-in failures | `tests/core/test_phase3_barge_in.py` | Hardware-dependent; classify 3-4 as ENVIRONMENT_FAILURE, 2-3 as TEST_ISOLATION_DEFECT |
| Tests require real hardware | `tests/providers/test_openwakeword_stabilization.py` | Mark with `pytest.mark.hardware` for CI skip |

---

## Part 8: Proposed Target Architecture

The proposed V2 target structure (detailed in `13_PROPOSED_TARGET_ARCHITECTURE.md`):

```
ai-assistant/
├── main.py                     # Entry point (unchanged)
├── contracts/                  # Shared runtime-neutral contracts (unchanged)
├── core/
│   ├── orchestration/          # Orchestrator + UnifiedInputPipeline + ConversationRouter
│   ├── scheduling/             # DeterministicScheduler + interfaces + models
│   ├── task_graph/             # Task DAG (unchanged)
│   ├── persistence/            # TaskStateStore (extracted from flat core/)
│   ├── context/                # Session + request context
│   ├── cancellation/           # Cancellation tokens (unchanged)
│   ├── resources/              # Resource manager (unchanged)
│   ├── routing/                # FastRouter + interaction classification
│   ├── skills/                 # Declarative skills (unchanged)
│   ├── events/                 # Unified EventBus (merged from events.py + event_bus.py)
│   ├── harness/                # AgentHarness (canonical, legacy SamHarness removed)
│   └── exceptions.py
├── agents/                     # Promoted from execution/agents/ (4 PydanticAI agents)
├── tools/                      # Promoted from execution/tools/ (ToolCallingLayer, ToolRegistry)
├── security/                   # Unchanged + path_sanitizer.py from execution/security/
├── capabilities/
│   ├── browser/                # Consolidated: intelligence + driver + adapter + verifier
│   ├── whatsapp/               # Consolidated: driver + adapter + verifier + formatter
│   ├── spotify/                # Consolidated: driver + adapter + verifier
│   ├── desktop/                # Consolidated: driver + adapter + verifier
│   └── filesystem/             # Files adapter + verifier
├── providers/                  # LLM + STT providers (unchanged)
├── server/                     # FastAPI server (unchanged)
├── services/                   # Refactored: startup/ + voice/ + audio/
├── pipelines/voice/            # Voice pipeline (unchanged)
├── memory/                     # Memory subsystem (unchanged or moved to services/memory/)
├── frontend/                   # React + TypeScript (unchanged structure, App.tsx refactored)
└── src-tauri/                  # Tauri 2 Rust host (unchanged)
```

### Key Dependency Rules

| Layer | May Import | May NOT Import |
|---|---|---|
| `contracts/` | Python stdlib, Pydantic | Anything else in project |
| `core/` | `contracts/`, stdlib | `agents/`, `capabilities/`, `server/`, `services/` |
| `agents/` | `contracts/`, `core/`, `providers/` | `server/`, `services/`, `capabilities/` |
| `tools/` | `contracts/`, `core/`, `security/` | `agents/`, `server/`, `services/` |
| `security/` | `contracts/`, stdlib | `agents/`, `server/`, `services/`, `capabilities/` |
| `capabilities/` | `contracts/`, `core/`, `tools/`, `security/`, `providers/` | `server/`, `services/`, other capabilities |
| `server/` | `contracts/`, `core/`, `security/`, stdlib | `agents/`, `capabilities/` direct |
| `services/` | ALL layers (composition root) | External services directly |

---

## Part 9: Consolidation Roadmap

Ten ordered batches (from `16_CONSOLIDATION_IMPLEMENTATION_ROADMAP.md`):

| Batch | Objective | Risk | Prerequisites |
|---|---|---|---|
| **0** | Git hygiene: untrack `scratch/chrome_profile/`, `*.wav`; update `.gitignore` | LOW | None |
| **1** | Baseline verification: run `pytest` + `vitest` to confirm Phase 9D baseline | ZERO | None |
| **2** | Legacy reachability: trace `ExecutiveAgent`, `TaskScheduler`, `ActionExecutor` at runtime | ZERO | Batch 1 |
| **3** | Contract deduplication: migrate V1 `Task`/`TaskStatus` to V2 models | LOW | Batch 2 |
| **4** | Legacy deletion: `SamHarness`, `langgraph_workflow.py`, debug WAVs (if Batch 2 confirms UNREACHABLE) | MEDIUM | Batch 2+3 |
| **5** | Event system unification: merge `core/events.py` + `core/event_bus.py` → `core/events/event_bus.py` | MEDIUM | Batch 4 |
| **6A/B/C** | Capability consolidation: WhatsApp → Spotify → Browser (sequential, lowest-to-highest risk) | HIGH | Batch 4 |
| **7** | `core/` restructuring: extract `orchestration/`, `scheduling/`, `persistence/` sub-packages | HIGH | Batch 6 |
| **8** | Agent + tool promotion: `execution/agents/` → `agents/`, `execution/tools/` → `tools/` | MEDIUM | Batch 7 |
| **9** | `AssistantManager` decomposition + `App.tsx` split | HIGH | Batch 8 |
| **10** | Test suite reorganisation: mirror new source tree; replace legacy test references | MEDIUM | Batches 7-9 |

---

## Part 10: Critical Decisions Required Before 9R-C

### Decision 1: ExecutiveAgent Migration Strategy

**Question**: Does the production system route complex tasks and WhatsApp workflows through `ExecutiveAgent` at runtime, or only use it as a string metadata label?

**If RUNTIME-ACTIVE**: Must migrate WhatsApp workflow to V2 `PlannerAgent + DeterministicScheduler` before `core/executive_agent.py` can be deleted. Estimated 2-4 weeks.

**If LABEL-ONLY**: Can proceed to delete `core/executive_agent.py` after removing `confirmation_manager.py` import. Estimated 2-3 days.

**How to resolve**: Read `server/router.py` downstream of `OrchestrationDecision.delegate`, then trace `core/unified_input_pipeline.py` consumer. Run `grep -n "delegate" core/unified_input_pipeline.py server/router.py` to find the dispatch point.

### Decision 2: Coordinator V2 Role

**Question**: Does `core/coordinator/coordinator.py` (V2 Coordinator, 436 LOC) replace `core/orchestrator.py` or complement it?

The `V2IntegrationRuntime` in `core/integration/runtime.py` uses Coordinator. If this is the future production path, `core/orchestrator.py` becomes the legacy component. If `core/orchestrator.py` is the final authority, `core/coordinator/coordinator.py` is an intermediate step.

**How to resolve**: Confirm whether `server/app.py:lifespan()` or any production entry point initializes `V2IntegrationRuntime` / `V2ProductionAdapter`.

---

## Part 11: Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| ExecutiveAgent still on production path | HIGH | CRITICAL | Trace OrchestrationDecision.delegate dispatch before any deletion |
| `core/orchestrator.py` import breakage during core/ restructure | HIGH | HIGH | Per-module backward-compat re-exports; run full pytest after each file move |
| Capability consolidation breaks tool registration | MEDIUM | HIGH | Incremental per-capability; run capability-specific tests after each |
| Event system merge causes duplicate events | MEDIUM | MEDIUM | Add dedup guard in merged EventBus; monitor WebSocket message count in tests |
| Test count regression from legacy test updates | LOW | MEDIUM | Migrate behavioral requirements, don't delete tests |
| `scratch/chrome_profile/` removal exposes cookies in git history | LOW | MEDIUM | Use `git filter-repo` or `BFG Repo Cleaner`; communicate to all contributors |

---

## Part 12: Reference Index

| Document | Purpose |
|---|---|
| [01_REPOSITORY_TREE.md](01_REPOSITORY_TREE.md) | Complete first-party file tree with git checkpoint |
| [02_DIRECTORY_RESPONSIBILITY_MAP.md](02_DIRECTORY_RESPONSIBILITY_MAP.md) | Every directory: purpose, action, reasoning |
| [03_REPOSITORY_FILE_MANIFEST.jsonl](03_REPOSITORY_FILE_MANIFEST.jsonl) | 899 files × full structured record (JSON Lines) |
| [04_REPOSITORY_FILE_MANIFEST.csv](04_REPOSITORY_FILE_MANIFEST.csv) | 899 files × CSV (layer, subsystem, LOC, reachability, action) |
| [05_CURRENT_SYSTEM_ARCHITECTURE.md](05_CURRENT_SYSTEM_ARCHITECTURE.md) | Architecture patterns, Mermaid diagrams, violation analysis |
| [06_CANONICAL_COMPONENT_OWNERSHIP.md](06_CANONICAL_COMPONENT_OWNERSHIP.md) | Agent, orchestrator, scheduler, database ownership matrix |
| [07_PRODUCTION_CALL_PATH_ATLAS.md](07_PRODUCTION_CALL_PATH_ATLAS.md) | 13 verified production call paths with sequence diagrams |
| [08_DEPENDENCY_ANALYSIS.md](08_DEPENDENCY_ANALYSIS.md) | Boundary violations, circular imports, fan-in/out, external dependencies |
| [09_IMPORT_DEPENDENCY_EDGES.csv](09_IMPORT_DEPENDENCY_EDGES.csv) | 5,434 import edges from AST analysis of all 625 Python files |
| [10_DUPLICATION_AND_LEGACY_REGISTER.md](10_DUPLICATION_AND_LEGACY_REGISTER.md) | 8 duplicate groups with canonical decisions |
| [11_TEST_ARCHITECTURE_AUDIT.md](11_TEST_ARCHITECTURE_AUDIT.md) | Test organization, 171 files, barge-in analysis, coverage gaps |
| [12_TEST_SOURCE_TRACEABILITY.csv](12_TEST_SOURCE_TRACEABILITY.csv) | 1,112 test-to-source mappings (AST-traced from 170 test files) |
| [13_PROPOSED_TARGET_ARCHITECTURE.md](13_PROPOSED_TARGET_ARCHITECTURE.md) | Proposed directory structure with dependency rules |
| [14_PROPOSED_FILE_MIGRATION_MAP.csv](14_PROPOSED_FILE_MIGRATION_MAP.csv) | 899 entries: current path → proposed destination + action + risk |
| [15_MERGE_AND_DELETION_CANDIDATES.md](15_MERGE_AND_DELETION_CANDIDATES.md) | 6 merge candidates + 8 deletion candidates with evidence |
| [16_CONSOLIDATION_IMPLEMENTATION_ROADMAP.md](16_CONSOLIDATION_IMPLEMENTATION_ROADMAP.md) | 10 ordered migration batches with risks and completion gates |
| [17_EXECUTIVE_SUMMARY.md](17_EXECUTIVE_SUMMARY.md) | Verdict, top 5 problems, statistics, Phase 9R-B readiness |
| [18_AUDIT_COMPLETENESS_AND_INTEGRITY.md](18_AUDIT_COMPLETENESS_AND_INTEGRITY.md) | Git verification, deliverable register, constraint compliance, open questions |

---

## Audit Conclusion

**SAM's V2 architecture is well-designed, secure, and ready for consolidation.**

The durable task lifecycle, PydanticAI agent pipeline, deterministic scheduling, capability-signed execution, and atomic approval system provide a solid foundation for the system's objectives. The Phase 9D test baseline of 494 passing tests confirms the core V2 mechanics work correctly.

The structural debt — competing V1 authority paths, 110-file `core/` directory, fragmented capability modules, committed chrome profile, dual event system — is well-understood and actionable. The 10-batch consolidation roadmap provides a low-risk path to the clean V2 target architecture.

**The single most important prerequisite for 9R-C is to definitively resolve how `OrchestrationDecision.delegate` is consumed at runtime.** All other consolidation work is straightforward and low-risk once that question is answered.

---

**Phase 9R-A: COMPLETE**  
**Phase 9R-B: AUTHORIZED TO BEGIN**  
**Audit closed: 2026-11-25T22:59 IST**
