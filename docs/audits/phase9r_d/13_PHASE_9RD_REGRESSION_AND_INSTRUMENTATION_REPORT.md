# Phase 9R-D — Final Regression & Side-Effect Instrumentation Report (`13`)

---

## 1. Final Post-Edit Backend Offline Regression (`scratch/pytest_9rd_final.xml`)

Executed **after all final Phase `9R-D` edits** (`events/bus.py`, `server/ws.py`, `orchestration/scheduling/scheduler.py`, `interaction/voice/tts.py`, and test reconciliation updates):

```powershell
$env:TESTING="1"
.\agent\Scripts\python.exe -m pytest tests/ --collect-only -q > scratch\collect_final_9rd.txt
.\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" -q --tb=short --junitxml=scratch\pytest_9rd_final.xml --durations=30
```

| Metric | Observed Result (`scratch/pytest_9rd_final.xml`) | Comparison vs `9R-C9` Final (`1876`) |
| :--- | :---: | :---: |
| Collected Tests | **`1,882`** | `+4` (`+4` Phase `9R-D` regression tests) |
| Executed Offline Tests | **`1,880`** | `+4` |
| Deselected (`hardware`/`live_app`/`live_llm`/`benchmark`) | **`2`** | `0` |
| **Passed** | **`1,880`** (`100%`) | `+4` |
| Failed | **`0`** | `0` |
| Errors | **`0`** | `0` |
| Skipped | **`0`** | `0` |
| Elapsed Wall Time | **`1268.06s`** (`1267.920s` XML) | `+223.92s` (real `DeterministicScheduler` barrier & cold-subprocess tests) |
| Warnings | `26` (all external `convaiinnovations/laya` `agent.py:1668` `RuntimeWarning`) | `+1` from added routing parity test |

Slowest single offline outlier (`--durations=30`): `tests/execution/test_browser_decision_loop.py::test_c_multi_step_browser_loop_until_completion` (`23.80s`).

---

## 2. Side-Effect Instrumentation Audit

- Pre-run SHA-256 hashes captured (`scratch/rd_pre_db_hash.json`) for `.env` and `database/*` (`PRE_HASH_FILES=3`).
- Post-run verification after `run_acceptance_9rd.py` + `pytest_9rd_final`:
  - **`POST_RUN_PROD_DB_ENV_MUTATIONS= 0 []`**
  - **`ROOT_WAV_CLUTTER= []`**
  - **0** unmocked production DB touches, **0** live LLM API calls, **0** external GUI app launches.

---

## 3. Frontend Regression & Build (`frontend/`)

- `npm test -- --run`: **11 test files passed (11), 61 tests passed (61)** in `8.49s` (`scratch/fe_test_9rd.txt`).
- `npm run build` (`tsc && vite build`): **PASSED**, `1621 modules transformed`, built in `4.50s` (`scratch/fe_build_9rd.txt`).
