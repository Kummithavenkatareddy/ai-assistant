# Phase 9R-C9 — Performance, Warnings & Test Diagnostics Report (`08`)

---

## 1. Pre-C9 Baseline Diagnostics Summary (`scratch/pytest_9rc9_baseline.xml`)

- Pre-C9 offline guarded collection: `1899` tests collected (`TESTING=1`).
- Pre-C9 guarded offline run (`-m "not hardware and not live_app and not live_llm and not benchmark"`): **`1897 passed, 2 deselected, 20 warnings in 1078.31s`** (`1077.519s` JUnit XML duration).
- Primary pre-C9 slow outliers recorded via `--durations=30`:
  - `tests/execution/test_browser_decision_loop.py::test_c_multi_step_browser_loop_until_completion` (`22.15s`)
  - Retired `tests/architecture/test_conversation_task_router.py::test_case_16_safeguard_never_attach_completed_task` (`17.21s` — heavy Laya + router cold init)
  - 6x `tests/execution/test_phase9_recovery.py` tests (`~9.1s` each — scheduler thread pool / Laya warmup)
  - `tests/execution/test_orchestrator_phase7.py::test_scenario_6_restart_recovery_multi_task` (`6.69s` teardown — scheduler cleanup wait)

---

## 2. Warning Audit (`laya/agent.py:1668`)

- All `20` warnings observed in the pre-C9 run originated from the third-party HuggingFace `convaiinnovations/laya` checkpoint loader:
  - `laya\agent.py:1668: RuntimeWarning: laya: this checkpoint ships invalid temperatures or values outside [0.5, 5]...`
- Zero DeprecationWarnings or unhandled `sam` runtime warnings escaped `pytest.ini` filters; the third-party `laya` checkpoint warning is environmental to the external model artifact and documented rather than suppressed silently.

---

## 3. Diagnostic Controls

- `tests/conftest.py`: Cleans up `capabilities.spotify.driver`, `capabilities.browser.drivers.chrome_cdp_manager`, `TaskStateStore`, and `DeterministicScheduler` singletons cleanly across offline runs without importing deleted `core.*` / `execution.drivers.*` shims.
- Debug audio capture remains strictly disabled unless `SAM_DEBUG_AUDIO_DUMP=1` is set (`tests/services/test_tts_debug_audio_control.py`), with prior root debug `.wav` files removed.
