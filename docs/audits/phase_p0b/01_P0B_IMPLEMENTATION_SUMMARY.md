# Phase P0-B — Continuous Local Visual Perception Implementation Summary

**Phase:** P0-B (`Continuous Local Visual Perception Foundation`)  
**Repository:** `c:\Users\kvred\projects\ai-assistant`  
**Branch / Commit Baseline:** `automation/browser` (`fc3ad1916176f6bbadcd81349e77446cf91909e0` + Phase P0-A/P0-B local work)  

## 1. Executive Summary

Phase P0-B delivers SAM's shared, runtime-owned, local-first, read-only continuous visual perception infrastructure without adding a fifth agent, bypassing existing security/verification gates, loading duplicate model weights in-process, or auto-invoking an LLM/VLM on capture ticks or heartbeats.

Continuous perception remains **disabled by default** (`SAM_ENABLE_CONTINUOUS_PERCEPTION=0`). Even when enabled, `PerceptionService` starts passive (`PAUSED`) with no stored consent, captures only after explicit `ObservationConsent` and `CaptureScope`, keeps volatile compressed frames in RAM (`FrameRing`, `8` frames / `36,700,160` bytes cap), scrubs raw bytes and titles from EventBus/telemetry, excludes the SAM virtual cursor overlay via `WDA_EXCLUDEFROMCAPTURE`, and serves explicit on-demand local visual queries through `VisionManager` -> `providers/llm/gateway.py` against Profile B (`Qwen3-VL-4B-Instruct` INT4 on `http://127.0.0.1:8101/v1`).

## 2. Implemented Files & Responsibilities

### New Production & Contract Modules
| Path | Purpose |
|---|---|
| [contracts/perception.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/perception.py) | Runtime-neutral immutable dataclasses (`CaptureScope`, `ObservationConsent`, `CaptureGeometry`, `ChangeDetectionResult`, `FrameMetadata`, `FrameAcquisitionResult`, `FrameAccessRequest`, `PermittedObservation`), enums, `hash_title_identifier()`, `redact_title_summary()`. |
| [perception/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/perception/__init__.py) | Public exports for the runtime-owned perception package. |
| [perception/privacy.py](file:///c:/Users/kvred/projects/ai-assistant/perception/privacy.py) | Seven-layer `ObservationPrivacyPolicy`, `WindowSurfaceInfo`, `is_win32_screen_locked_or_secure_desktop()`, TOCTOU post-grab validation, unknown fail-closed, and model egress gate. |
| [perception/gate.py](file:///c:/Users/kvred/projects/ai-assistant/perception/gate.py) | MIT Freefall-adapted `ChangeGate`, `fit_size()`, `downscale()`, `encode_jpeg()`, `make_luma_thumbnail()`. |
| [perception/ring.py](file:///c:/Users/kvred/projects/ai-assistant/perception/ring.py) | Thread-safe bounded RAM-only `FrameRing` with dual-clock monotonic `capture_start_monotonic` fencing and generation invalidation. |
| [perception/capture.py](file:///c:/Users/kvred/projects/ai-assistant/perception/capture.py) | `CaptureBackend` ABC, thread-safe `MssCaptureBackend` (`mss==10.2.0` + isolated Win32 `PrintWindow(PW_RENDERFULLCONTENT)`), `ScreenCaptureServiceCompatibilityBackend`, Win32 HWND/DPI helpers. |
| [perception/service.py](file:///c:/Users/kvred/projects/ai-assistant/perception/service.py) | Runtime-owned `PerceptionService`, single bounded coalesced capture worker, adaptive FPS (`4.0` active / `0.5` low-activity / `0` paused), coalesced EventBus metadata & telemetry metrics, singleton accessors. |

### Targeted Integration Updates
| Path | Change |
|---|---|
| [contracts/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/__init__.py) | Re-export `contracts.perception` symbols. |
| [config/settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py#L897-L959) | Added `is_continuous_perception_enabled()`, `is_perception_cloud_vision_allowed()`, `get_perception_config()`. |
| [.env.example](file:///c:/Users/kvred/projects/ai-assistant/.env.example) | Documented `SAM_ENABLE_CONTINUOUS_PERCEPTION=0`, `SAM_PERCEPTION_*` configuration defaults. |
| [requirements.txt](file:///c:/Users/kvred/projects/ai-assistant/requirements.txt) | Added lightweight `mss>=10.0.0` (`mss==10.2.0` installed). |
| [bootstrap/composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py#L44-L450) | Owned `perception_service` field on `AppRuntime`, isolated per-runtime construction, non-isolated singleton + `DesktopContextManager` subscription wiring, rollback cleanup. |
| [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py#L110-L215) | Ordered shutdown of `rt.perception_service`, `DesktopContextManager` unsubscription, and `reset_perception_service()`. |
| [core/desktop_context_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/desktop_context_manager.py#L258-L270) | Added `unsubscribe(callback)` for clean lifecycle teardown. |
| [core/vision_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/vision_manager.py#L488-L660) | Added explicit on-demand read-only `analyze_recent_observation()` consuming permitted frames from `PerceptionService` with local-first enforcement and late-result discard. |
| [capabilities/browser/drivers/windows_cursor_overlay.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/windows_cursor_overlay.py#L353-L411) | Added `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)`, `set_capture_suppression()`, capture exclusion telemetry, and x64 `GetModuleHandleW`/`RegisterClassExW`/`CreateWindowExW` `ctypes` typing fix. |
| [core/system_events/event_types.py](file:///c:/Users/kvred/projects/ai-assistant/core/system_events/event_types.py#L115-L123) | Added 8 sanitized `PERCEPTION_*` metadata event types. |
| [events/telemetry.py](file:///c:/Users/kvred/projects/ai-assistant/events/telemetry.py#L25-L38) | Extended `_SENSITIVE_KEYS` to scrub image bytes and raw titles/URLs cleanly. |
| [server/schemas.py](file:///c:/Users/kvred/projects/ai-assistant/server/schemas.py#L292-L318) | Added `PerceptionStartRequest`, `PerceptionActionResponse`, `PerceptionStatusResponse`. |
| [server/router.py](file:///c:/Users/kvred/projects/ai-assistant/server/router.py#L1189-L1308) | Added token-gated diagnostic `/api/perception/{status,start,pause,revoke,stop}` routes. |
| [scripts/select_tests.py](file:///c:/Users/kvred/projects/ai-assistant/scripts/select_tests.py) & [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) | Added `perception` subsystem mapping and strict architecture boundary test `test_dependency_direction_perception_boundaries`. |

### New P0-B Tests & Benchmark Artifacts
- [tests/perception/test_perception_contracts_and_ring.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_perception_contracts_and_ring.py)
- [tests/perception/test_perception_privacy_and_gate.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_perception_privacy_and_gate.py)
- [tests/perception/test_perception_service_and_vision.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_perception_service_and_vision.py)
- [tests/perception/test_perception_windows_integration.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_perception_windows_integration.py)
- [docs/audits/phase_p0b/06_PERCEPTION_PERFORMANCE_BENCHMARK.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase_p0b/06_PERCEPTION_PERFORMANCE_BENCHMARK.csv) (and unlocked S5–S7 extension CSV)

## 3. Provenance of Adapted MIT Freefall Algorithms

Adapted only the `ChangeGate` and `FrameRing` algorithmic patterns from `c:\Users\kvred\projects\freefall` (MIT License):
- `freefall/LICENSE` SHA-256: `88609E5AF51D7179633B2F967375596B4D99DC9F3C58D713D3BE57B23BA9D9AD`
- `freefall/src/freefall/capture/gate.py` SHA-256: `057FBC9F99469EFE1AC14C349EABDE883B9A77C0711C439BCCD9EF91E1C3C515`
- `freefall/src/freefall/capture/ring.py` SHA-256: `6AA90F25B9C086780B71CD7747BFDB5635BDFC514B11826F3281DB911E7649B4`
