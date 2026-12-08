# SAM — Architecture & Package Ownership Guide

**System:** SAM — A Modular Agentic Framework for OS-Level Task Automation

**Governance Status:** Phase `9R-C9` Final Consolidation Complete

> [!NOTE]
> Historical phase audit reports in [docs/audits/historical/](audits/historical/) and [docs/audits/](audits/) reflect point-in-time consolidation milestones. Refer to this document and [AGENTS.md](../AGENTS.md) for authoritative current package ownership.

---

## 1. Canonical Execution Flow

```text
UnifiedInputPipeline -> MainAgent -> Orchestrator -> PlannerAgent
  -> TaskStateStore -> DeterministicScheduler -> PydanticAIExecutionAgent
  -> AgentHarness.execute_assigned_step -> ToolCallingLayer
  -> BaseTool.execute -> _do_execute -> VerifierAgent / DomainVerifier
```

---

## 2. Authoritative Package Map

| Package | Responsibility |
| :--- | :--- |
| `bootstrap/` | Sole composition root (`composition.py`), capability/verifier wiring (`capabilities.py`), ordered startup/shutdown lifecycle (`lifecycle.py`). |
| `contracts/` | Pure, runtime-neutral interfaces, Pydantic agent contracts, event envelopes, action results, capability metadata, and timeout resolvers. Zero upward runtime imports. |
| `agents/` | Authoritative PydanticAI agents (`main_agent.py`, `planner_agent.py`, `execution_agent.py`, `verifier_agent.py`) bounded by `BoundedAgentCallRunner` (`_concurrency.py`). |
| `orchestration/` | Execution coordination (`orchestrator.py`), DAG building/validation (`planning/`), worker scheduling (`scheduling/`), task graph state machine (`task_graph/`), recovery (`recovery/`), and lifecycle coordinators (`lifecycle/`). |
| `execution/` | Domain-neutral execution harness (`harness.py`), resource locks & desktop focus (`resources/`), tool base/registry/calling layer (`tools/`), and verification registry (`verification/`). |
| `capabilities/` | Modular OS/app automation domains (`browser/`, `whatsapp/`, `terminal/`, `spotify/`, `desktop/`, `filesystem/`, `vscode/`, `antigravity/`, `utilities/`) plus central `CapabilityRegistry` (`registry.py`). |
| `security/` | Offline policy engine (`permission_manager.py`, `terminal_policy.py`, `filesystem_policy.py`), HMAC `CapabilitySigner` (`capability.py`), durable HITL `ApprovalManager` (`approval_manager.py`), and log redaction (`log_redaction.py`). |
| `interaction/` | Canonical input ingestion (`input_pipeline.py`), session/turn state (`sessions/`), context assembly (`context/`), L1/pending/ownership routing (`routing/`), pending confirmations (`pending/`), conversation (`conversation/`), and voice session runtime (`voice/`). |
| `events/` | Single operational `EventBus` (`bus.py`), system runtime state (`state.py`), user event stream (`user_stream.py`), bounded telemetry (`telemetry.py`), and read-only projections (`projections/`). |
| `persistence/` | Authoritative SQLite store (`task_state_store.py`), hermetic DB resolution (`database.py`), and ordered migrations (`migrations/`). |
| `memory/` | Dual-scope conversation & episode strategy memory (`memory_manager.py`, `layered_memory_manager.py`, `episodic_memory.py`). |
| `providers/` | External model gateway (`llm/gateway.py`), PydanticAI adapter (`llm/pydantic_ai_adapter.py`), STT/TTS/wakeword/vision providers, and model resource manager (`providers/resource_manager/`). |
| `server/` | FastAPI HTTP/WebSocket bridge (`app.py`, `router.py`, `ws.py`, `auth.py`, `lifecycle.py`). Read-only subscriber of `EventBus`. |
| `frontend/` | React + TypeScript UI (Vitest-tested state selectors, audio worklet managers, approval lifecycle, WebSocket resync client). |
| `src-tauri/` | Tauri 2 native Windows shell bundling the React frontend and Python backend sidecar (`build_packaging/`). |

---

## 3. Non-Negotiable Architectural & Security Invariants

1. **Trusted Execution Template:** `BaseTool.execute` in `execution/tools/base.py` owns capability verification and approval enforcement; concrete domain tools override only `_do_execute`.
2. **Pure Security Layer:** `security/` never imports desktop/browser drivers or executes subprocesses during risk evaluation.
3. **Fail-Closed Verification:** Default `ToolContract.verify()` fails closed (`VerificationStatus.UNAVAILABLE`); terminal tools require valid `exit_code == 0` evidence; WhatsApp verification checks destination provenance.
4. **Contract Layer Purity:** `contracts/` imports only stdlib and other `contracts/` submodules.
5. **Hermetic Databases:** All SQLite connections resolve through `persistence/database.py` (never hardcoded repo paths in tests).
6. **Bounded Concurrency & Event Overflow Resync:** Agents share `BoundedAgentCallRunner`; `EventBus` bounds queues and WebSocket transport emits `SYNC_REQUIRED` if async delivery drops occur so UI clients resynchronize state.
