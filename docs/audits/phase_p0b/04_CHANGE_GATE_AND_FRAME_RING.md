# Phase P0-B — ChangeGate and FrameRing Behavior Analysis

**Phase:** P0-B (`Continuous Local Visual Perception Foundation`)  
**Modules:** [perception/gate.py](file:///c:/Users/kvred/projects/ai-assistant/perception/gate.py), [perception/ring.py](file:///c:/Users/kvred/projects/ai-assistant/perception/ring.py)  

## 1. ChangeGate Design & Empirical Behavior

`ChangeGate` downscales permitted RGB frames (`max_image_edge=1280` bilinear) and evaluates `96x60` grayscale (`"L"`) thumbnails (`mean_abs_diff` on `0..255` scale, default threshold `1.5`, heartbeat `2.0s`, diff pixel delta `12` for bounding box `diff_box` and `diff_fraction`).

### Measured Suppression & Latency (15.5-Minute Benchmark + Unlocked S5–S7)
| Scenario | Capture Mean / P95 (ms) | ChangeGate Mean / P95 (ms) | Duplicate Suppression (Excl. Heartbeats) | Total Frame Reduction (Incl. Heartbeats) | Meaningful Changes | Peak Ring Bytes |
|---|---|---|---|---|---|---|
| `static_desktop_window` (240.14s) | 24.64 / 36.62 | 1.47 / 2.48 | **99.88%** (808 / 809) | **87.45%** (808 / 924) | 1 | 146,752 |
| `dynamic_desktop_window` (240.17s) | 22.23 / 34.25 | 1.04 / 2.17 | **84.66%** | **79.52%** | 133 | 152,289 |
| `browser_activity` (180.14s, Chrome) | 20.96 / 29.03 | 1.13 / 1.57 | **99.18%** | **87.23%** | 5 | 418,957 |
| `occasional_local_vlm` (120.25s, OVMS active) | 16.63 / 24.80 | 0.50 / 0.55 | **99.51%** (406 / 408) | **87.31%** (406 / 465) | 1 | 146,752 |

*Reporting note:* Both exclusion metrics are reported explicitly so periodic `2.0s` heartbeat retention (`115` frames over 240s idle) is never hidden or misstated.

## 2. Documented ChangeGate Limitations (Verified via Unit Tests)

Verified in [tests/perception/test_perception_privacy_and_gate.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_perception_privacy_and_gate.py):
- **Small controls / checkboxes:** A `16x16` pixel white toggle inside a `960x600` window (`0.044%` area) produced `mean_abs_diff < 1.5`, below the full-frame default threshold.
- **Iso-luminance color swaps:** Transitioning a solid `RGB(150, 0, 0)` region to iso-luminant `RGB(0, 77, 0)` (`Y ≈ 45`) stays below `1.5` luma delta.
- **Transient animations vs blinking cursors:** A thin `2x18` cursor blink stays safely suppressed (`< 1.5`), whereas large layout shifts, banner transitions, scrolling (`320 px` Chrome scroll), and modal overlays exceed `1.5` cleanly.
- **Semantic non-equivalence:** Unchanged pixels **never** establish DOM/accessibility actionability (Playwright ARIA snapshots in P1 own semantic target identity).

## 3. FrameRing Guarantees & Monotonic Timing

`FrameRing` (`max_frames=8`, `max_bytes=36,700,160` bytes / `35 MiB`, `max_age_sec=10.0`):
1. **Oversized & non-public rejection:** Rejects frames exceeding `max_bytes` (`OVERSIZED_FRAME`) or `privacy_class != PUBLIC` (`PRIVACY_BLOCKED`) before mutating ring state.
2. **FIFO count & byte-budget eviction:** Evicts oldest retained entries deterministically before appending when `len == max_frames` or `_total_bytes + len > max_bytes`.
3. **Strict post-action monotonic fence (`capture_start_monotonic`):** `latest()` and `wait_for_frame()` filter against `meta.capture_start_monotonic > require_captured_after_monotonic`. Verified via unit test: a frame whose grab started *before* an action timestamp (`100.0`) and finished *after* (`101.0`) is rejected for `require_captured_after_monotonic=100.5`.
4. **Separate duplicate-check clock:** `note_duplicate_check()` advances `last_duplicate_check_monotonic` and `last_permitted_monotonic` without overwriting `capture_start_monotonic` or `capture_finish_monotonic`.
5. **Generation invalidation & waiter wakeup:** `invalidate_generation()` / `purge()` / `shutdown()` immediately clear frame references, bump `_generation`, and wake sleeping `wait_for_frame()` callers with `STALE_GENERATION` or `DISABLED`.
