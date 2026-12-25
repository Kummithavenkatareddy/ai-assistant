# Phase P0-B Perception Benchmark Instrumentation Corrections

Per §18 governance, all six instrumentation discrepancies identified in Phase P0-B benchmarking were resolved cleanly in `perception/service.py` and `scratch/run_p0b_perception_benchmark.py` without erasing historical Phase P0-B CSV artifacts (`docs/audits/phase_p0b/06_PERCEPTION_PERFORMANCE_BENCHMARK.csv` remains intact).

## 1. Six Corrected Discrepancies

1. **`capture_attempts` vs. `successful_captures` Snapshot Consistency:**
   - **Prior Issue:** `PerceptionService` incremented `capture_attempts` before `backend.grab(...)` and `successful_captures` after, causing boundary-straddling snapshots in `occasional_local_vlm` to record `464` attempts vs `465` successes.
   - **Correction (`perception/service.py`):** Added `"failed_captures"` metric and updated `capture_attempts`, `successful_captures`/`failed_captures`, `capture_latency_ms_total`, and `capture_latency_samples` atomically inside one `with self._lock:` block after `grab()` completes. Every scenario in `06_PERCEPTION_PERFORMANCE_BENCHMARK_CORRECTED.csv` satisfies `capture_attempts == successful_captures + failed_captures` (`attempts_consistent = True`).
2. **Coalesced Duplicate Unchanged `PRIVACY_BLOCKED` / `CAPTURE_UNAVAILABLE` Event Emissions:**
   - **Prior Issue:** Continuous blocked state emitted `~3.8` events/sec (`0.25s` coalesce interval).
   - **Correction (`perception/service.py`):** Added `_last_blocked_signature = (state, reason, detail)` tracking. State transitions emit immediately (`force=True`), while identical persistent blocked ticks are throttled to `>= 5.0s`. In `sensitive_window_exclusion`, EventBus rate dropped from `3.828/sec` to `0.572/sec`.
3. **Elimination of Stale `last_*` Latency Carry-Over:**
   - **Prior Issue:** Disabled/paused intervals sampled stale `last_capture_latency_ms` / `last_change_gate_latency_ms`.
   - **Correction (`scratch/run_p0b_perception_benchmark.py`):** Computed mean and P95 strictly from delta counters (`capture_latency_samples` / `capture_latency_ms_total` and `change_gate_samples` / `change_gate_latency_ms_total`); emitted `"unavailable"` when delta sample count is `0`.
4. **Matched Idle-GUI CPU Baseline (`idle_gui_matched`):**
   - **Prior Issue:** Baseline CPU did not include matching Tkinter window + `0.25s` `psutil` polling overhead.
   - **Correction:** Added `idle_gui_matched` scenario with `cpu_delta_vs_matched_idle_pct` computed against that matched fixture.
5. **Active Observation Duration vs. Total Elapsed Scenario Duration:**
   - **Correction:** Added separate `elapsed_duration_sec` and `active_observation_sec` columns so pause/resume windows report achieved FPS over active capture time (`5.803 FPS` over `2.76s` active out of `10.14s` elapsed in `pause_resume_cycles`).
6. **In-Interval Sensitive Retention Measurement:**
   - **Correction:** Added `sensitive_interval_retained_max`, sampling `ring_retained_frames` inside active sensitive-window blocks (measured `0` across all scenarios).

## 2. Corrected Supplemental Benchmark Summary (`docs/audits/phase_p0b/06_PERCEPTION_PERFORMANCE_BENCHMARK_CORRECTED.csv`)

Executed with `SAM_P0B_BENCH_SCALE=0.18` (total active run `70.09s`; OVMS server stopped -> `model_requests=0`):

| Scenario | Elapsed (s) | Active (s) | Attempts / Success / Fail | Consistent | Mean Grab (ms) | Mean Gate (ms) | Dup Supp (ex-HB) | EventBus (/s) | Sensitive Retained Max |
| :--- | ---: | ---: | :---: | :---: | :---: | :---: | ---: | ---: | ---: |
| `idle_gui_matched` | 8.16 | 7.91 | `0 / 0 / 0` | `True` | `unavailable` | `unavailable` | 0.0% | 0.000 | 0 |
| `static_desktop_window` | 10.17 | 9.92 | `40 / 40 / 0` | `True` | `17.234` | `0.611` | 97.22% | 0.098 | 0 |
| `dynamic_desktop_window` | 10.17 | 9.92 | `39 / 39 / 0` | `True` | `18.494` | `0.598` | 83.78% | 0.590 | 0 |
| `browser_activity` | 10.23 | 9.98 | `39 / 39 / 0` | `True` | `19.631` | `0.986` | 86.84% | 0.489 | 0 |
| `occasional_local_vlm` | 8.98 | 8.73 | `35 / 35 / 0` | `True` | `17.283` | `0.579` | 96.77% | 0.111 | 0 |
| `pause_resume_cycles` | 10.14 | 2.76 | `16 / 16 / 0` | `True` | `17.000` | `0.557` | 100.0% | 0.394 | 0 |
| `sensitive_window_exclusion` | 12.24 | 11.99 | `25 / 25 / 0` | `True` | `14.247` | `0.561` | 86.96% | 0.572 | 0 |
| `post_stop_recovery` | 2.00 | 0.00 | `0 / 0 / 0` | `True` | `unavailable` | `unavailable` | 0.0% | 0.000 | 0 |
