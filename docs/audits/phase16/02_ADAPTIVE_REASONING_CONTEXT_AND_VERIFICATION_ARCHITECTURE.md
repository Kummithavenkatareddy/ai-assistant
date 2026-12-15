# Phase 16 — Adaptive Reasoning, Context Engineering & Verification Architecture

**Document Type:** Technical Architecture & Safety Analysis  
**Scope:** Rolling-Horizon Reasoning, DOM/Visual Grounding, Context Compaction, Privacy Egress & Verification

---

## 1. Execution Authority & Canonical Invocation Boundary

Every live browser operation executes under the unified SAM hierarchy without secondary orchestrators or rogue schedulers:

```
UnifiedInputPipeline
  -> MainAgent (Layer-3 intent + reported-speech / negation guard)
  -> Orchestrator (plan versioning, parent cancellation, TaskStateStore)
  -> PlannerAgent / BrowserTaskPlanner (high-level goals, constraints, milestones, budgets)
  -> DeterministicScheduler (step dispatch + durable admission)
  -> PydanticAIExecutionAgent -> AgentHarness.execute_assigned_step
  -> ToolCallingLayer (capability verification, exact-action approval binding, resource locks)
  -> BrowserTaskManager._dispatch_primitive_via_tool_calling_layer
  -> Browser Tools (BaseTool._do_execute) -> VerifierAgent / BrowserOutcomeStage
```

### Mandatory Fail-Closed Guarantees
- `_resolve_tool_calling_layer()` + `_assert_live_authority()` refuse live browser execution with `SecurityMissingAuthorityError` unless both a live `ToolCallingLayer` and authoritative `TaskStateStore` are attached (`bootstrap/composition.py` injects these cleanly on startup).
- `_check_parent_plan_fence()` validates parent task cancellation and plan supersession before every step.
- Forged metadata keys (`bypass_approval`, `confirmed`, `force_verified`, etc.) remain recursively rejected at contract ingestion.

---

## 2. Observation-Grounded Single-Action Reasoning (`WP1` & `WP2`)

### 2.1 Decision Cascade (`BrowserDecisionEngine`)
1. **DeterministicDecisionProvider:** Used only for strictly established mechanical steps (e.g., explicit initial navigation target).
2. **LayaDecisionProvider / LLMDecisionProvider:** Produces ONE structured `BrowserDecision` JSON object bound to the active `observation_id` and valid candidate `element_id` from `candidate_elements`.
3. **Structured Output Validation:**
   - Rejects multi-action `"actions": [...]` scripts.
   - Rejects script/DOM-eval payloads matching `_SCRIPT_INJECTION_PATTERNS`.
   - Rejects stale or mismatched `observation_id`. (Recovers unambiguous underscore-stripped local OpenVINO IDs only when matching the exact live `observation_id` / candidate element uniquely.)
   - Rejects missing/ungrounded element IDs on target-bound operations (`click`, `fill`, `select`, `submit`, etc.).

### 2.2 DOM Grounding & Selective Visual Fallback (`WP2`)
- **DOM & Accessibility Discovery (`dom_analyzer.py`, `generic_engine.py`, `semantic_resolver.py`):** Supports iframes, open shadow DOM, structural `:nth-of-type` locators, ARIA comboboxes/listboxes, HTML5 date inputs, modal dialog surfaces (`[aria-modal="true"]`, `alertdialog`), `data-testid` matching, and live node staleness checks.
- **Selective Visual Fallback (`capabilities/browser/visual_fallback.py`):**
  - Invoked ONLY when `is_dom_grounding_insufficient()` detects empty interactive elements, unlabeled/canvas controls, or repeated DOM lookup failures.
  - Enforces strict privacy egress checks (`assess_browser_privacy`) BEFORE capturing or sending screenshots to any cloud vision endpoint (`BLOCKED_PRIVACY` if password/payment/token fields are present).
  - Decodes captured screenshot PNG bytes to `PIL.Image` and queries eligible local (`ollama_*`) or cloud (`gemini` via `RoutingPolicy.CLOUD_AGENT`, `RoutingRole.VERIFICATION`) providers.
  - Validates returned coordinates against live `viewport_width` × `viewport_height` and requires `requires_human=True` (`VISUAL_FALLBACK_BLOCKED`) whenever visual coordinates are absent, malformed, or out of bounds.

---

## 3. Rolling-Horizon Planning & Constraint Adaptation (`WP3`)

- **Separation of Concerns:** High-level task goals and milestones (`NAVIGATE`, `SEARCH`, `SELECT_OPTION`, `EXTRACT`, `REVIEW`) live in `BrowserTaskContext` and `TaskStateStore` plans, whereas individual `click`/`fill`/`select`/`scroll` micro-actions adapt dynamically to each live observation without burning the task-level corrective replan budget.
- **Mid-Task Constraint Updates (`BrowserTaskManager.update_constraints()`):** Increments `constraint_version`, preserves unaffected completed milestones and verified evidence (`collected_facts`, `verified_completed_operations`), re-queues only milestones invalidated by changed constraints (e.g., changed destination or budget), and notifies `Orchestrator.modify_task()` cleanly when parent-level plan versioning applies.
- **Non-Blocking Conversational Coexistence:** `UnifiedInputPipeline` and `MainAgent` route unrelated user conversation directly through `CONVERSATION` while browser tasks run or pause in `WAITING_FOR_USER`.

---

## 4. Context Engineering, Compaction & Checkpoint Resumption (`WP4`)

- **Need-Based Memory Retrieval (`BrowserContextBuilder.need_based_retrieval_reason()`):** Triggers memory retrieval only when entering a task, advancing milestones, detecting `constraint_version` changes, experiencing DOM/model grounding failures, or recovering after disconnect/staleness—skipping redundant retrieval calls during steady-state progress (`S06`: `0` unnecessary retrievals).
- **Provider-Aware Compaction (`BrowserDecisionPromptBuilder`):** Computes token estimates against `provider_token_budget` (`4096` default / provider-specific limit). Compacts optional history/elements first while preserving mandatory constraints, goal identity, pending approvals, unresolved external effects, and provenance-tagged evidence references.
- **Resilient Budgets & Checkpoint Restoration:** Cumulative counters (`actions_used`, `retries_used`, `model_calls_used`, `recoveries_used`) persist in `browser_task_contexts` (`TaskStateStore`) across restarts so replanning or reconnects never silently reset resource budgets. Resumption always runs a live `observe()` check rather than trusting stale stored DOM state.

---

## 5. Trusted Effects, Privacy Egress & Recovery (`WP5` & `WP6`)

- **Universal Risk Evaluation:** `click`, `submit`, `navigate`, `type`/`fill`, `select`, `press_key`, `scroll`, and `tab` are evaluated for side-effect risk inside `ToolCallingLayer` and `capabilities/browser/tools.py`.
- **Exact-Action Approval Binding:** `ToolCallingLayer._derive_canonical_resource_id()` and `_has_valid_durable_approval()` bind approvals to exact normalized target, operation, parameters, and document/URL identity; any mutation of target or form payload invalidates the prior approval token.
- **Privacy Egress Protection:** `redact_url_secrets()` and `assess_browser_privacy()` strip sensitive query strings (`token`, `secret`, `key`, `auth`, `password`), secrets, and private page values before prompt assembly or cloud vision escalation; UI projections (`events/projections/tasks.py:sanitize_browser_progress`) additionally strip HTML tags and never forward raw DOM or internal reasoning traces.
- **Five-Stage Outcome Distinction & Loop Detection (`WP6`):** Separates transport success, primitive execution, verified post-action state, milestone completion, and verified user goal completion; rejects unverified model `COMPLETE` proposals (`UnverifiedCompletionRejected`); stops `A -> B -> A -> B` oscillations via normalized state fingerprints (`BudgetExceeded: no_progress`); halts automatic replay on `OUTCOME_UNKNOWN`; and permits procedural memory creation (`procedural_learning_allowed=True`) strictly on `SUCCEEDED` verified outcomes.
