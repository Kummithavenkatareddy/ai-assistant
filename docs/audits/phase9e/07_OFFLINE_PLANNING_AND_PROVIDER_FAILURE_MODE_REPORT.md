# Phase 9E — Offline Planning & Provider Failure Mode Report (`WP9`)

**Status:** Implemented & Verified Offline (`TESTING=1`)  
**Primary Authoritative Scope:** `agents/planner_agent.py`, `orchestration/planning/planner.py`, `orchestration/planning/validator.py`, `orchestration/planning/graph_builder.py`

---

## 1. Objectives & Failure-Mode Requirements

Phase `9E` Work Package `WP9` requires SAM's planning stack (`PlannerAgent`, `Planner`, `PlanValidator`, and `DeterministicTaskGraphBuilder` / `contract_to_task_graph`) to operate safely and deterministically when external LLM providers fail or run offline (`TESTING=1`), while rejecting unsafe replacement proposals and surfacing actionable clarification requests when mandatory parameters are missing.

### Covered Provider & Failure Classes
All outage and malformed-response scenarios covered by `tests/orchestration/test_phase9e_offline_and_recovery.py` (`test_wp9_*`, `9` WP9 test cases):
1. HTTP `401` (Unauthorized / invalid API key)
2. HTTP `403` (Forbidden / quota or credential restriction)
3. HTTP `429` (Rate limit exhausted)
4. HTTP `503` (Service unavailable / upstream outage)
5. Transport connection failure
6. Provider timeout
7. Malformed JSON / unparseable contract output
8. Missing mandatory parameters in offline mode -> structured clarification (`CLARIFICATION_REQUIRED`)
9. Plan replacement validation rejecting forged security/approval bypass keys

---

## 2. Implemented Changes Across Canonical Planning Stack

1. **`agents/planner_agent.py`**
   - Extended `PlannerContext` to carry live modification context cleanly.
   - Added `OfflinePlanningError` for structured non-bypassable failure reporting when neither a healthy LLM plan nor a safe deterministic offline fallback can be synthesized.
   - Added `_detect_offline_missing_parameter_clarification` so offline requests lacking required arguments fail closed into user clarification rather than fabricating tool parameters.
   - Added deterministic pattern coverage for `check weather` (`weather.query`) alongside existing offline deterministic handlers.

2. **`orchestration/planning/planner.py`**
   - Added `plan_replacement(...)` to generate replacement plans anchored on the live active task context, completed step outcomes, and requested modification delta.
   - Added `_build_offline_replacement_proposal(...)` so deterministic offline fallback covers live replacement planning as well as initial task planning.

3. **`orchestration/planning/validator.py`**
   - Added `validate_replacement(...)` to enforce schema, DAG, and security boundary checks on replacement plans before activation.
   - Enforces rejection of all `18` forbidden caller/bypass metadata keys (`bypass_approval`, `confirmed`, `_confirmed`, `approved`, `is_confirmed`, `is_approved`, `bypass_permission`, `skip_confirmation`, `trusted_override`, `force_safe`, `tool_verified`, `tool_reported_verified`, `assume_verified`, `force_verified`, `trust_execution`, `skip_verification`, `bypass_verification`, and recursive variants).

4. **`orchestration/planning/graph_builder.py`**
   - Fixed `contract_to_task_graph(...)` to preserve `.steps`, `.context -> input_context`, `permission_level`, and `confirmation_state` across constructed `TaskGraph` / `Task` nodes so offline-built replacement DAGs maintain identical security metadata and step parameters during execution and reconciliation.

---

## 3. Verification Evidence

- **Targeted Suite:** `tests/orchestration/test_phase9e_offline_and_recovery.py` (`13 passed` total across `WP9` + `WP10`; includes `9` dedicated `WP9` offline/provider-failure/clarification/replacement-validator tests, running offline under `TESTING=1`).
- **Combined Phase 9E Run:** Included in the `46 passed in 71.17s` guarded Phase `9E` test run (`exit 0`).
