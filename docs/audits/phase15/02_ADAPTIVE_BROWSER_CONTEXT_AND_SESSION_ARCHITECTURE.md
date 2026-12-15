# Phase 15 — Adaptive Browser Context & Session Architecture

---

## 1. End-to-End Authoritative Execution & Control Flow

Phase 15 preserves the single canonical backend execution hierarchy (`AGENTS.md` §1) without introducing competing agents or schedulers:

```text
User / React UI (Chat, ApprovalCard, BrowserInteractionCard)
  └──► server/router.py & server/ws.py
        ├──► UnifiedInputPipeline ─► MainAgent ─► Orchestrator ─► PlannerAgent
        │                                                       │
        │                                             DeterministicScheduler
        │                                                       │
        │                                              ToolCallingLayer
        │                                                       │
        │                                            BaseTool._do_execute
        │                                                       │
        └──────────────────────────────────────────► BrowserTaskManager
                                                                │
                        ┌───────────────────────────────────────┴───────────────────────────────────────┐
                        ▼                                                                               ▼
           BrowserLifecycleManager                                                        DOMAnalyzer & ContextBuilder
   - Inspects managed sessions & CDP probes                                       - Live DOM, Shadow DOM, frames, dialogs
   - Reuses authorized session or launches                                        - Revalidation (`document_id`, `obs_id`)
     isolated Chrome (`SAM_DATA_DIR/browser_profiles/`)                           - All 10 WP6 fields + selective memory retrieval
   - Handles Chrome 136+ & multi-profile UI prompts                               - Secret redaction & `[UNTRUSTED_WEBPAGE_DATA]`
   - Disconnect detection & reconnect                                             - Provider-aware budget trimming (protects constraints/evidence)
```

---

## 2. Session & Profile Ownership Boundaries

1. **No Personal Profile Access:** SAM never reads, copies, or attaches `--remote-debugging-port` against the OS default `%LOCALAPPDATA%\Google\Chrome\User Data` directory (blocked by Chrome 136+ remote-debugging restrictions).
2. **Profile Modes:**
   - **SAM-Managed Persistent (`SAM_MANAGED_PERSISTENT`):** Stored in `SAMBrowserProfileStore` under isolated directories with optional remembered `preferred_profile_id` for authenticated web workflows.
   - **Temporary Isolated (`TEMPORARY_ISOLATED`):** Created in a temporary directory per session and removed via `BrowserLifecycleManager.close_instance()`.
   - **Authorized External CDP (`AUTHORIZED_CDP_EXISTING`):** Allowed strictly on loopback (`127.0.0.1`, `localhost`, `::1`) when `/json/version` & `/json` validate compatibility and ownership.
3. **Profile Selection & Manual Login Pause:** Multi-profile ambiguity and manual login/CAPTCHA/payment pauses transition `BrowserTaskContext` cleanly to `WAITING_FOR_USER` with a SQLite checkpoint and `PendingInteraction`, surfaced in `BrowserInteractionCard` while REST/WS chat remains unblocked. On `resume_task()`, `BrowserTaskManager` reconnects if needed and re-observes live DOM before continuing (`Done` is never treated as proof without post-action DOM verification).

---

## 3. Rolling-Horizon Planning & Context Engineering (`WP5` & `WP6`)

- **Rolling-Horizon Plans (`capabilities/browser/task_planner.py`):** `build_rolling_horizon_plan` defines goal, constraints, high-level milestones, success criteria, required capabilities, and bounded budgets (`max_actions`, `max_retries`, `max_elapsed_sec`, `max_no_progress`) without pre-computing fragile DOM selectors.
- **Runtime Adaptive Loop (`capabilities/browser/task_manager.py`):**
  - Enforces wall-clock elapsed budgets and repeated no-progress termination (normalizing `obs_<step>_` prefixes so repeated clicks on an unchanged DOM/URL increment `no_progress_count`).
  - Supports mid-task `update_constraints()` preserving already-verified completed operations and completed milestones.
  - Supports `ToolCallingLayer` dispatch for bounded browser primitives when `self._tool_calling_layer` is attached.
- **10-Field Context & Selective Memory (`capabilities/browser/context_builder.py`, `persistence/task_state_store.py`):**
  - `BrowserDecisionContext` carries: (1) accepted goal + mandatory constraints, (2) high-level plan + milestones, (3) session/tab/document/URL/title identity, (4) bounded DOM observations + dialogs/forms, (5) `verified_completed_operations`, (6) `collected_facts`, (7) `failed_strategies` + recovery state, (8) `user_preferences`, (9) verified-only `procedural_memories`, and (10) `remaining_budgets`.
  - Memory retrieval runs only at step 1, milestone transitions, or recovery entry (cached across micro-actions). Unverified outcomes are excluded from procedural memory.
  - `TaskStateStore.save_browser_task_context` / `load_browser_task_context` serialize and restore `verified_completed_operations`, `collected_facts`, `failed_strategies`, `uncertain_operations`, `budgets`, `success_criteria`, and `required_capabilities` across restarts.

---

## 4. Verification Taxonomy & Prompt/Secret Isolation (`WP7`)

- **Multi-Level Verification (`capabilities/browser/verification.py`):** `BrowserOutcomeStage` distinguishes `TRANSPORT_OK`, `ACTION_OK`, `POST_ACTION_VERIFIED`, `MILESTONE_COMPLETED`, `GOAL_VERIFIED`, and `OUTCOME_UNKNOWN`.
- **`OUTCOME_UNKNOWN` Replay Guard:** If an irreversible non-idempotent operation lacks post-action confirmation, `BrowserTaskContext.uncertain_operations` records `OUTCOME_UNKNOWN`; `execute_task_loop` blocks automatic replay prior to validation/execution and pauses for explicit verification.
- **Untrusted Webpage & Secret Redaction:** `BrowserDecisionPromptBuilder` wraps page summaries and interactive element descriptors in `[UNTRUSTED_WEBPAGE_DATA]` blocks, strips bearer tokens, cookies, API keys, and credential strings via `redact_browser_text`, and shrinks untrusted DOM sections first under strict character limits so constraints, identity, approvals, and verification evidence are never truncated.
