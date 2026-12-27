# Phase V3-A — Floating Dock Architecture & Implementation

## 1. Design Goals & Architectural Placement
The SAM Floating Desktop Dock is a lightweight, **Skydive-inspired native Windows `PySide6` (`6.11.2`) client** operating as a thin interface to SAM's **single** existing backend runtime (`AppRuntime`, FastAPI REST API, and WebSocket `/ws`).

- **Zero new agents, orchestrators, inference servers, Electron shells, or capture loops.**
- **Existing React dashboard remains intact** for detailed task history, approvals, permissions, models, and diagnostics.
- **UI matches owner reference mockups:** dark anti-aliased rounded pill (`_RoundedPillFrame`, `radius=26px`), 6-dot drag grip (`⋮⋮`), animated state-colored circular `S` orb / glyph, `SAM | <Status>` label, 5-bar RMS waveform, monochrome vector controls (mic, keyboard/text, stop, open dashboard), expandable multiline text input, and optional contextual status/handoff card.

## 2. Files Added / Updated
| File | Role |
|---|---|
| [contracts/dock.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/dock.py) | Pure stdlib+typing contracts: 16-state `DockState` enum, `DockPreferences`, `DockStatusSnapshot`, `MonitorWorkArea`, `AnnotationRegionBoundary` (V3-B stub), `sanitize_dock_status_text()`, `map_runtime_events_to_dock_state()`, multi-monitor/DPI/negative-coord geometry math, `ClientMessageDeduplicator`. |
| [ui/floating_dock.py](file:///c:/Users/kvred/projects/ai-assistant/ui/floating_dock.py) | Native Windows `PySide6` dock (`FloatingDockWindow`), Win32 `WDA_EXCLUDEFROMCAPTURE` & `WS_EX_NOACTIVATE` helpers, `DockBackendClient` (WebSocket + REST reconnect client). |
| [server/router.py](file:///c:/Users/kvred/projects/ai-assistant/server/router.py) | `GET/POST /api/dock/preferences` (persists UI preferences only via `ConfigManager`), `GET /api/dock/state` (sanitized authoritative projection from `SafetyController`, `PerceptionService`, `TaskStateStore`, `PendingInteractionManager`, and mic/voice services). |
| [server/ws.py](file:///c:/Users/kvred/projects/ai-assistant/server/ws.py) | Added bounded `ClientMessageDeduplicator` inside `SUBMIT_COMMAND` keyed by `client_message_id`. |
| [capabilities/browser/obstruction_detector.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/obstruction_detector.py) | Added read-only `inspect_live_control_states(page)` reading live JS `.checked`/`.selected`/`aria-checked` properties (zero hardcoded selectors, zero `aria_snapshot()` calls). |
| [capabilities/browser/verification.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/verification.py) | Updated `filter_committed` to read `live_control_states` first, falling back to serialized HTML attributes. |
| [tests/ui/test_floating_dock.py](file:///c:/Users/kvred/projects/ai-assistant/tests/ui/test_floating_dock.py) | Unit + live Win32 `PySide6` + `filter_committed` verification tests (`5 passed in 15.39s`). |

## 3. Startup Command
Start the existing SAM backend (and optional React dashboard), then launch the dock:
```powershell
python -m ui.floating_dock --url http://127.0.0.1:8000 --token <API_TOKEN> --dashboard-url http://127.0.0.1:5173
```
Hiding the dock (`Right-click → Hide Dock`) **never** stops the backend; explicit `Quit SAM` exits cleanly.

## 4. Reusable Boundary for Phase V3-B
`contracts/dock.py:AnnotationRegionBoundary` defines the click-through (`click_through=True`), capture-excluded (`exclude_from_capture=True`) overlay contract for future Phase V3-B contextual highlights/annotations without adding any autonomous screen drawing in V3-A.
