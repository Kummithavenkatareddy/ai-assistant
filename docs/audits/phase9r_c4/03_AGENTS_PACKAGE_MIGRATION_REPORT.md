# Canonical `agents/` Package Migration & Contract Reconciliation Report

**Phase:** 9R-C4 (Wave `9R-C4.1`)  
**Canonical Package:** [agents/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/agents/__init__.py)

---

## 1. Permanent Canonical Agent Locations

| Agent Component | Canonical Path | LOC | Compatibility Shim (`execution/agents/`) | Primary Responsibility |
|---|---:|---:|---|---|
| Package exports & DI getters | [agents/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/agents/__init__.py) | 77 | `execution/agents/__init__.py` | Exports canonical classes & singleton setters |
| Bounded concurrency runner | [agents/_concurrency.py](file:///c:/Users/kvred/projects/ai-assistant/agents/_concurrency.py) | 250 | N/A | Bounded thread pool & cancellation barrier |
| Triage / classification agent | [agents/main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py) | 780 | `execution/agents/main_agent.py` | Intent & interaction triage (Layer 1 + PydanticAI) |
| DAG planning agent | [agents/planner_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/planner_agent.py) | 299 | `execution/agents/planner_agent.py` | Declarative DAG proposal generation |
| Step execution agent | [agents/execution_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/execution_agent.py) | 1,248 | `execution/agents/execution_agent.py` | Step parameter binding & `AgentHarness` dispatch |
| Read-only verifier agent | [agents/verifier_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/verifier_agent.py) | 1,140 | `execution/agents/verifier_agent.py` | Independent read-only evidence & verdict |

---

## 2. Compatibility Shims & Class Identity Preservation

All five files under `execution/agents/` (`__init__.py`, `main_agent.py`, `planner_agent.py`, `execution_agent.py`, `verifier_agent.py`) are thin zero-logic re-export shims pointing to `agents.*`. `execution.agents.*.cls is agents.*.cls` holds for every agent class, singleton getter, and setter.

---

## 3. Contract Reconciliation

- `contracts/agents/coordinator.py` (`ICoordinator`) was retired and deleted (zero production implementations survived `9R-C2` retirement of `core/coordinator/`).
- [contracts/agents/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/__init__.py) and [tests/architecture/test_contract_integrity.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_contract_integrity.py) now govern solely the surviving active agent contracts (`IPlanner`, `IExecutionAgent`, `IVerifier`).

---

## 4. Architecture & Consumer Alignment

- Updated all production consumers (`bootstrap/composition.py`, `core/unified_input_pipeline.py`, `orchestration/orchestrator.py`, `orchestration/scheduling/scheduler.py`, `orchestration/planning/planner.py`) to import directly from `agents.*`.
- Removed `"agents"` from `DELETED_LEGACY_PACKAGES` in [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) and added boundary enforcement blocking `agents/` from importing `server/`, `ui/`, or `pipelines/`.
