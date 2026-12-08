# Phase 9R-C0 — Architecture Governance & Plan Corrections (`05_ARCHITECTURE_GOVERNANCE_UPDATES.md`)

**Date:** 2026-11-25  
**Interim Rules Artifact:** [`AGENTS.md`](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md)

---

## 1. Interim `AGENTS.md` Rules Summary

- Documents **actual current canonical paths** (`core/unified_input_pipeline.py`, `execution/agents/*`, `core/orchestrator.py`, `core/scheduler/scheduler.py`, `core/agent_harness.py`, `execution/tools/calling_layer.py`, `security/approval_manager.py`, `core/task_state_store.py`, `providers/llm/gateway.py`) plus new `9R-C0` modules (`persistence/database.py`, `security/terminal_policy.py`).
- Explicitly marks legacy retirement candidates (`ExecutiveAgent`, `TaskScheduler`, `SamHarness`, `ActionExecutor`, `fast_router`, `intent_router`, `llm_router`, `multi_level_decision_router`, `workflow_engine`, `workflow_planner`, `workflow_context`, `langgraph_workflow`, `Coordinator`, `Orchestrator.process_turn`) as forbidden for new callers.

---

## 2. Recorded Corrections to Phase 9R-B Target Architecture

1. **Execution vs Capabilities Decoupling:** `execution/` and `capabilities/` must NOT mutually import concrete implementations (`9R-C5`/`9R-C8`).
2. **Composition Root Registration:** `bootstrap/` owns concrete capability discovery and registration into `ToolRegistry` / `CapabilityRegistry` (`9R-C3`/`9R-C8`).
3. **Orchestration vs Interaction:** Communicate strictly via narrow contracts/events without circular package initialization (`9R-C4`).
4. **Events Separation:** `EventBus` (`events/bus.py`) and telemetry `StateStore` (`events/state.py`) stay distinct responsibilities (`9R-C6`).
5. **Security Purity:** `security/` remains permanently decoupled from live drivers and subprocesses (`9R-C0` enacted).
6. **Contracts Neutrality:** `contracts/` keeps zero runtime imports after splitting `BaseTool.execute()` to `execution/` (`9R-C3`).
7. **Independent Capabilities:** `terminal` lives under `capabilities/terminal/`, never nested under `capabilities/desktop/` (`9R-C8`).
8. **Hidden Code Preservation:** `models/resource_manager/` (7 files, 1,385 LOC) relocates into version-controlled `providers/resource_manager/` (`9R-C7`).

---

## 3. Shared Destination Collisions Resolved Explicitly (Zero Implicit Overwrites)

| Source Pair / Collision Group | Resolution Decision | Batch |
|---|---|---|
| `core/models.py` & `contracts/schemas.py` | **Intentional Merge** — consolidate remaining `RetryPolicy`/contract re-exports cleanly into `contracts/schemas.py`, then retire `core/models.py`. | `9R-C3` |
| `core/llm_providers/ollama_client.py` & `providers/llm/gateway.py` (vs `ollama_provider.py`) | **Absorb Wrapper Into Gateway** — migrate `services/greeting_engine.py` to `providers/llm/gateway.py`, delete 16L `ollama_client.py`; **keep `ollama_provider.py` untouched**. | `9R-C7` |
| `models/__init__.py` & `models/resource_manager/__init__.py` | **Retire Wrapper + Move Subpackage** — relocate `models/resource_manager/* -> providers/resource_manager/*` and retire 3L `models/__init__.py`. | `9R-C7` |
| `core/events.py` & `core/event_bus.py` | **Do NOT Merge Overwrite** — move to `events/state.py` and `events/bus.py` cleanly. | `9R-C6` |

**Deferred Symbol-Level Reviews Scheduled Prior to Deletion/Migration:**  
`ConversationTaskRouter`, `TaskGraphPlanner`, `core/agent_pool.py`, and non-LangGraph `workflows/*` modules are marked `REVIEW_REQUIRED` pending symbol-level consumer verification in Phases `9R-C2`–`9R-C8`.

---

## 4. Revised Consolidation Sequence (`9R-C0 -> 9R-D`)

- `9R-C0` *(Current)*: Hygiene, persistence isolation, urgent security stabilization.
- `9R-C1`: Reproducible baseline (`7` historical barge-in test fixups + initial AST safeguards).
- `9R-C2`: Legacy authority retirement.
- `9R-C3`: Contracts & composition root.
- `9R-C4`: Agents & orchestration.
- `9R-C5`: Execution, security & persistence.
- `9R-C6`: Events.
- `9R-C7`: Interaction, memory, voice & providers (`models/resource_manager/` relocation).
- `9R-C8`: Capabilities.
- `9R-C9`: Frontend, packaging, tests & docs.
- `9R-D`: Final architecture acceptance (**Phase `9E` remains paused throughout**).
