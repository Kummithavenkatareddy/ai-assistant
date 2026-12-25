# Phase P0-B — P0-C and P1 Readiness Plan

**Phase:** P0-B -> Owner Gate -> P0-C / P1  

## 1. Completed P0-B Prerequisites for Upcoming Phases

| Phase | Dependency Delivered in P0-B | Integration Hook Ready |
|---|---|---|
| **P0-C** (Input Arbitration & Emergency Stop) | `PerceptionService.revoke_consent()` & `stop()`, worker fast-wake condition (`_wake_cond`), isolated `MssCaptureBackend` cleanup, `FrameRing.shutdown()` immediate waiter cancellation | Emergency stop (`Esc x 2` in P0-C) can call `runtime.perception_service.revoke_consent(reason="emergency_stop")` synchronously to purge volatile frames & wake blocked waiters in `< 5 ms`. |
| **P1** (Playwright Native ARIA References) | `PerceptionService.wait_for_observation(after_capture_start_monotonic=...)`, bounded `CaptureGeometry` (`origin_x`, `origin_y`, `dpi_scale`, `scale_factor_x/y`), `FrameAccessRequest` monotonic fencing | Browser ARIA-snapshot visual fallbacks and bounding-box verification can align viewport boxes cleanly against scaled/physical `CaptureGeometry` or request post-action visual confirmation without continuous VLM calls. |
| **P2** (Shared Semantic Environment State) | Immutable contracts in `contracts/perception.py`, `DesktopContextManager.subscribe/unsubscribe`, coalesced `PERCEPTION_*` `SystemEventType` events, `TelemetryCollector` metric scrubbing | P2 `EnvironmentSnapshot` can compose `FrameMetadata` cleanly without mutating or re-implementing capture, ring, or privacy layers. |

## 2. Explicit Scope Boundaries Maintained in P0-B (Deferred Cleanly)

Per P0-B §20, none of the following out-of-scope features were introduced:
- No Windows low-level `WH_KEYBOARD_LL` / `WH_MOUSE_LL` hooks or `Esc x 2` emergency stop (`P0-C`).
- No autonomous desktop click/type/hotkey tools (`P3`).
- No production Playwright `aria-ref` migration (`P1`).
- No automatic perception-triggered task replanning or full P2 `EnvironmentSnapshot`.
- No OCR dependencies, extra model downloads, MCP changes, or fifth LLM agent.

## 3. Recommended P0-C Entry Gate

1. Keep `SAM_ENABLE_CONTINUOUS_PERCEPTION=0` as the repository default; enable explicitly via `.env` / diagnostic API during controlled validation sessions.
2. Wire `P0-C` emergency stop handler directly to `PerceptionService.revoke_consent()` alongside `Orchestrator` / `DeterministicScheduler` cancellation.
3. Add explicit frontend indicator binding to `GET /api/perception/status` and coalesced `PERCEPTION_*` EventBus frames when user-facing UI controls are introduced.
