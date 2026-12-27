# Phase V2 Closure — Authorized Visual Observation, Canonical Voice Task & Session Resources

## 1. Real Interactive Win32 `PerceptionService` Consent (`summary_closure.json`)
In Phase V2-A (`task-504`), headless Chrome had no matching Win32 HWND, so the fail-closed consent gate blocked all screenshots (`vlm_calls=0`). In Phase V2 Closure (`task-602`), a **visible headed Chrome window** (`TransitHub Journeys`) ran on the unlocked interactive desktop (`desktop_locked_or_secure=False`):

- **Runtime ID:** `rt_80b709bee8` (`build_runtime()`, `boot_ms=2,990.6 ms`)
- **Headed Chrome HWND:** `2099546` (`rect=[80, 60, 1296, 788]`)
- **Real `PerceptionService.start_observation()` consent:**
  - `active`: **`True`** (`CaptureFailureReason.NONE`)
  - `state`: **`OBSERVING`**
  - `has_consent`: **`True`** (`consent_id="v2_closure_localhost"`, `consent_generation=1`, `scope=WINDOW`)
  - `cloud_vision_allowed`: **`False`**
  - **Zero fake consent objects used.**
- **Live VLM invocations through authorized pre-capture gate (`COMPLETE_APPLICATION_TASK_RESULTS.csv`):**
  - `W1_TRAVEL_COOKIE`: `vlm_calls=1` (`vsc_a10754da95`, `ov=cookie`, `geom=TARGET_OBSTRUCTED`, `7 actions`, **`goal_fulfilled=True, verified_milestone=True`**)
  - `W2_ACCOMMODATION`: `vlm_calls=1` (`6 actions`, real VLM call authorized)
- **Live consent revocation check:**
  - After `rt.perception_service.revoke_consent()`, `validate_browser_screenshot_permission()` immediately returned **`PRIVACY_BLOCKED:PERCEPTION_CONSENT_INACTIVE`** (`revocation_blocked=True`).

## 2. Automated-Audio Canonical Voice Pipeline (`req_79efe7d2`)
- **Whisper Large-v3 Intel NPU persistent cache:** **`cache_status=HIT`**, **`load_sec=7.04 s`** (vs `212.2 s` cold `MISS` — **`30.1×` faster** than initial compile!).
- **Canonical submission:** `rt.pipeline.submit("voice", "Search buses from Hyderabad to Bengaluru on December 28.", ...)` → `req_79efe7d2`.
- **Actual execution progress (waited 25.16 s instead of shutting down at 0.5 s):**
  - Reached **`BrowserTaskManager` Step 4** using live **`LOCAL_1 Qwen3-VL-4B-Instruct`** (`3,269.6 ms`, `decision=ACT action=click target=obs_4_e1 conf=0.95`).
  - Honest outcome: `NoUsableCDPSessionError` triggered at step 4 teardown when the 25.16 s poll expired and `shutdown_runtime(rt)` released the transient Chrome session — **NOT** counted as a completed user task!
- **Physical microphone status:** Automated audio only; physical owner microphone testing remains pending.

## 3. Normal-Session Memory & Process Audit (`summary_closure.json`)

| Checkpoint | `chrome` procs (RSS) | `ovms` procs (RSS) | `python` procs | SAM RSS | Available System RAM |
|---|---|---|---|---|---|
| After `build_runtime()` | 15 (`1,748.1 MB`) | 1 (`3,378.7 MB`) | 3 | `390.6 MB` | **`15,590.3 MB`** |
| After Whisper + Chrome + Workflows | 23 (`2,293.2 MB`) | 1 (`5,853.0 MB`) | 3 | `3,414.3 MB` | **`9,852.1 MB`** |
| After OVMS shutdown | — | 0 | — | — | **`19,684.0 MB`** (`+5,923.1 MB` freed) |

- Note: In this run (without loading Kokoro concurrently inside the same process), available RAM stayed at **`9.6 GB`**. When Kokoro CPU + full `AppRuntime` + Whisper NPU + OVMS GPU + Chrome are all loaded simultaneously on 32 GB (Phase V2-A `task-504`), available RAM dropped to ~`3.1 GB`, confirming Kokoro/Whisper co-residency is the primary RAM driver on 32 GB hosts.
