# Phase 9R-B — Audit Reconciliation Report (`01_AUDIT_RECONCILIATION.md`)

**Date:** 2026-11-25  
**Repository:** `c:\Users\kvred\projects\ai-assistant`  
**Verified Baseline:** Branch `agents-hardening`, `HEAD` = `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`  
**Scope:** WP1 reconciliation of all 19 Phase 9R-A deliverables, `.gitignore` vs `git ls-files` contradictions, inventory metrics, LOC definitions, destination collisions, and file classification errors.

---

## 1. Git Tracking & Workspace Hygiene Reconciliation

Phase 9R-A contained internal contradictions regarding whether virtual environments, debug WAV recordings, browser profiles, and runtime databases were Git-tracked (`01_REPOSITORY_TREE.md` vs `18_AUDIT_COMPLETENESS_AND_INTEGRITY.md` vs `15_MERGE_AND_DELETION_CANDIDATES.md`). Direct read-only Git inspection resolves every discrepancy:

| Path / Pattern | 9R-A Claim | Verified `git ls-files` Count | `.gitignore` Rule | On-Disk Size | Sensitive Data / Hygiene Finding |
|---|---:|---:|---|---:|---|
| `agent/` | Conflicting (`01` claimed tracked; `18` claimed `0`) | **`0`** | `.gitignore:11` (`agent/`) | **7,163.90 MB** (~7.0 GiB) | Untracked & ignored Python 3.14 virtualenv. **Do not commit.** |
| `scratch/chrome_profile/` | Flagged for hygiene | **`507`** | None matching `scratch/chrome_profile/` | Included in working tree | **CRITICAL:** 507 tracked files including `Cookies`, `Login Data`, `History`, `Account Web Data`, `Web Data`, `Local State`, `Device Bound Sessions`, `Trust Tokens`. Untracking leaves prior commits untouched in `.git` history unless explicitly rewritten later. |
| `database/` | Runtime DBs noted | **`0`** | `.gitignore:41` (`database/*.db` + WAL/SHM/journal) | **14.06 MB** (`memory.db` 14,729,216 B; `contacts.db` 16,384 B) | Safely untracked/ignored. Note: `memory/memory_manager.py` and `memory/storage/sqlite_store.py` still default to `database/memory.db` ignoring `SAM_DATABASE_PATH`. |
| `debug_p019_exact_production_pcm.wav`, `debug_p020_exact_production_pcm.wav` | `DEL-006` claimed committed/tracked at repo root | **`0`** | `.gitignore:48` (`*.wav`) | **0.36 MB each** | Untracked & ignored on disk; NOT in `git ls-files`. **Root cause discovered:** `pipelines/voice/tts_runtime.py:42-64` (`TTSRuntime._capture_p019_pcm`) writes `debug_p019_exact_production_pcm.wav` unconditionally at runtime. Must gate via `SAM_DEBUG_AUDIO_DUMP=1`, NOT globally ignore `.wav` differently (`tools/wakeword_testing/recordings/*.wav` are legitimate tracked fixtures). |
| `models/` (`*.py`) | Omitted from 899 manifest | **`0`** | `.gitignore:32` (`models/`) | Cache + source | **CRITICAL FINDING:** `.gitignore:32` hides **10 Python files** on disk (`models/__init__.py`, 2 cached HF files under `models/cache/laya/laya-browser/`, and **7 active source files under `models/resource_manager/`** totaling **1,385 physical LOC**). Relocate `models/resource_manager/` to `providers/resource_manager/` in `9R-C5` so production arbiter code is version-controlled! |
| `.agents/rules/` | Not documented | `0` | N/A | 0 B | Empty directory on disk. Proposed instructions go in deliverable `10_PROPOSED_AGENTS_INSTRUCTIONS.md`. |
| `.sam_trash/` | Not documented | `0` | Untracked/local | 0.01 MB | Contains 31 tiny stale test/probe files. Add `.sam_trash/` to `.gitignore`. |
| `docs/audits/phase9r_a/` (stray scratch files) | Expected 19 deliverables | `0` (untracked `??`) | None | ~181 KB stray | Contains 4 unintended generator artifacts (`scratch`, `scratch_ast_classified.json`, `scratch_ast_imports.json`, `scratch_tracked_files.txt`). Exclude from canonical deliverables cleanly. |

**Git Object Database & Exact Total Count:**
- `git count-objects -vH`: `count: 3505`, `size: 27.04 MiB`, `in-pack: 485`, `packs: 1`, `size-pack: 516.87 KiB`.
- Exact Git-tracked partition: **`1,406` = `507` (`scratch/chrome_profile/`) + `899` (Manifest files)** (`0` tracked files outside those two sets; `0` manifest files untracked).
- Historical commits beyond Phase 9D doc baseline `356c5321`: `git log` confirms subsequent commits up to `33e50d47` (`agents-hardening`) committed ~79 files / 14,802 insertions / 599 deletions (Phase 9A–9D reports and hardened tests/modules), leaving `git status --short` completely clean prior to `docs/audits/phase9r_a/` creation.

---

## 2. Inventory & LOC Measurement Reconciliation

| Metric | 9R-A Reported Value | Verified 9R-B Value | Exact Cause of Variance |
|---|---:|---:|---|
| Git-tracked files (`git ls-files`) | 1,406 | **1,406** | Exact match (`899` manifest + `507` Chrome profile) |
| Inventoried manifest rows | 899 | **899** (+ **10** gitignored `models/*.py` = **909** scope) | Identical across `03_REPOSITORY_FILE_MANIFEST.jsonl` and `14_PROPOSED_FILE_MIGRATION_MAP.csv` |
| Python files in manifest | 625 | **625** (+ **10** under `models/` = **635** non-venv Python files) | 9R-A excluded gitignored `models/resource_manager/` |
| Physical LOC across manifest (9R-A total) | 209,320 | **214,756** physical / **187,577** non-blank / **179,110** non-hash code | **Exact delta = `5,436` LOC**, which equals `frontend/package-lock.json` (`file_type=lockfile`, 5,436 lines) excluded in 9R-A's LOC sum |
| Python LOC in manifest | 175,221 | **175,221** physical (exact match) | Plus **1,951** physical LOC across the 10 gitignored `models/*.py` files (**1,385** in `models/resource_manager/`) |

### Selected High-Risk Files: Reconciled Line Breakdowns

| File Path | Physical Lines | Non-Blank Lines | Non-Comment / Non-Blank (`#` excluded) | Notes |
|---|---:|---:|---:|---|
| `core/executive_agent.py` | 3,317 | 2,976 | 2,866 | 100% legacy; `0` active production callers |
| `core/orchestrator.py` | 2,916 | 2,699 | 2,596 | Hybrid: ~1,750L active Phase 9C/9D + ~1,130L dormant `process_turn`/`create_workflow`/`decompose_compound_command` |
| `core/task_state_store.py` | 2,582 | 2,387 | 2,339 | Active canonical SQLite store |
| `core/task_scheduler.py` | 1,931 | 1,770 | 1,728 | 100% legacy; `0` active production callers |
| `core/scheduler/scheduler.py` | 1,601 | 1,475 | 1,422 | Active canonical `DeterministicScheduler` |
| `security/approval_manager.py` | 1,454 | 1,347 | 1,326 | Active canonical Phase 9D HITL approval store |
| `execution/tools/calling_layer.py` | 1,359 | 1,256 | 1,215 | Active capability-enforcing tool gateway |
| `core/multi_level_decision_router.py` | 1,350 | 1,219 | 1,151 | Legacy router (`0` active runtime calls) |
| `services/action_executor.py` | 1,119 | 996 | 969 | Legacy executor (`AssistantManager.execute_last_intent` dead) |
| `services/assistant_manager.py` | 1,013 | 864 | 818 | Hybrid startup coordinator + dead compatibility methods |
| `frontend/src/App.tsx` | 905 | 833 | 833 | Monolithic React view shell requiring hook split |

### Limitations of 9R-A Manifest Generators (`build_manifests_and_csvs.py`)
1. Treated any file imported by any non-test module as `ACTIVE_PRODUCTION` (400 files), inflating active counts with mutually-importing dormant subsystems (`core/task_scheduler.py`, `core/harness/`, `core/fast_router.py`, `core/coordinator/`).
2. Used path-prefix heuristics rather than call-graph / entry-point tracing from `main.py` and `server/app.py`.
3. Produced **2 destination path overwrites** in `14_PROPOSED_FILE_MIGRATION_MAP.csv`:
   - `core/events.py` + `core/event_bus.py` -> both mapped to `core/events/event_bus.py` (`MERGE`).
   - `core/llm_providers/ollama_client.py` + `providers/llm/ollama_provider.py` -> mapped to `providers/llm/ollama_provider.py`.
4. Missed 10 gitignored Python files under `models/` and misclassified untracked `*.wav` debug files as committed (`DEL-006`).

---

## 3. Resolution of All Specific Audit Contradictions

1. **`core/fast_router.py` (`DELETE_CANDIDATE` vs retained fast routing):**  
   Static AST + dynamic probe confirm `core/orchestrator.py` imports `fast_classify_intent` and `normalize_addressing` at top-level (`L38`), **solely inside dead methods** (`process_turn` `L2213, 2218` and `decompose_compound_command` `L2829, 2866, 2879`). Active triage runs inside `MainAgent` (`agents/main_agent.py`) and deterministic rules live in `orchestration/fast_path/rule_engine.py`. **Resolution:** Mark `core/fast_router.py` for **deprecation & removal (`9R-C2`)** ONLY AFTER stripping dead methods from `Orchestrator` and ensuring any still-referenced helpers (`normalize_addressing` if retained by `RuleEngine`/tests) are absorbed into `orchestration/fast_path/rule_engine.py`.

2. **`core/coordinator/coordinator.py`, `core/integration/runtime.py` (`V2IntegrationRuntime`), `core/integration/production_adapter.py` (`V2ProductionAdapter`):**  
   Neither `main.py` nor `server/app.py` imports `Coordinator`, `V2IntegrationRuntime`, or `V2ProductionAdapter`. `Orchestrator` (`core/orchestrator.py` + `UnifiedInputPipeline` + `DeterministicScheduler` + `PlannerAgent` + `PydanticAIExecutionAgent` + `VerifierAgent`) IS the sole production authority (`CONSOLIDATED`). **Resolution:** Retire `core/coordinator/` (`9R-C2`) after moving `FAST_ACTION_PATTERNS` (`core/coordinator/router.py` used by `core/planner/planner.py:230`) to `orchestration/fast_path/patterns.py` and migrating V2 test harnesses to `tests/integration_harness/`.

3. **`OrchestrationDecision.delegate` (`core/orchestrator.py:147`) vs retired `ExecutiveAgent`:**  
   Grep across the entire repository confirms `.delegate` is read ONLY inside `core/orchestrator.py` (within `process_turn()`), which has **0 active callers** (the single hit in `conversation_session.py:508` is `self._process_turn_async`). `delegate="ExecutiveAgent"` is dead metadata inside dead `Orchestrator.process_turn()`, NOT active delegation. **Resolution:** Safe to delete alongside dead `Orchestrator.process_turn()` in `9R-C1/C2`.

4. **`core/confirmation_manager.py:565 resolve_confirmation()` importing `get_executive_agent` (`L572`):**  
   AST scan proves `resolve_confirmation()` has **0 production callers** — it is invoked solely by `tests/hardening/test_oct13_defect_regressions.py`. Active approval resolution runs through `Orchestrator.resolve_approval()` -> `ApprovalManager.record_human_decision()`. **Resolution:** Delete `resolve_confirmation()` after migrating `test_oct13_defect_regressions.py` in `9R-C1`.

5. **`services/assistant_manager.py` importing `ActionExecutor` and `core.llm_router`:**  
   Full file read (`1013` lines) confirms: `L10 analyze_intent` is unused; `L25 self.executor = ActionExecutor(...)` is called solely inside dead `L797 execute_last_intent()` (0 callers); `L716 last_llm_sec` sits inside compatibility `process_text_pipeline()`. **Resolution:** Strip dead execution/routing methods (`execute_last_intent`, `process_text_pipeline`) and relocate startup/lifecycle wiring to `bootstrap/assistant_lifecycle.py`; retire `services/action_executor.py` (`1119` lines) cleanly.

6. **`core/agent_harness.py` (`AgentHarness`) vs `core/harness/harness.py` (`SamHarness`):**  
   9R-A kept `AgentHarness` (moving it to `core/harness/agent_harness.py`) while deleting `core/harness/harness.py` — risking accidental package deletion if ordered poorly. Direct read of `execution/agents/execution_agent.py:735-739` proves `PydanticAIExecutionAgent.execute_step()` instantiates `AgentHarness` on **every active step**! Meanwhile `SamHarness` (`core/harness/harness.py`) has 0 active production callers. **Resolution:** Relocate `core/agent_harness.py` to `execution/harness.py` (`9R-C3`), move `format_app_display_name` & `is_valid_contact_name` out to `capabilities/desktop/formatting.py`, then delete `core/harness/`.

7. **`core/events.py` vs `core/event_bus.py` Collision:**  
   Reading both files shows `core/events.py` (122L) is NOT a competing bus: it holds telemetry/state metrics (`StateStore`) and its `emit_event` forwards directly to `core/event_bus.EventBus` (`L106-114`). **Resolution:** Zero collision — map `core/event_bus.py -> events/bus.py` and `core/events.py -> events/state.py`.

8. **`core/llm_providers/ollama_client.py` vs `providers/llm/ollama_provider.py` Collision:**  
   `ollama_client.py` (16L) is a minimal facade calling `providers/llm/gateway.py`, whereas `ollama_provider.py` (193L) implements `OllamaProvider(BaseLLMProvider)`. Merging by overwrite would destroy `OllamaProvider`! **Resolution:** Absorb `OllamaClient` callers (`services/greeting_engine.py:18`) directly into `providers/llm/gateway.py` and delete `core/llm_providers/`.

9. **`providers/llm/gemini_client.py:146` Hidden Dependency on `core.llm_router`:**  
   `ask_gemini()` lazily imports `_get_conversation_context, _get_working_memory_context` from `core.llm_router`. Deleting `core/llm_router.py` naively would trigger runtime `ImportError` when `conversation_mode=True`. **Resolution:** Replace `L146` with `memory/context_assembler.py` before deleting `core/llm_router.py`.

10. **Misplaced Domain Adapters (`terminal` & `whatsapp` under `desktop`):**  
    9R-A mapped `execution/adapters/terminal.py` -> `capabilities/desktop/terminal.py`. Terminal execution is a top-level SAM capability (`SAM_CAPABILITIES`). **Resolution:** Map `execution/adapters/terminal.py` -> `capabilities/terminal/adapter.py` and `execution/drivers/desktop/terminal_actions.py` -> `capabilities/terminal/driver.py`; map `execution/drivers/desktop/whatsapp.py` -> `capabilities/whatsapp/desktop_bridge.py`.

11. **`server/router.py:31 FileReadTool` & `contracts/tool.py:BaseTool` Security Boundaries:**  
    `server/router.py:532-572` uses `FileReadTool` (`READ_ONLY`, enforces `PathSanitizer` + `FileSystemPolicy`) — safe behavior, minor layering breach (UI router importing execution adapter). Meanwhile `contracts/tool.py:103-197` dynamically imports `security.approval_manager` and `security.capability` inside `BaseTool.execute()`. **Resolution:** Keep fail-closed security template-method enforcement intact inside `execution/tools/base.py:BaseTool(BaseToolContract)`, keep pure schema interface in `contracts/tool.py`, and wrap file reads behind a `persistence/workspace_reader.py` service for `server/router.py`.

12. **Two Critical Runtime Isolation & Boundary Gaps Uncovered in WP2 Dynamic Probing:**  
    - **`memory/memory_manager.py:37-40` & `memory/storage/sqlite_store.py:30-34`** ignore `SAM_DATABASE_PATH` and write directly to `database/memory.db` during tests/probes unless explicitly patched. Must unify via `persistence/database.py`.
    - **`security/permission_manager.py:197-202, 238`** imports `execution.drivers.whatsapp.driver.WhatsAppAutomation` and calls `resolve_recipient()` (triggering live Windows UIA focus/search on WhatsApp Desktop!) plus `execution.drivers.desktop.terminal_actions` inside risk evaluation. **Must decouple `security/` from `execution/drivers/` in `9R-C3`.**
