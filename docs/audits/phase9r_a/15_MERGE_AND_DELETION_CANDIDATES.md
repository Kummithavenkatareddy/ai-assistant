# SAM — Phase 9R-A Merge and Deletion Candidates
## Audit Date: 2026-11-25

---

## PART A: DELETION CANDIDATES

---

### DEL-001: `core/executive_agent.py`

| Field | Value |
|---|---|
| Path | `core/executive_agent.py` |
| LOC | 3,012 |
| Original purpose | Pre-V2 goal orchestrator, scheduler, visual target tracker |
| Why obsolete | Superseded by: `core/orchestrator.py` (Orchestrator), `core/scheduler/scheduler.py` (DeterministicScheduler), `core/planner/` (planning) |
| Static reference evidence | `services/action_executor.py` imports `ExecutiveAgent` |
| Dynamic reference | `services/assistant_manager.py` creates `ActionExecutor` → may reach this |
| Test references | `tests/architecture/test_executive_agent_boundary.py` |
| Unique functionality | Goal replay, visual target tracking, GoalPlannerPlugin interface |
| Replacement | `core/orchestrator.py`, `core/coordinator/coordinator.py` |
| Confidence | POSSIBLY_OBSOLETE |
| Classification | POSSIBLY_OBSOLETE |
| **Prerequisites before deletion** | 1. Verify ActionExecutor is not on main production path, 2. Migrate GoalPlannerPlugin to contracts if still needed, 3. Remove test references to legacy boundary, 4. Add architecture enforcement test preventing import |

> [!CAUTION] Do NOT delete until `services/action_executor.py` → `ExecutiveAgent` path is confirmed as unreachable or migrated. Test MagicMock detection in production code (line ~50) must be fixed first.

---

### DEL-002: `core/task_scheduler.py`

| Field | Value |
|---|---|
| Path | `core/task_scheduler.py` |
| LOC | 1,772 |
| Original purpose | V1 resource-aware concurrent task scheduler |
| Why obsolete | Superseded by `core/scheduler/scheduler.py` (DeterministicScheduler) |
| Static reference evidence | `core/harness/harness.py` imports `get_task_scheduler()` |
| Test references | `tests/core/test_task_scheduler.py` |
| Duplicate data models | `Task`, `TaskStatus`, `TaskPriority` (all duplicated in `core/task_graph/`) |
| Confidence | POSSIBLY_OBSOLETE |
| Classification | OBSOLETE_AFTER_MIGRATION |
| **Prerequisites** | 1. Delete `core/harness/harness.py` first (or migrate), 2. Migrate test behavioral requirements to DeterministicScheduler tests |

---

### DEL-003: `core/harness/harness.py` (SamHarness)

| Field | Value |
|---|---|
| Path | `core/harness/harness.py` |
| LOC | 284 |
| Original purpose | V1 execution harness (Context→Intent→Plan→Execute→Verify→Respond) |
| Why obsolete | Superseded by `core/agent_harness.py` (AgentHarness) |
| Static reference evidence | None confirmed from production paths |
| Duplicate functions | `is_valid_contact_name()` — also in `core/orchestrator.py` |
| Confidence | HIGH_CONFIDENCE_OBSOLETE |
| Classification | OBSOLETE_AFTER_MIGRATION |
| **Prerequisites** | Confirm zero production imports; migrate `is_valid_contact_name()` to utility |

---

### DEL-004: `core/harness/__init__.py`

| Field | Value |
|---|---|
| Path | `core/harness/__init__.py` |
| Reason | Delete with `core/harness/harness.py` |
| Classification | HIGH_CONFIDENCE_OBSOLETE |

---

### DEL-005: `workflows/whatsapp/langgraph_workflow.py`

| Field | Value |
|---|---|
| Path | `workflows/whatsapp/langgraph_workflow.py` |
| Original purpose | LangGraph-based WhatsApp automation |
| Why obsolete | SAM uses PydanticAI, not LangGraph; `langgraph` is NOT in requirements.txt |
| Confidence | HIGH_CONFIDENCE_OBSOLETE |
| Classification | HIGH_CONFIDENCE_OBSOLETE |
| **Prerequisites** | Confirm `langgraph` is not installed or used anywhere |

---

### DEL-006: `debug_p019_exact_production_pcm.wav` and `debug_p020_exact_production_pcm.wav`

| Field | Value |
|---|---|
| Paths | `debug_p019_exact_production_pcm.wav`, `debug_p020_exact_production_pcm.wav` |
| LOC | N/A (binary audio files, 378KB each) |
| Original purpose | Debug audio recording artifacts from production PCM testing |
| Why obsolete | These are runtime debug artifacts committed to the repository root |
| Classification | HIGH_CONFIDENCE_OBSOLETE |
| **Action** | Remove from git tracking; add `*.wav` to `.gitignore` |

---

### DEL-007: `scratch/chrome_profile/` (from git tracking)

| Field | Value |
|---|---|
| Path | `scratch/chrome_profile/` |
| Why | Chrome browser session profile committed to git; binary data, potential cookies |
| Classification | HIGH_CONFIDENCE_OBSOLETE (from git perspective) |
| **Action** | Add `scratch/chrome_profile/` to `.gitignore`; remove from git history |

---

### DEL-008: `agent/` virtual environment (from git tracking)

| Field | Value |
|---|---|
| Path | `agent/` |
| Why | Python virtual environment committed to git (~2.5 GB, 10,000+ files) |
| Classification | HIGH_CONFIDENCE_OBSOLETE (should never be in git) |
| **Action** | Add `agent/` to `.gitignore`; use `git rm -r --cached agent/` to untrack |

> [!CAUTION] This is the highest priority structural fix. The committed virtual environment makes the repository ~2.5 GB and prevents normal git operations.

---

## PART B: MERGE CANDIDATES

---

### MERGE-001: Capability Browser Consolidation

| Field | Value |
|---|---|
| Merge ID | MERGE-001 |
| Source files | `capabilities/browser/` (25 files) + `execution/adapters/browser.py` + `execution/drivers/browser/` (15 files) + `workflows/browser/workflow.py` |
| Duplicate responsibility | Browser automation capability |
| Canonical destination | `capabilities/browser/` (expanded) |
| Expected public API | `BrowserCapability`, `BrowserAdapter`, `ChromeDriver`, `BrowserVerifier` |
| Unique functionality to preserve | Decision engine, semantic resolver, DOM analyzer, observation provider |
| Compatibility requirements | BaseTool interface must be preserved for ToolCallingLayer |
| Risk | MEDIUM — many files, complex integration |
| Required acceptance tests | Full browser execution test suite must pass; DOM interaction tests |

---

### MERGE-002: Capability WhatsApp Consolidation

| Field | Value |
|---|---|
| Merge ID | MERGE-002 |
| Source files | `capabilities/whatsapp/` (3 files) + `execution/adapters/whatsapp.py` + `execution/drivers/whatsapp/` (4 files) + `execution/drivers/desktop/whatsapp.py` + `workflows/whatsapp/workflow.py` |
| Canonical destination | `capabilities/whatsapp/` (expanded) |
| Risk | MEDIUM |
| Required acceptance tests | WhatsApp send confirmation tests; hardening tests |

---

### MERGE-003: Capability Spotify Consolidation

| Field | Value |
|---|---|
| Merge ID | MERGE-003 |
| Source files | `capabilities/spotify/` (2 files) + `execution/adapters/spotify.py` + `execution/drivers/spotify/` (4 files) + `workflows/spotify/workflow.py` |
| Canonical destination | `capabilities/spotify/` (expanded) |
| Risk | LOW |
| Required acceptance tests | Spotify workflow tests; song matching tests |

---

### MERGE-004: Unify Event Systems

| Field | Value |
|---|---|
| Merge ID | MERGE-004 |
| Source files | `core/events.py` + `core/event_bus.py` |
| Shared responsibility | Event publication and subscription |
| Canonical destination | `core/events/event_bus.py` with `core/events/emit.py` as backwards-compatible wrapper |
| Risk | MEDIUM — many importers of both files |
| Required acceptance tests | WebSocket event delivery tests; AssistantManager event subscription tests |

---

### MERGE-005: Extract `is_valid_contact_name()` to Utility

| Field | Value |
|---|---|
| Merge ID | MERGE-005 |
| Source files | `core/orchestrator.py:175-213` + `core/harness/harness.py:41-77` |
| Destination | `core/routing/contact_validation.py` or similar |
| Risk | LOW |
| Required tests | Existing tests covering WhatsApp contact name resolution |

---

### MERGE-006: Unify TaskContext / SessionContext

| Field | Value |
|---|---|
| Merge ID | MERGE-006 |
| Source files | `core/task_context.py` + `core/session/context.py` (TaskContext) + `core/context/types.py` |
| Shared responsibility | Task-scoped context |
| Risk | MEDIUM — imported by many modules |
| Required acceptance tests | Context engineering tests |
