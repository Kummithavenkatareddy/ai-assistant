# 00 — Handover Summary for Academic Report Author

This folder contains the complete, read-only, implementation-verified technical analysis of **SAM — A Modular Agentic Framework for OS-Level Task Automation** (`automation/browser` @ `fc3ad19`). Zero application code was modified, zero dependencies were installed, and zero secrets are exposed.

---

## Answers to the 12 Required Handover Questions

1. **What is SAM's actual implemented architecture?**  
   A **headless Python FastAPI backend** serving a **Tauri 2 + React 19 + TypeScript Windows desktop application** over HTTP REST (`33` endpoints) and WebSocket (`WS /ws` with JSON events + binary `SAM1`/`SAM2` audio framing). Core backend layers are cleanly modularized under `bootstrap/`, `contracts/`, `agents/`, `orchestration/`, `execution/`, `interaction/`, `events/`, `persistence/`, `security/`, `memory/`, `providers/`, `perception/`, and `capabilities/`.

2. **Which modules are active?**  
   `bootstrap/`, `contracts/` (except partial `contracts/task_graph.py`), `agents/`, `orchestration/` (except partial `goal.py`, `aggregator.py`, `task_graph/engine.py`), `execution/`, `interaction/`, `events/`, `persistence/`, `security/`, `memory/`, `providers/` (OpenRouter, Gemini, local Qwen), `server/`, `services/` (`AssistantManager`, `ConfigManager`, audio), `frontend/`, `src-tauri/`, `build_packaging/`, and 9 of 10 `capabilities/` packages (`antigravity`, `browser`, `desktop`, `filesystem`, `spotify`, `terminal`, `utilities`, `vscode`, `whatsapp`). `perception/` is wired and active infrastructure, **disabled by default**. `capabilities/reference/` is `TEST-ONLY`. `models/resource_manager/` and `workflows/base/compiler.py` are `LEGACY`.

3. **What are the most important real classes?**  
   `AppRuntime`, `UnifiedInputPipeline`, `MainAgent`, `PydanticAIPlannerAgent`, `PydanticAIExecutionAgent` (`ExecutionAgent`), `VerifierAgent`, `BoundedAgentCallRunner`, `Orchestrator`, its 6 coordinators (`OutcomeEvaluationService`, `ApprovalResumptionCoordinator`, `TaskCancellationCoordinator`, `TaskContextController`, `PlanModificationCoordinator`, `DurableQueueRecoveryService`), `Planner`, `PlanValidator`, `DeterministicScheduler`, `TaskGraph`, `Task`, `AgentHarness`, `ToolCallingLayer`, `BaseTool`/`ToolContract`, `ToolRegistry`, `VerificationRegistry`, `ResourceManager`, `DesktopFocusManager`, `ApprovalManager`, `CapabilitySigner`, `PermissionManager`, `SafetyController`, `TaskStateStore`, `MemoryService`, `AuthoritativeMemoryStore`, `MemoryVectorStore`, `SamGatewayModel`, `EventBus`, and `WebSocketConnectionManager`.

4. **How are the three specialized agents implemented?**  
   All use `pydantic-ai-slim==2.66.0` bridged via `SamGatewayModel` (`providers/llm/pydantic_ai_adapter.py`) and `BoundedAgentCallRunner` (`agents/_concurrency.py`):
   - **Planner:** `PydanticAIPlannerAgent` (outputs `PlanProposalContract` DAGs) invoked by `Planner` and validated by `PlanValidator`.
   - **Executor:** `PydanticAIExecutionAgent` (implements `IExecutionAgent`), validates `StepExecutionRequest`, and executes steps via `AgentHarness.execute_assigned_step()` → `ToolCallingLayer`.
   - **Verifier:** `VerifierAgent` (implements `IVerifier`), performs read-only verification via `VerificationRegistry` and reconciles `OUTCOME_UNKNOWN`. *(Note: its LLM fallback `_evaluate_with_llm` has a static API mismatch bug under PydanticAI `2.66.0`.)*  
   *(A fourth triage agent, `MainAgent`, sits upstream in `UnifiedInputPipeline`.)*

5. **How does the central orchestrator coordinate them?**  
   `Orchestrator` (`orchestration/orchestrator.py`) admits tasks durably in `TaskStateStore`, invokes `Planner` + `PydanticAIPlannerAgent`, binds step identities, submits DAGs to `DeterministicScheduler`, triggers corrective replans when guarded criteria pass, and delegates approval resumption, cancellation, modification/fencing, context control, finalization, and startup recovery to its 6 composed coordinators.

6. **What is the exact end-to-end task flow?**  
   `Frontend/Voice` → `WS SUBMIT_COMMAND` (or `POST /api/commands`) → `UnifiedInputPipeline.submit()` → `MainAgent.classify()` → `Orchestrator.submit_task()` → `TaskStateStore (QUEUED→PLANNING)` → `Planner` / `PydanticAIPlannerAgent` / `PlanValidator` → `bind_graph_step_identities()` → `DeterministicScheduler` (`sam-worker`, resource locks, dispatch claims, safety lease) → `PydanticAIExecutionAgent.execute_step()` → `AgentHarness.execute_assigned_step()` → `ToolCallingLayer.execute_action()` → `BaseTool.execute()` / `_do_execute()` → `VerifierAgent.verify()` → `OutcomeEvaluationService.finalize_parent()` → `EventBus` → `WebSocketConnectionManager` → React UI.

7. **What actual API and WebSocket interfaces exist?**  
   `33` REST endpoints (no prefix; only `GET /health` omits `verify_token`), `WS /ws` with `16` inbound JSON command/audio types + binary `SAM1` frames, and outbound lifecycle/EventBus/TTS `SAM2` frames. `28` endpoints have frontend wrappers; `5` `/api/perception/*` endpoints have no frontend caller. No REST session CRUD endpoints exist.

8. **What SQLite and Chroma structures are used?**  
   No ORM is used. Custom migrations manage `schema_migrations`, `14` `task_approval` tables (incl. `canonical_tasks`, `trusted_approvals`, `execution_attempts`, `approval_audit_log`, `task_plans`, `task_modification_requests`), `1` `contacts.db` table, and `17` `memory.db` tables across **3 overlapping memory subsystems** (plus unmigrated `task_context_embeddings`). ChromaDB (`PersistentClient`, cosine HNSW) stores collection `"persistent_memories"` using a **local deterministic 384-dim hash/feature embedder (`sam-dense-v1`)**, not a neural embedding model.

9. **What security mechanisms are enforced?**  
   Loopback + optional shared `SAM_AUTH_TOKEN` (plain `!=`, open when unset), pure `PermissionManager` & `terminal_policy` (with prefix/operator bypasses & `DANGEROUS` downgrade), `ScopedFileSystemPolicy` + `PathSanitizer`, process-bound `ApprovalManager` (two-sided claim verification + minor fail-open `OperationalError`), ephemeral HMAC single-use `CapabilitySigner`, SHA-256 hash-chained `SecurityAuditLedger` (unanchored local DB), recursive forged-metadata rejection, `TaggedNativeInputDispatcher`, `SafetyController` emergency stop + HMAC reset, optional `WindowsInputArbiter` (off by default), and privacy-gated `PerceptionService` (off by default).

10. **What important differences exist between documented architecture and actual implementation?**  
    Python `3.14` lock-in vs claimed `3.10+`; OpenAI disabled behind `SAM_ALLOW_PAID_FALLBACK=false`; raw `sqlite3` (no ORM); no user-account auth/RBAC; 3 overlapping memory systems; 2 incompatible `IPlanner` ABCs & 3 task state enums; `AGENTS.md` Section 1 vs 2 shim contradiction; `AgentsView` & `SystemDiagnostics` displaying stale/hardcoded labels; `SettingsView` sending invalid lowercase `voice_provider` values; `AssistantManager.stop()` duplicate method bug; `VerifierAgent._evaluate_with_llm` API mismatch; `CancelTaskRequest` missing `session_id`; `models/resource_manager/` duplicate mirror.

11. **Is the generated UML Class Diagram implementation-exact?**  
    **Yes.** Both `SAM_Class_Diagram.puml` and `SAM_Class_Diagram.mmd` contain exclusively verified source classes, exact names, verified attributes/methods, and evidence-backed inheritance/composition/aggregation/dependency relationships with multiplicities. `.svg`/`.png` exports were **not** generated because no PlantUML/Mermaid/Graphviz renderer is installed locally (none installed per policy).

12. **What remains unverified?**  
    Live model inference (Qwen/OpenRouter/Gemini/Whisper/Kokoro), real Win32 hook/GUI automation timing, packaged Tauri NSIS sidecar launch, adversarial prompt-injection runtime testing, and current pass/fail results of the `235` backend and `13` frontend test files.

---

## Deliverable Index

- `00_HANDOVER_SUMMARY.md` — This executive summary
- `01_PROJECT_OVERVIEW.md` — Architecture, stack, entry points, module status
- `02_CLASS_INVENTORY.md` — Detailed class/interface/model/TS/Rust inventory
- `03_CLASS_RELATIONSHIPS.md` — Verified UML relationships & multiplicities
- `04_API_AND_WEBSOCKET_INVENTORY.md` — All 33 REST endpoints, WS protocol & flow coverage
- `05_DATABASE_AND_MEMORY_SCHEMA.md` — SQLite DDL inventory, ChromaDB, memory subsystems
- `06_TASK_WORKFLOW_AND_STATES.md` — End-to-end execution trace & state machines
- `07_SECURITY_AND_PERMISSIONS.md` — Security controls, triggers, bypasses & limitations
- `08_FRONTEND_AND_DEPLOYMENT.md` — React UI, Tauri 2 shell, PyInstaller, env var names
- `09_UML_VALIDATION_REPORT.md` — Validation checks, 12 static bugs, doc drift, gaps
- `10_EVIDENCE_MATRIX.csv` — 73 line-cited findings with confidence ratings
- `SAM_Class_Diagram.puml` — Implementation-exact PlantUML class diagram
- `SAM_Class_Diagram.mmd` — Implementation-exact Mermaid class diagram
