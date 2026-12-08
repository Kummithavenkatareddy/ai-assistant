# SAM — Testing Strategy & Optimization Report (Phase 9G)

**Effective Policy:** Phase `9G+` Mandatory Impact-Based Testing (`T0`–`T3` Default; `T5` Explicit Owner Sign-Off Only)  
**Authoritative Governance:** [AGENTS.md §5](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md), [docs/TESTING.md](file:///c:/Users/kvred/projects/ai-assistant/docs/TESTING.md), [scripts/select_tests.py](file:///c:/Users/kvred/projects/ai-assistant/scripts/select_tests.py)  
**Historical Baseline Reference:** `1,944 passed` in `3,110.57s` (`scratch/pytest_9f_final.xml`) — retained strictly as **historical Phase 9F evidence**, NOT re-run in Phase 9G.

---

## 1. Owner-Directed Policy Shift

Full offline regression (`pytest tests/`) across all `197` backend test modules requires `51+ minutes` (`3,110.57s` observed in Phase 9F) on every cycle and repeatedly triggers expensive fixture initialization across unrelated suites. Starting in Phase `9G`:

1. Automatic full-suite execution (`T5`) before/after ordinary changes is **retired**.
2. Developers and coding agents run **focused impacted slices** (`T0`–`T3`) via [scripts/select_tests.py](file:///c:/Users/kvred/projects/ai-assistant/scripts/select_tests.py).
3. Changes touching foundational layers (`contracts/`, `bootstrap/`, `persistence/`, `security/`, `execution/tools/calling_layer.py`, `execution/tools/base.py`, `tests/conftest.py`) automatically escalate to `T3` critical invariants and surface explicit `[UNCERTAINTY]` warnings when AST fan-in is wide.
4. No existing behavioral assertions were weakened and zero `skip`/`xfail` markers were introduced.

---

## 2. Impact Selector Design (`scripts/select_tests.py`)

[scripts/select_tests.py](file:///c:/Users/kvred/projects/ai-assistant/scripts/select_tests.py) combines:
- **Git & Manual Input Modes:** `--files <paths...>`, `--changed` (working tree), `--base <git-ref>`, `--subsystem <names...>`.
- **AST Reverse-Import Graph:** Parses production packages (`agents`, `bootstrap`, `capabilities`, `contracts`, `core`, `events`, `execution`, `interaction`, `logs`, `memory`, `orchestration`, `persistence`, `providers`, `security`, `server`, `services`) and `tests/test_*.py` / `tests/**/test_*.py` to locate direct and transitive dependents without executing code.
- **Domain Subsystem & Escalation Rules (`T0`–`T3`):**
  - `T0`: Core smoke (`test_phase9r_c3_bootstrap.py`, `test_task_state_invariants.py`, `test_capability_registry.py`).
  - `T1`: Directly mapped unit modules.
  - `T2`: Default developer integration tier (direct callers, AST dependents, frontend Vitest targets when `--include-frontend` is set).
  - `T3`: Security, persistence migrations, live modification/cancellation concurrency invariants, contract neutrality, and [test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py).
- **Strict Exclusions by Policy:** `-m "not hardware and not live_app and not live_llm and not benchmark"` remains default for offline runs (`T4` holds real-weight, subprocess crash, and native bundle suites on demand).

### Verified Selector Commands Observed
- `.\agent\Scripts\python.exe scripts/select_tests.py --files orchestration/lifecycle/modification_coordinator.py --tier T2 --preview` -> selected **`9`** targeted backend test modules (`[UNCERTAINTY]` reported for `80`-file fan-in).
- `.\agent\Scripts\python.exe scripts/select_tests.py --subsystem voice --tier T2 --run` -> selected **`10`** backend targets -> **`65 passed in 24.54s`** (`27.26s` total including selection).
- `.\agent\Scripts\python.exe scripts/select_tests.py --files orchestration/scheduling/scheduler.py orchestration/lifecycle/modification_coordinator.py orchestration/lifecycle/outcome_evaluator.py orchestration/orchestrator.py server/ws.py server/router.py --tier T3 --include-frontend --run` -> selected **`16`** backend targets + `2` frontend Vitest files + `npm run build` -> **`131 passed in 176.32s`**, **`34 passed in 1.90s`** (Vitest), and production build succeeded in **`3.48s`**.

---

## 3. Root-Cause Fixture Optimizations (`tests/conftest.py` & `server/ws.py`)

### A. Offline `LayaIntentClassifier` & `Kokoro` Model Boundary Isolation (`tests/conftest.py`)
**Root Cause:** In deterministic test runs (`TESTING=1`), `_cleanup_test_singletons()` reset singletons between every test while routing/arbitration tests called `LayaIntentClassifier.initialize()` (loading real local PyTorch/Laya model state, taking up to `44.80s` in `test_matrix_e_waiting_task_slot_answer` alone) and `TTSRuntime._ensure_kokoro()` attempted ONNX initialization when unmocked.  
**Fix:** In [tests/conftest.py](file:///c:/Users/kvred/projects/ai-assistant/tests/conftest.py), for all tests not marked `live_llm`, `hardware`, or `benchmark`:
- `LayaIntentClassifier.initialize` short-circuits to `False` so `LayaIntentClassifier.classify` cleanly uses its existing safe fallback (`InteractionType.CHAT`). Tests that inject mock `_agent` instances (`_is_loaded = True`) remain unaffected.
- `TTSRuntime._ensure_kokoro` uses `_OfflineFakeKokoro` synthesizing deterministic silent float32 numpy buffers with the configured sample rate unless `hardware`/`live_llm`/`benchmark` is explicitly requested.

### B. WebSocket Broadcast Coroutine Leak Elimination (`server/ws.py`, `server/router.py`)
**Root Cause:** Cross-thread `EventBus` listeners and REST callbacks previously created `self.broadcast(message)` coroutines before checking loop teardown state or scheduling via `run_coroutine_threadsafe`, emitting `RuntimeWarning: coroutine 'WebSocketConnectionManager.broadcast' was never awaited` when `TestClient` closed its asyncio loop concurrently.  
**Fix:** Replaced direct `run_coroutine_threadsafe` calls with `schedule_broadcast` / `schedule_broadcast_bytes` using `loop.call_soon_threadsafe(_enqueue)`, and guarded `_enqueue()` with `self._loop is loop and not loop.is_closed() and loop.is_running() and self._active_connections` before creating any coroutine.

---

## 4. Measured Pre/Post Optimization Timings & Warning Reduction

| Measurement | Before Optimization | After Optimization | Delta |
| --- | --- | --- | --- |
| 5-file core orchestration + arbitration + architecture batch (`test_conversation_task_arbitration.py`, `test_pending_interaction_routing.py`, `test_phase9e_live_modification.py`, `test_phase9f_runtime_stabilization.py`, `test_architecture_rules.py`) | `81 passed, 11 warnings in 152.05s` | `81 passed, 0 warnings in 48.10s` | **`3.16x` faster (`-68.4%`), warnings `11 -> 0`** |
| `test_matrix_e_waiting_task_slot_answer` (single Laya-heavy test) | `44.80s` | `< 1.0s` (inside `48.10s` batch) | **`> 40x` speedup** |
| Routing regression spot-check (`test_canonical_input_routing.py`, `test_clarification.py`, `test_phase3_2_laya_intent_engine.py`, `test_whatsapp_confirmation_integrity.py`, `test_search_routing.py`) | Real Laya timeout/weight cost | `76 passed, 0 warnings in 24.61s` | Clean deterministic execution |
| `T2` voice impacted run (`--subsystem voice --tier T2 --run`) | Full-suite or manual subset | `65 passed in 24.54s` (`27.26s` total) | Fast continuous voice feedback loop |
| `T3` orchestration + server impacted gate (`select_tests.py --tier T3 --include-frontend --run`) | `3,110.57s` (`51m 50s`) full historical suite | `131 passed in 176.32s` + `34 passed` Vitest (`1.90s`) + Vite build (`3.48s`) | **`17.6x` faster** than full `T5` gate for safe daily certification |
| WS + Phase 9D approval lifecycle batch (`test_phase9d_approval_lifecycle.py`, `test_websocket_bridge.py`, `test_websocket_stabilization.py`) | Unawaited `broadcast` coroutine warnings | `18 passed, 0 warnings in 23.52s` | **`0` warnings** |

---

## 5. Historical CSV Integrity Fix

During WP0 baseline verification of Phase 9F audit files, `docs/audits/phase9f/11_ORIGINAL_PHASE9A_GAP_CROSSWALK.csv` failed CSV schema validation on `GAP-15` (row 16 had `10` columns instead of `8` due to unquoted commas in `runtime_or_test_evidence`). Quoted the affected field and verified all 3 Phase 9F CSV files (`06_RUNTIME_RESOURCE_BENCHMARKS.csv` width `32`, `10_CUMULATIVE_ACCEPTANCE_SCENARIO_MANIFEST.csv` width `18`, `11_ORIGINAL_PHASE9A_GAP_CROSSWALK.csv` width `8`) parse uniformly.
