# Phase V3-B — 07. Resource and Regression Report

## 1. Incremental Overlay Resource Overhead

Measured on Windows 11 (`Python 3.14.3`, `PySide6 6.11.2`) by `scratch/run_v3b_acceptance.py` (`summary_v3b.json`):

| Metric | Measured Value | Notes |
|---|---:|---|
| Overlay startup (`startup_ms`) | `88.1 ms` | `QApplication` + `PassiveAnnotationOverlay` init + first frame |
| Annotation update (`annotation_update_ms`) | `11.79 ms` | Freshness check + union geometry resize + repaint |
| Process RSS before overlay (`rss_start_mb`) | `73.4 MB` | Python + PySide6 imported |
| Process RSS with active overlay (`rss_active_mb`) | `98.4 MB` | Active rendering of 4 annotation frames |
| Incremental RSS (`incremental_rss_mb`) | **`25.0 MB`** | Bounded geometry (union bbox + `24px` margin) |
| Idle / post-completion cleanup | `active_count=0`, `isVisible()=False` | Timer stopped immediately on `clear_all("task_completed")` |
| `GetWindowDisplayAffinity` | `0x11` (`WDA_EXCLUDEFROMCAPTURE`) | `ok=True` |
| `mss` pixel capture exclusion diff | **`0.00`** | Bright `#FF00FF` overlay vs baseline desktop capture (`excluded=True`) |

> Note: Co-residency overhead alongside live OVMS GPU + Whisper NPU + Kokoro CPU was validated in Phase V2 Readiness (`900.7s` mixed workload; historical context — **not** re-run in V3-B). OVMS is currently stopped (no `ovms` process, port `8101` free).

## 2. Impact-Selected Backend Regression Results (`AGENTS.md` §5)

Executed strictly within the Phase 9G+ impact-based policy (no automatic `T5` full-suite `pytest tests/`):

Command:
```powershell
python -m pytest tests/ui/ tests/safety/ tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py tests/perception/test_v2a_integrated_app.py -q --tb=short
```

Result: **`74 passed in 72.61s`** (0 failed, 0 skipped)

| Test File | Tests | Result |
|---|---:|---|
| `tests/architecture/test_architecture_rules.py` | 18 | PASS |
| `tests/perception/test_v2a_integrated_app.py` | 4 | PASS |
| `tests/safety/test_safety_concurrency_and_execution_gates.py` | 10 | PASS |
| `tests/safety/test_safety_contracts_and_killswitch.py` | 7 | PASS |
| `tests/safety/test_windows_input_arbiter_and_security.py` | 6 | PASS |
| `tests/services/test_voice_session.py` | 16 | PASS |
| `tests/ui/test_floating_dock.py` | 5 | PASS |
| `tests/ui/test_permission_centre.py` | 4 | PASS |
| `tests/ui/test_v3b_annotations_and_lifecycle.py` | 4 | PASS |
| **Total** | **74** | **74 passed** |

Standalone V3-B test run (`tests/ui/test_v3b_annotations_and_lifecycle.py -vv`): **`4 passed in 2.15s`**.

## 3. React Frontend Test & Production Build

Command:
```powershell
Set-Location frontend; npx vitest run src/components/approvals/__tests__/BrowserInteractionCard.test.tsx; if ($LASTEXITCODE -eq 0) { npm run build }
```

| Check | Result | Timing |
|---|---|---|
| `BrowserInteractionCard.test.tsx` (Vitest v5.1.0) | **1 test file passed, 2 tests passed** | `5.40s` (`50ms` test runtime) |
| `tsc && vite build` (Vite v6.4.5) | **PASS** (1,623 modules transformed) | `3.65s` |

## 4. Historical Baseline Separation

Per `AGENTS.md` §5, unexecuted historical suites are **not** claimed as re-run in Phase V3-B:
- Historical `T5` full-suite baseline (`1,944 passed`, `scratch/pytest_9f_final.xml`) — historical context only.
- Phase V2 Closure `T3` suite (`165 passed, 1 skipped in 82.03s`) — historical context only.
- Phase V2 Readiness `900.7s` full-stack OVMS/Whisper/Kokoro co-residency — historical context only.
- Harmless `DeprecationWarning` observed in `scratch/run_v3b_acceptance.py:43`: `mss.mss` deprecated in favor of `mss.MSS`.
