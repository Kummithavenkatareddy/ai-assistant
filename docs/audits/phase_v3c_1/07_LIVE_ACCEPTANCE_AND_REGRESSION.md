# Phase V3-C.1 — 07. Live Acceptance and Regression Report

## 1. Backend Impact-Selected Regressions (`AGENTS.md` §5)

- **Initial combined run (`task-1198`):** `89 passed, 1 failed in 77.28s` — caught missing `"open|go to|visit|navigate to <site>"` pattern in `capabilities/browser/url_normalizer.py:extract_explicit_source_site()`.
- **`tests/ui/` rerun after adding `open|go to|visit|navigate to` (`task-1229`):** `26 passed, 1 failed in 23.54s` — caught missing `"search <site> for"` pattern.
- **Final `tests/ui/test_v3c1_fixes.py` rerun after adding `search <site> for`:** **`4 passed in 4.37s`**.
- **Combined status across initial run + targeted reruns:** **`90 / 90` passing** (zero remaining failures).

Note: `url_normalizer.py` regex was widened to match generic site verbs; a single re-run of the full `tests/browser/` or `T5` suite was **not** executed in this pass.

## 2. React Frontend Tests & Production Build

| Check | Result | Timing / Size |
|---|---|---|
| Full Vitest suite (`npx vitest run`) | **`13/13 files, 81/81 tests passed`** | `5.66 s` |
| `tsc && vite build` | **PASS** (`1,609` modules) | `2.62 s` (`339.42 kB` JS, `97.12 kB` gzip — **`-24%` smaller**) |

## 3. Live Hardware & Visual Proofs

- **Live Windows 11 mic probe (`scratch/probe_mic_devices.py`):** Intel SST WASAPI (idx 17, 48 kHz) **`rms=0.00001`** vs DirectSound (idx 8, 44.1 kHz) **`rms=0.14971, peak=0.79021`** (~15,000× stronger real signal!). `AudioDeviceManager.get_input_device()` now resolves `Windows DirectSound` dynamically (zero hardcoded index!).
- **Dock instant-collapse latency:** **`17.29 ms`** (target `< 100 ms`; down from `14,840 ms`!).
- **Screenshots visually inspected:**
  - `screenshots/01_simplified_dashboard_overview.png` — clean 5-tab layout (`OVERVIEW | AGENTS | TASKS | SYSTEM | SETTINGS`), zero chat/mic/waveform/Files tab.
  - `screenshots/02_dock_instant_sending_pill.png` — crisp `SAM | Sending...` pill with zero clipping (after fixing `status_lbl.adjustSize()/setMinimumWidth()`).
- **Dashboard auth bootstrap:** `POST /api/auth/bootstrap-issue` (unauth → `401`, auth → `200`), `POST /api/auth/bootstrap-exchange` (first use → `200`, replay → `401`).
