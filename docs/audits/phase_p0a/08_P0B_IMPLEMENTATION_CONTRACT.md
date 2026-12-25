# 08 — Phase P0-B Implementation Contract (Continuous Perception Architecture)

**Phase:** `P0-A -> P0-B` Handoff Blueprint (Documentation Only — Deferred to P0-B)  
**Target Pattern:** Independent Shared `PerceptionService` (`perception/`) with Local-First Adaptive `ChangeGate` + `FrameRing` + Deterministic Privacy Filtering

---

## 1. Runtime Composition & Ownership Boundaries

1. **Composition Root (`bootstrap/composition.py`):**
   - `AppRuntime` owns optional `perception_service: Optional[PerceptionService] = None`.
   - `build_runtime(isolated=...)` instantiates `PerceptionService` **only when** `SAM_ENABLE_CONTINUOUS_PERCEPTION=1` (or defaults to `paused=True` until explicitly authorized by user session/policy — matching §2 owner directive). Isolated test runtimes build independent or disabled perception services (`never` sharing global captures across test runtimes).
2. **Startup / Shutdown Lifecycle (`bootstrap/lifecycle.py`):**
   - `startup()` leaves continuous capture paused at boot until active task/user authorization enables it; background heartbeats never fire during crash recovery sweeps (`STARTUP_RESTORE`).
   - `shutdown()` calls `runtime.perception_service.stop()` cleanly, clears `FrameRing` buffers in RAM, releases `mss`/Win32 GDI handles, and unregisters `EventBus` (`events/bus.py`) subscriptions via `owner_id`.
3. **Existing Component Responsibility Split:**
   - **`services/screen_capture_service.py` (`ScreenCaptureService`)**: Currently uses `PIL.ImageGrab.grab(...)`. Retain for compatibility/one-off region grabs; P0-B introduces `mss` (`MIT`) backend implementing `ICaptureBackend` for thread-safe low-overhead continuous grabs (`~10–25 ms`).
   - **`core/desktop_context_manager.py` (`DesktopContextManager`)**: Polls active window HWND/title/browser/VSCode/system telemetry every `1000 ms` (`L211+`) with plugin callbacks. Remains a lightweight metadata/focus producer feeding `PerceptionService` (stopping duplicate cache invalidation loops directly inside VisionManager).
   - **`core/vision_manager.py` (`VisionManager`)**: Remains the on-demand **Tier 4 local-first VLM scene analyzer** (invoked ONLY explicitly or on escalated visual fallback, never polling pixels continuously). Reuses cached/latest permitted `FrameRing` frame when authorized instead of redundantly grabbing if fresh & `PUBLIC`.
   - **`events/bus.py` (`EventBus`)**: Emits metadata-only `PERCEPTION_CHANGE_DETECTED`, `PERCEPTION_PRIVACY_PAUSED`, `PERCEPTION_WINDOW_SWITCHED` topics (never raw images/pixels on EventBus).
   - **`capabilities/browser/drivers/windows_cursor_overlay.py` & `execution/visualization/controller.py`**: Before P0-B continuous desktop capture goes live, apply `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`) on the Win32 layered overlay HWND (defer actual code edit to P0-B per scope rules) so continuous screen frames remain clean of SAM's own cursor overlay. Keep `ExecutionVisualizationController` strictly passive (`maxsize=32`, coalescing) and `is_coordinate_backed=False` for programmatic API tools.

---

## 2. Neutral Contracts & Module Interfaces (`contracts/perception.py` -> `perception/`)

All interfaces under `contracts/perception.py` MUST obey `AGENTS.md` §3.5 Contract Layer Purity (stdlib + typing only; zero `execution/`, `security/`, `providers/`, `core/` imports):

### 2.1 Privacy Classification & Metadata (`contracts/perception.py`)
- `PrivacyClassification(str, Enum)`: `"PUBLIC"`, `"SENSITIVE_APP"`, `"CREDENTIAL_FIELD"`, `"UNKNOWN_FAIL_CLOSED"`, `"EXCLUDED"`
- `FrameMetadata` (frozen dataclass):
  - `frame_seq: int`, `runtime_id: str`, `epoch: int`
  - `captured_monotonic: float` (clock read **before** frame encoding for dual-clock ordering)
  - `verified_monotonic: float` (updated when `ChangeGate` confirms static screen)
  - `active_app: str`, `active_pid: int`, `window_hwnd: int`, `window_title_redacted: str`
  - `width: int`, `height: int`, `dpi_scale: float`, `diff_fraction: float`, `diff_box: Optional[Tuple[int, int, int, int]]`
  - `privacy_class: PrivacyClassification`

### 2.2 Core Interfaces (`perception/` package)
1. **`CaptureBackend` (`perception/capture.py`):**
   - `grab_primary() -> CapturedRawFrame` (using `mss` per-thread context; zero disk writes)
   - `grab_window(hwnd: int) -> Optional[CapturedRawFrame]`
   - `close() -> None`
2. **`ObservationPrivacyPolicy` (`perception/privacy.py`):**
   - `classify_context(app_name: str, window_title: str, browser_url: Optional[str]) -> Tuple[PrivacyClassification, str]`
   - **Mandatory Invariant:** Privacy validation occurs **before** retaining pixels in `FrameRing` (if `!= PUBLIC`, frame bytes are discarded immediately — never stored in `FrameRing`!) **and again** before any external/VLM disclosure. Default unknown app/title classification MUST map to `UNKNOWN_FAIL_CLOSED` (`no cloud escalation`).
3. **`ChangeGate` (`perception/gate.py`):**
   - `evaluate(frame: CapturedRawFrame) -> ChangeDecision(changed: bool, diff_fraction: float, diff_box: Optional[Tuple[int, int, int, int]], mean_luma_delta: float)`
   - **Mandatory Invariant:** Change detection (`96x60` grayscale downsample luma diff) is **strictly an optimization/trigger signal, NOT proof of unchanged semantic target identity**. Unrelated pixel deltas (e.g., cursor blink, ad animation, clock update) MUST NOT blindly invalidate an unaffected DOM `obs_id` or `aria-ref`; semantic invalidation relies on scoped revisions `(runtime_gen, task_id, hwnd, tab_id, frame_chain, obs_id, snapshot_epoch)`.
4. **`FrameRing` (`perception/ring.py`):**
   - Thread-safe bounded RAM ring buffer (`collections.deque(maxlen=8)`).
   - `push_if_permitted(frame, meta: FrameMetadata) -> Optional[int]`
   - `latest(max_age_sec: float = 4.0) -> Optional[Tuple[bytes, FrameMetadata]]`
   - `wait_change_after(dispatched_monotonic: float, timeout_sec: float) -> Optional[FrameMetadata]` (never satisfied by frames captured *before* `dispatched_monotonic`!)
   - `purge() -> None` (called immediately when `SENSITIVE_APP` / `EXCLUDED` transition occurs or capture pauses)
5. **`PerceptionService` (`perception/service.py`):**
   - Thread-owned adaptive loop (`4 Hz` = `250 ms` during active UI task, `0.5 Hz` = `2000 ms` idle/background, paused on privacy exclusion or inactive flag).
   - `start()`, `pause()`, `resume()`, `stop()`, `get_latest_metadata() -> Optional[FrameMetadata]`, `get_snapshot(...) -> EnvironmentSnapshot` (deeply immutable frozen dataclasses/tuples).
   - Never spawns LLM calls directly; emits `EventBus` notifications cleanly on significant state transitions.

---

## 3. Threading, Performance & Security Acceptance Requirements for P0-B

- **Zero Constant Inference:** `Qwen3-VL-4B-Instruct` on OVMS GPU is NEVER called on idle ticks or routine `ChangeGate` heartbeats.
- **CPU / RAM Budget:** Continuous `4 Hz` local capture + `96x60` `ChangeGate` CPU overhead `< 5%` on Intel Core Ultra 7 258V; `FrameRing(maxlen=8)` RAM bounded `< 35 MB` in-memory, `0 bytes` on disk.
- **Architectural Rule Compliance:** `perception/` imports `contracts/` + stdlib/`mss`/`PIL`/`numpy`; `capabilities/` consume read-only `EnvironmentSnapshot` without circular imports; verified via `tests/architecture/test_architecture_rules.py` and `tests/providers/test_contract_integrity.py`.
- **Feature Flag Rollback:** `SAM_ENABLE_CONTINUOUS_PERCEPTION=0` disables background capture completely.
