# SAM Phase 9R-C2 — Architecture Governance Updates
## Updated Rules, Ceilings & Canonical Authority Register for Phase 9R-C3+

**Phase:** `9R-C2`  
**Date:** 2026-11-26  
**Branch:** `agents-hardening`  
**Successor phase:** `9R-C3` (Contracts & Bootstrap)

---

## 1. Purpose

This document records all changes made to the architecture governance system during Phase 9R-C2: updated `test_architecture_rules.py` ceilings, new canonical authority registrations, security invariant confirmations, and rules carried forward for Phase 9R-C3+.

---

## 2. `test_architecture_rules.py` — Ceiling Updates

The following quantitative ceilings were updated to reflect the reduced codebase after Wave 9R-C2.1–9R-C2.3 deletions. All are enforced by `tests/architecture/test_architecture_rules.py` and must not regress without explicit governance approval.

| Guard | Pre-9R-C2 Ceiling | Post-9R-C2 Ceiling | Change | Test Method |
|---|---:|---:|---:|---|
| Non-test Python module count | 457 | **419** | −38 | `test_inventoried_module_count_does_not_grow` |
| First-party import edges | 1,694 | **1,391** | −303 | `test_dependency_cycle_scc_baseline_does_not_grow` |
| Giant SCC module count | 118 | **105** | −13 | `test_dependency_cycle_scc_baseline_does_not_grow` |
| Total SCC count | 3 | **3** | 0 | `test_dependency_cycle_scc_baseline_does_not_grow` |
| `BaseTool.execute` override count | 26 | **21** | −5 | `test_base_tool_execute_override_count` |
| Legacy AST hits (`LEGACY_HITS`) | 80 | **0** | −80 | `test_no_legacy_imports` |
| `REVIEWED_LEGACY_IMPORT_ALLOWLIST` entries | non-zero | **0 (empty dict)** | emptied | `test_no_legacy_imports` |

> [!IMPORTANT]
> These ceilings are **hard upper bounds**, not targets. Any PR that grows `module count > 419`, `edges > 1391`, `SCC max > 105`, or `BaseTool overrides > 25` will fail CI automatically.

---

## 3. `RETIRED_LEGACY_FILES` and `RETIREMENT_LEGACY_MODULES` — Updated Registry

The following modules were added to the anti-resurrection registry in `test_architecture_rules.py` during Phase 9R-C2. No file or import path in this list may ever appear in the production source tree again.

### Production Modules (23 paths)

```python
RETIRED_LEGACY_FILES = {
    # Wave 9R-C2.1
    "core/workflow_context.py",
    "core/workflow_engine.py",
    "core/workflow_planner.py",
    "core/intent_router.py",
    "workflows/whatsapp/langgraph_workflow.py",
    "services/action_executor.py",
    "infrastructure/__init__.py",
    # Wave 9R-C2.2
    "core/harness/__init__.py",
    "core/harness/harness.py",
    "core/llm_router.py",
    "core/coordinator/__init__.py",
    "core/coordinator/coordinator.py",
    "core/coordinator/interfaces.py",
    "core/coordinator/results.py",
    "core/coordinator/router.py",
    "core/integration/__init__.py",
    "core/integration/runtime.py",
    "core/integration/production_adapter.py",
    "core/integration/controlled_adapters.py",
    # Wave 9R-C2.3
    "core/executive_agent.py",
    "core/task_scheduler.py",
    "core/fast_router.py",
    "core/multi_level_decision_router.py",
}
```

### Retired Class/Symbol Names (enforced by import-graph scan)

```python
RETIREMENT_LEGACY_MODULES = {
    "ExecutiveAgent",
    "TaskScheduler",
    "AuthoritativeResourceLock",
    "SamHarness",
    "ActionExecutor",
    "FastRouter",          # from core.fast_router
    "MultiLevelDecisionRouter",
    "DeterministicDecisionHead",
    "WorkflowEngine",
    "WorkflowPlanner",
    "WorkflowContext",
    "Coordinator",         # from core.coordinator
    "IntegrationRuntime",  # from core.integration.runtime
}
```

### Retired Scripts (15 paths — file-existence check)

All 15 scripts listed in `08_DELETED_FILES_MANIFEST.md` §4 are registered in the anti-resurrection file list. CI will fail if any re-appears.

---

## 4. Canonical Authority Register (Updated for 9R-C3)

The following table represents the authoritative single owner of each system responsibility after Phase 9R-C2. No competing implementation may be introduced without retiring the existing owner via the Phase governance process.

| Responsibility | Canonical Owner | File | Added/Confirmed in |
|---|---|---|---|
| Input ingress & turn routing | `UnifiedInputPipeline` | `core/unified_input_pipeline.py` | 9R-B |
| Intent triage (Layer 1 + LLM) | `MainAgent` | `execution/agents/main_agent.py` | 9R-B |
| DAG planning | `PlannerAgent` | `execution/agents/planner_agent.py` | 9R-B |
| Step execution | `PydanticAIExecutionAgent` | `execution/agents/execution_agent.py` | 9R-B |
| Outcome verification | `VerifierAgent` | `execution/agents/verifier_agent.py` | 9R-B |
| Task lifecycle orchestration | `Orchestrator` | `core/orchestrator.py` | 9R-B |
| Deterministic scheduling | `DeterministicScheduler` | `core/scheduler/scheduler.py` | 9R-B |
| Step execution harness | `AgentHarness` | `core/agent_harness.py` | **9R-C2 (confirmed retired SamHarness)** |
| Capability enforcement + approval gating | `ToolCallingLayer` | `execution/tools/calling_layer.py` | **9R-C2 (confirmed retired ActionExecutor)** |
| Durable HITL approval & attempt binding | `ApprovalManager` | `security/approval_manager.py` | 9R-D |
| Capability signing | `CapabilitySigner` / `ExecutionCapability` | `security/capability.py` | 9R-D |
| Pure policy evaluation | `PermissionManager` | `security/permission_manager.py` | 9R-D |
| Terminal command risk classification | `evaluate_risk` | `security/terminal_policy.py` | 9R-D |
| Task lifecycle persistence | `TaskStateStore` | `core/task_state_store.py` | 9R-B |
| DB path resolution (hermetic) | `persistence/database.py` | `persistence/database.py` | 9R-C0 |
| LLM provider gateway | `LLMGateway` | `providers/llm/gateway.py` | 9R-B |
| Fast-path intent classification | `RuleEngine` + `get_layer1_intent_router` | `orchestration/fast_path/rule_engine.py` + `core/interaction/router.py` | **9R-C2 (extracted from retired FastRouter)** |
| WhatsApp intent parsing | `parse_whatsapp_intent` | `orchestration/fast_path/whatsapp_parser.py` | **9R-C2** |
| Address normalization | `normalize_addressing` | `core/interaction/router.py` | **9R-C2 (extracted from retired FastRouter)** |
| Prompt sanitization / log redaction | `sanitize_prompt` | `security/log_redaction.py` | **9R-C2 (extracted from retired MultiLevelDecisionRouter)** |
| Conversation context formatting | `format_conversation_context_for_prompt` | `core/context/manager.py` | **9R-C2 (extracted from retired WorkflowContext)** |
| App display names | `APP_DISPLAY_NAMES` / `format_app_display_name` | `core/conversation_manager.py` | **9R-C2 (extracted from retired SamHarness)** |
| Heuristic fast-action patterns | `FAST_ACTION_PATTERNS` | `core/planner/planner.py` | **9R-C2 (extracted from retired LLMRouter)** |
| Resource lock / acquisition | `ResourceManager` | `core/resources/resource_manager.py` | **9R-C2 (confirmed retired AuthoritativeResourceLock)** |

---

## 5. Architecture Rules — Invariant Confirmation

All pre-existing architectural invariants from Phase 9R-C0 and 9R-C1 were re-verified post-deletion:

### 5.1 Security Boundary Purity

**Rule:** `security/` modules MUST NOT import `execution/drivers/`, browser automations, or spawn subprocesses.

**Post-9R-C2 status:** `sanitize_prompt` was migrated **into** `security/log_redaction.py` from the retired `core/multi_level_decision_router.py`. Its implementation is pure stdlib (`re` only). `test_security_boundary_purity_ast` confirms no driver imports entered `security/`.

### 5.2 Contracts Runtime Neutrality

**Rule:** `contracts/` modules must remain free of top-level runtime imports (no `execution/`, `core/`, `providers/` at module scope).

**Post-9R-C2 status:** `contracts/decision_routing.py` received a type alias that was previously in `core/multi_level_decision_router.py`. Verified runtime-neutral (pure dataclass/enum). `test_dependency_direction_contracts_are_runtime_neutral` passes.

### 5.3 Providers Decoupling

**Rule:** `providers/` must not import from `orchestration/` or `workflows/`.

**Post-9R-C2 status:** `providers/llm/gemini_client.py` now imports from `core/context/manager.py` instead of the retired `core/workflow_context.py`. `test_dependency_direction_providers_do_not_import_orchestration` passes.

### 5.4 Hermetic Database Paths

**Rule:** No hardcode of `"database/memory.db"` or `"database/contacts.db"`. All DB resolution via `persistence/database.py`. `TESTING=1` must fail closed.

**Post-9R-C2 status:** `test_no_hardcoded_db_path` passes. All 419 non-test modules clean.

### 5.5 Diagnostic Audio Privacy

**Rule:** PCM/WAV debug capture disabled by default; only opt-in via `SAM_DEBUG_AUDIO_DUMP=1`.

**Post-9R-C2 status:** No change to `pipelines/voice/tts_runtime.py` or `services/audio/audio_output.py` in this phase. Rule confirmed preserved.

---

## 6. New Rules Established in Phase 9R-C2

The following rules are added to the governance record as a result of observations during the 9R-C2 implementation:

### Rule 9R-C2-G1: No Competing Scheduler Authority

> No module outside `core/scheduler/scheduler.py` may implement or expose a task scheduling loop, priority queue, or resource-lock acquisition protocol. Any capability requiring scheduling must call `DeterministicScheduler` or be reviewed at the architecture boundary.

**Rationale:** `TaskScheduler` (`core/task_scheduler.py`) was a competing scheduler with its own `AuthoritativeResourceLock`. Its deletion confirms `DeterministicScheduler` as the sole authority.

### Rule 9R-C2-G2: No Inline LLM Routing

> No module outside `providers/llm/gateway.py` may directly select an LLM provider, implement model fallback logic, or maintain a provider cooldown state. All LLM requests must be routed through `LLMGateway`.

**Rationale:** `core/llm_router.py` maintained its own provider selection. Its deletion confirms `LLMGateway` as the sole entry point.

### Rule 9R-C2-G3: `sanitize_prompt` Security Module Ownership

> `sanitize_prompt` and all prompt/log redaction utilities belong in `security/log_redaction.py`. They must not be duplicated in `core/`, `orchestration/`, or `providers/`.

**Rationale:** Extracted from `core/multi_level_decision_router.py` during 9R-C2.3.

### Rule 9R-C2-G4: `normalize_addressing` Interaction Module Ownership

> Address normalization (WhatsApp JID normalization, alias resolution, compound-command decomposition) belongs in `core/interaction/router.py`. It must not be reimplemented in routing or orchestration layers.

**Rationale:** Extracted from `core/fast_router.py` during 9R-C2.3.

---

## 7. SCC Dependency Cycle Status

Three strongly-connected components remain after Phase 9R-C2. These are accepted as known technical debt, governed by the SCC ceiling test:

| SCC | Modules | Size | Phase Target |
|---|---|---:|---|
| SCC-A | `execution.drivers.spotify.controller` ↔ `execution.drivers.spotify.shortcuts` | 2 | `9R-C8` (capabilities) |
| SCC-B | `execution.drivers.whatsapp.driver` ↔ `execution.verification.whatsapp` | 2 | `9R-C8` (capabilities) |
| SCC-C | Core/execution/voice runtime cluster | **105** (↓ from 118) | Staged: `9R-C3`–`9R-C8` |

The giant SCC (SCC-C) was reduced by 13 modules through the retirement of `ExecutiveAgent`, `TaskScheduler`, `FastRouter`, `MultiLevelDecisionRouter`, `coordinator/`, and `integration/` packages. The target for SCC-C is ≤ 60 modules by end of `9R-C8`.

---

## 8. Governance Actions Required for Phase 9R-C3

The following governance updates are **required before Phase 9R-C3 implementation** begins:

| Action | Owner File | Reason |
|---|---|---|
| Update `test_architecture_rules.py` ceilings to match post-9R-C2 actual counts | `tests/architecture/test_architecture_rules.py` | Done in 9R-C2.3 — verify values match §2 above |
| Add `contracts/` ownership boundary for `PlanProposalContract` schema changes | `contracts/agents/planning.py` | PlannerAgent schema mismatch (see test report §5) must be tracked as a contract change |
| Tag `@pytest.mark.live_app` on 7 Spotify hardware-driver tests | `tests/architecture/test_spotify_driver_boundary.py`, `test_production_integration_spotify_whatsapp.py`, `tests/workflows/test_spotify_transport_precedence.py` | Prevents live-hardware failures polluting offline CI |
| Tag `@pytest.mark.live_llm` on PlannerAgent LLM-dependent tests | `tests/orchestration/test_phase_c_orchestration.py` | Prevents LLM rate-limit transients from blocking CI |
| Register `execution_agent.py` PydanticAI API drift as 9R-C3 P0 fix | `execution/agents/execution_agent.py` | `Agent.__init__()` `result_type` kwarg removed in installed PydanticAI |

---

*Architecture governance updated to reflect Phase 9R-C2 canonical state. All 11 architecture rule tests pass. Ready for Phase 9R-C3 contract and bootstrap work.*
