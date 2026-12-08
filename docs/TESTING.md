# SAM — Permanent Testing Policy & Impact-Based Execution Guide

**Effective:** Phase `9G+` (Owner-Directed Policy Change)  
**Selector CLI:** [scripts/select_tests.py](file:///c:/Users/kvred/projects/ai-assistant/scripts/select_tests.py)  
**Pytest Config:** [pytest.ini](file:///c:/Users/kvred/projects/ai-assistant/pytest.ini)

---

## 1. Mandatory Policy Rules

1. **No Automatic Full Suite Execution:** Do NOT run the entire `pytest tests/` suite automatically before or after ordinary development changes. The historical offline baseline (`1944 passed` in `scratch/pytest_9f_final.xml`) took `3,110.57s` (`51m 50s`) and is retained strictly as **historical evidence**, never as a claim that all `1,944` tests ran after a recent edit.
2. **Impact-Based Testing Is the Default:** Every edit is verified by selecting tests for modified modules, transitive dependents, shared contracts, fixtures, and affected security/persistence/integration paths via [scripts/select_tests.py](file:///c:/Users/kvred/projects/ai-assistant/scripts/select_tests.py).
3. **Full Regression Requires Explicit Owner Authorization:** Running `T5` (the entire offline suite) requires an explicit release/major integration justification and owner sign-off.
4. **No Assertion Weakening or Blanket Deletion:** Never delete existing behavioral coverage or add `skip`/`xfail` pragmas to manufacture faster feedback. Always distinguish **historical baseline** from **newly executed verification** in reports.
5. **Fast Deterministic Boundaries:** Deterministic unit/routing/orchestration suites (`TESTING=1`) must isolate real model weights (`Laya`, `Qwen`, `Whisper`, `Kokoro`), OpenVINO, live browsers/apps, and audio hardware unless explicitly testing model inference under `T4`.

---

## 2. Testing Tiers (`T0`–`T5`)

| Tier | Name | Scope & Target Use | Typical Budget |
| --- | --- | --- | --- |
| **T0** | Smoke | Fast import, bootstrap composition, capability registration, and invariant checks | `5–30s` |
| **T1** | Focused Unit | Directly modified modules, functions, classes, and unit contracts | `10–60s` |
| **T2** | Impacted Integration | Callers, consumers, AST transitive dependents, shared contracts, and affected frontend suites | `1–3m` |
| **T3** | Critical Framework | Security, persistence/migrations, concurrency barriers, cancellation, supersession, and architecture rules | `2–5m` |
| **T4** | Specialized Acceptance | Real LLM/model weights, OpenVINO/hardware audio, real subprocess crash tests, benchmarks, native packaging (`@pytest.mark.hardware`, `live_app`, `live_llm`, `benchmark`) | On demand |
| **T5** | Full Regression | Entire offline backend regression (`pytest tests/`) | Explicit owner authorization only |

---

## 3. Daily Usage Commands

```powershell
# Preview tests impacted by specific changed files (T2 default)
.\agent\Scripts\python.exe scripts/select_tests.py --files orchestration/scheduling/scheduler.py --tier T2 --preview

# Preview tests impacted by current working tree changes
.\agent\Scripts\python.exe scripts/select_tests.py --changed --tier T2 --preview

# Run impacted backend + frontend tests for working-tree or base-branch diff
.\agent\Scripts\python.exe scripts/select_tests.py --base main --tier T2 --run

# Run focused subsystem suite (e.g., voice or security)
.\agent\Scripts\python.exe scripts/select_tests.py --subsystem voice --tier T2 --run

# Run critical framework + security invariants after touching persistence/contracts/calling_layer
.\agent\Scripts\python.exe scripts/select_tests.py --files persistence/task_state_store.py --tier T3 --run
```
