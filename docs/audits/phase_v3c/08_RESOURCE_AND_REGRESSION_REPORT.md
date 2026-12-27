# Phase V3-C — 08. Resource and Regression Report

## 1. Combined Acceptance Snapshot (`summary_v3c.json`)

Measured during `scratch/run_v3c_acceptance.py` on Windows 11 (`Python 3.14.3`, `PySide6 6.11.2`, system Google Chrome via Playwright headless):

| Metric | Measured Value | Notes |
|---|---:|---|
| Acceptance suite elapsed | `5.28 s` | All 5 MSS exclusion surfaces + positive control + Chrome coords + 5 tasks |
| Process RSS at start (`rss_start_mb`) | `77.1 MB` | Python + PySide6 + mss + numpy |
| Process RSS at end (`rss_end_mb`) | `182.1 MB` | Including Playwright sync driver during run |
| System available RAM | `15,481.1 MB` / `32,384.6 MB` | `ovms_status.services = {}` (OVMS stopped) |
| MSS pixel capture exclusion | **`6 / 6` PASS** | Unexcluded control `diff=158.30`; all 5 SAM surfaces `affinity=0x11, diff=0.00` |
| Coordinate alignment proofs | **`3 / 3` PASS** | Live Chrome scrolled `delta_y=240`, resized/moved exact, neg-monitor DPI `1.5` exact |
| Task traces completed | **`5 / 5` COMPLETED** | See honest evidence labels in `05_COMPLETE_CANONICAL_TASK_TRACES.csv` |

### MSS Pixel Capture Exclusion Across All 5 Surfaces (`04_COORDINATE_AND_CAPTURE_ACCEPTANCE.csv`)

| Surface | Expected | Measured | Result |
|---|---|---|---|
| `00_unexcluded_magenta_control` | `diff > 20` (visible) | `mean_pixel_diff=158.30` | **PASS** |
| `01_compact_dock_pill` | `affinity=0x11, diff < 5.0` | `affinity=0x11, mean_pixel_diff=0.00` | **PASS** |
| `02_expanded_text_input` | `affinity=0x11, diff < 5.0` | `affinity=0x11, mean_pixel_diff=0.00` | **PASS** |
| `03_expanded_permission_centre` | `affinity=0x11, diff < 5.0` | `affinity=0x11, mean_pixel_diff=0.00` | **PASS** |
| `04_contextual_status_card` | `affinity=0x11, diff < 5.0` | `affinity=0x11, mean_pixel_diff=0.00` | **PASS** |
| `05_passive_annotation_overlay` | `affinity=0x11, diff < 5.0` | `affinity=0x11, mean_pixel_diff=0.00` | **PASS** |

> Historical context (not re-run in V3-C): Phase V2 Readiness `900.7s` OVMS GPU + Whisper NPU + Kokoro CPU co-residency benchmark (`min avail RAM=6,689.4 MB`). Live cold/warm Whisper NPU startup with the unified launcher was not re-measured in V3-C because OVMS is stopped and no physical microphone session was executed. Sustained zero CPU is **not** claimed from a short sampling interval.

## 2. Impact-Selected Backend Regression Results (`AGENTS.md` §5)

Initial run (`61.32s`): **`81 passed, 1 failed`** — the single failure was `tests/ui/test_v3b_annotations_and_lifecycle.py::test_coordinate_transform_and_annotation_freshness_provenance`, which passed `scroll_y=120` without `source_space=CoordinateSpace.DOCUMENT_CSS` after the V3-C bugfix made `VIEWPORT_CSS` never subtract scroll offsets. Updated that test call explicitly to `CoordinateSpace.DOCUMENT_CSS` and re-ran `tests/ui/`: **`19 passed in 6.70s`**.

| Test File | Tests | Result |
|---|---:|---|
| `tests/architecture/test_architecture_rules.py` | 18 | PASS (initial run) |
| `tests/perception/test_v2_closure_postconditions.py` | 2 | PASS (initial run) |
| `tests/perception/test_v2a_integrated_app.py` | 4 | PASS (initial run) |
| `tests/safety/test_safety_concurrency_and_execution_gates.py` | 10 | PASS (initial run) |
| `tests/safety/test_safety_contracts_and_killswitch.py` | 7 | PASS (initial run) |
| `tests/safety/test_windows_input_arbiter_and_security.py` | 6 | PASS (initial run) |
| `tests/services/test_voice_session.py` | 16 | PASS (initial run) |
| `tests/ui/test_floating_dock.py` | 5 | PASS (`tests/ui/` rerun) |
| `tests/ui/test_permission_centre.py` | 4 | PASS (`tests/ui/` rerun) |
| `tests/ui/test_v3b_annotations_and_lifecycle.py` | 4 | PASS (`tests/ui/` rerun after `DOCUMENT_CSS` fix) |
| `tests/ui/test_v3c_launcher_tray_and_integration.py` | 6 | PASS (`tests/ui/` rerun) |
| **Total** | **82** | **82 passing across initial run + targeted `tests/ui/` rerun** |

## 3. React Frontend Test & Production Build

| Check | Result | Timing |
|---|---|---|
| `BrowserInteractionCard.test.tsx` (Vitest v5.1.0) | **1 passed, 2 tests passed** | `3.09s` (`34ms` tests) |
| `tsc && vite build` (Vite v6.4.5) | **PASS** (1,623 modules transformed) | `2.91s` |

## 4. Unexecuted Suites & Feature Flags

- Full `T5` regression (`pytest tests/`, historical `1,944 passed` baseline) was **not** run per `AGENTS.md` §5.
- `SAM_VISUAL_ESCALATION_ENABLED=0` (default `False`).
- Cloud vision remains disabled (`SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`).
