# Phase V4.5 — Durable Dependency Recovery & Placeholder Path Guard

**Date:** 2026-12-28

## 1. Root Cause (`task_fe9cac8ca9b250d6bd2aebc9dead98c5`)

At startup, recovered task `task_fe9cac8ca9b250d6bd2aebc9dead98c5` ran `step_2` (`terminal.git_inspect`) after an already-completed `step_1` (`files.discover_project`) and failed with:

> `No repository path provided and no verified project in session context.`

Two bugs contributed:
1. **`orchestration/recovery/durable_recovery.py:338`:** When rehydrating a `COMPLETED` step outside `rehydrate_step_from_reports()`, it constructed an empty `ActionResult(data={}, ...)` and never re-hydrated `ProjectContextCache` from the recovered verified `files.discover_project` step.
2. **`agents/planner_agent.py` & `capabilities/terminal/tools.py`:** V4.4 model output contained a fabricated placeholder `repo_path="path/to/ai_assistant_project"`, which was not rejected/stripped during plan validation or execution.

## 2. Surgical Fixes Applied

- **`orchestration/recovery/durable_recovery.py`:**
  - Preserved durable `output_data` / `result_data` / `input_context["preserved_output"]` when constructing recovered `ActionResult`.
  - When a recovered step is verified `files.discover_project` with an existing directory `repo_path`/`path`, re-hydrated `ProjectContextCache.record_verified(parent.session_id, _rp, ...)`.
- **`agents/planner_agent.py`:**
  - For `terminal.git_inspect`, strips fabricated placeholder `repo_path` (`path/to/`, `<...>`, `your_project`, `example`) when dependent on a prior step (or raises `PlanValidationError` if no dependency exists).
- **`capabilities/terminal/tools.py`:**
  - Strips placeholder `repo_path` values (`path/to/`, `<repo`, `your_project`) before resolving from verified `ProjectContextCache`.

## 3. Verified Behavior

- Placeholder `repo_path="path/to/ai_assistant_project"` on fresh empty session: **`success=False`, `error_type=MissingRepositoryError`** (never trusts fabricated paths!).
- Placeholder stripped when verified session discovery exists (Test E → Test I): cleanly resolved to verified `C:\Users\kvred\projects\ai-assistant`.
