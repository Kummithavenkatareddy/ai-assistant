# Phase 9R-B — Deletion Approval Register (`08_DELETION_APPROVAL_REGISTER.md`)

**Policy:** No file, module, or artifact may be deleted until ALL **9 mandatory deletion prerequisites** pass:
1. Static AST scan proves `0` remaining production importers (or migration patch removes them atomically in the same batch).
2. Dynamic 15-scenario probe confirms `0` runtime calls through production entry points (`main.py`, `server/app.py`).
3. All importing test files enumerated and assigned explicit outcome (**Retire** if testing only deleted legacy implementation, or **Update** to canonical API).
4. Search confirms `0` un-migrated script, config, docs, or build spec string references (`build_sidecar.py`, `sam.spec`, `src-tauri/`, JSON configs).
5. Explicit Git commit checkpoint / reversible batch rollback boundary defined.
6. Unique helper symbols inspected and extracted to canonical owners if still needed (see `07_SYMBOL_MERGE_AND_SPLIT_MAP.csv`).
7. Non-empty replacement owner explicitly verified.
8. `.gitignore` and test-collection implications checked (`pytest --collect-only`).
9. Deletion executed ONLY in its assigned Phase `9R-C` batch, never during `9R-B`.

---

## 1. Approved Deletion Candidates (Direct Legacy Retirement)

| ID | Candidate Path | Physical LOC | Static Prod Importers | Dynamic Calls | Replacement Owner | Required Pre-Deletion Migrations / Checks | Batch | Verdict |
|---|---|---:|---|---:|---|---|---:|---|
| **DEL-01** | `core/executive_agent.py` | 3,317 | `core/confirmation_manager.py:572` (dead `resolve_confirmation`), `core/task_scheduler.py` | **0** | `orchestration/orchestrator.py` + `agents/*` | Migrate/delete `resolve_confirmation()` & retire/update 18 legacy test files (`test_executive_agent_boundary.py`, `test_oct13_defect_regressions.py`, etc.) | **9R-C1** | **APPROVED WITH PREREQS** |
| **DEL-02** | `core/task_scheduler.py` | 1,931 | `core/agent_pool.py` (`TaskStatus`), `core/harness/harness.py` | **0** | `orchestration/scheduler/scheduler.py` (`DeterministicScheduler`) | Split/replace `TaskStatus` import in `core/agent_pool.py` + retire `SamHarness` + update/retire 17 test files | **9R-C2** | **APPROVED WITH PREREQS** |
| **DEL-03** | `core/harness/harness.py` & `core/harness/__init__.py` | 284 + 31 | `core/orchestrator.py:1788` (dead `_get_harness`), `core/conversation_manager.py:1198` (`format_app_display_name`) | **0** | `execution/harness.py` (`AgentHarness`) | Move `format_app_display_name` & `is_valid_contact_name` to `capabilities/desktop/formatting.py`; strip `_get_harness` from `Orchestrator`; update `test_deterministic_app_execution.py` | **9R-C2** | **APPROVED WITH PREREQS** |
| **DEL-04** | `core/fast_router.py` | 633 | `core/orchestrator.py:38` (dead `process_turn`/`decompose`), `conversation_manager.py:119`, `conversation_task_router.py:1244`, `task_scheduler.py:22`, `intent_router.py:7` | **0** | `agents/main_agent.py` + `orchestration/fast_path/rule_engine.py` | Verify `conversation_manager` & `conversation_task_router` calls; preserve `normalize_addressing` in `orchestration/fast_path/`; update 11 test files | **9R-C2** | **APPROVED WITH PREREQS** |
| **DEL-05** | `core/intent_router.py` | 45 | `core/workflow_planner.py:67` (dead) | **0** | `agents/main_agent.py` | Delete alongside `core/workflow_planner.py` | **9R-C1** | **APPROVED WITH PREREQS** |
| **DEL-06** | `core/llm_router.py` | 416 | `providers/llm/gemini_client.py:146`, `core/workflow_engine.py:370`, `services/assistant_manager.py:10, 716` | **0** | `providers/llm/gateway.py` + `memory/context_assembler.py` | **CRITICAL:** Replace `gemini_client.py:146` lazy import `_get_conversation_context/_get_working_memory_context` & clean `assistant_manager.py` first | **9R-C1** | **APPROVED WITH PREREQS** |
| **DEL-07** | `core/multi_level_decision_router.py` | 1,350 | `core/conversation_task_router.py:1500` (`sanitize_prompt`), `core/task_scheduler.py:1603` | **0** | `agents/main_agent.py` | Extract `sanitize_prompt` to `interaction/` or `security/`; update 3 test files | **9R-C2** | **APPROVED WITH PREREQS** |
| **DEL-08** | `core/workflow_context.py`, `core/workflow_engine.py`, `core/workflow_planner.py` | 93 + 383 + 284 | Only internal (`workflow_engine` -> `workflow_context`); `0` external active | **0** | `orchestration/orchestrator.py` + `agents/planner_agent.py` | Confirm 0 script references before removal | **9R-C1** | **APPROVED** |
| **DEL-09** | `workflows/whatsapp/langgraph_workflow.py` | 425 | `core/orchestrator.py:1943` (dead `create_workflow`) | **0** | `capabilities/whatsapp/` + `orchestration/scheduler/` | Strip dead `create_workflow` from `Orchestrator` | **9R-C1** | **APPROVED WITH PREREQS** |
| **DEL-10** | `services/action_executor.py` | 1,119 | `services/assistant_manager.py:9, 25, 797` (dead `execute_last_intent`) | **0** | `execution/tools/calling_layer.py` + `capabilities/*` | Remove `self.executor` & `execute_last_intent()` from `AssistantManager`; migrate `test_whatsapp_recipient_resolver.py` if referenced | **9R-C1** | **APPROVED WITH PREREQS** |
| **DEL-11** | `core/coordinator/__init__.py`, `coordinator.py`, `interfaces.py`, `results.py`, `router.py` | 16 + 487 + 42 + 30 + 150 | `core/integration/runtime.py`, `core/planner/planner.py:230` (`FAST_ACTION_PATTERNS`) | **0** | `orchestration/orchestrator.py` | Move `FAST_ACTION_PATTERNS` to `orchestration/fast_path/patterns.py` & migrate 3 coordinator/integration tests before deleting | **9R-C2** | **APPROVED WITH PREREQS** |
| **DEL-12** | `core/llm_providers/ollama_client.py` | 16 | `services/greeting_engine.py:18` | **0** (greeting legacy) | `providers/llm/gateway.py` | Update `services/greeting_engine.py` to call `providers.llm.gateway.generate_chat(provider="ollama")`; DO NOT overwrite `providers/llm/ollama_provider.py` | **9R-C5** | **APPROVED WITH PREREQS** |
| **DEL-13** | `infrastructure/__init__.py`, `core/__init__.py`, `pipelines/__init__.py`, `services/__init__.py` | 5 + 57 + 5 + 1 | Package shims only | N/A | Target root packages | Delete `infrastructure/` immediately (`9R-C1`); retire `core/`, `pipelines/`, `services/` `__init__.py` ONLY in `9R-C5/C6` after subpackage moves complete | **9R-C1 / C5 / C6** | **APPROVED SEQUENCED** |
| **DEL-14** | `core/events.py` (ONLY duplicate bus claim) | 122 | ~25 prod importers | **Active** | **RETAINED & MOVED -> `events/state.py`** | Phase 9R-A `MERGE` overwrite would break 25 telemetry callers; move cleanly to `events/state.py` | **9R-C2** | **REJECTED FOR DELETION (MOVE INSTEAD)** |

---

## 2. Phase 9R-A Deletion Candidates Explicitly REJECTED or DEFERRED

| 9R-A Item | Why Phase 9R-B Rejects / Defers Deletion | Correct Action |
|---|---|---|
| `core/agent_harness.py` (if confused with `core/harness/`) | **REJECTED:** Dynamic probe & `execution/agents/execution_agent.py:735` prove `AgentHarness.execute_assigned_step()` is **ACTIVE PRODUCTION** on every execution step | **MOVE -> `execution/harness.py`** (`9R-C3`) |
| `ARCHITECTURE.md` (marked `DELETE_CANDIDATE` in 9R-A) | **REJECTED:** Should be archived/superseded cleanly (`docs/historical/ARCHITECTURE_PRE_9R.md` + updated root `ARCHITECTURE.md`) rather than silently deleted without replacement | **MOVE/SUPERSEDE** (`9R-C1` / `9R-D`) |
| `DEL-006` (`debug_p019_*.wav`, `debug_p020_*.wav` at root) | **CORRECTED:** `git ls-files` confirms `0` tracked files; they are gitignored (`*.wav`) runtime dumps written by `TTSRuntime._capture_p019_pcm()` | Fix generator flag `SAM_DEBUG_AUDIO_DUMP=1`, unlink local `.wav` scratch dumps safely; keep wakeword `.wav` test assets |
| `scratch/chrome_profile/` (507 tracked files) | Contains live browser session/cookie SQLite artifacts checked into Git (`git ls-files = 507`), NOT runtime code to just `rm` carelessly | Untrack with `git rm -r --cached scratch/chrome_profile/` + add `scratch/chrome_profile/` to `.gitignore` (`9R-C0`), noting prior history retains commits until an explicit rewrite |
| `workflows/*` (non-LangGraph files: `base/`, `browser/`, `spotify/`, `whatsapp/workflow.py`, `cross_app/`) | Imported by `core/workflow_state_machine.py` & `tests/architecture/test_memory_architecture.py` | **DEFER (`REVIEW_REQUIRED`)** until `9R-C4` verifies whether `WorkflowStateMachine` helpers belong in `capabilities/` or archive |
