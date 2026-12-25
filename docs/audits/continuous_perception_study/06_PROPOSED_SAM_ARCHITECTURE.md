# 06 — Proposed SAM Architecture (Continuous Perception, Hybrid Execution & Virtual Cursor)

**Investigation Date:** 2026-12-16  
**Target Baseline:** SAM V2 (`bootstrap/composition.py`, `agents/`, `orchestration/`, `execution/`, `capabilities/`, `security/`, `persistence/`, `providers/`)  
**Recommended Option:** **Option C — Structured-First Hybrid Architecture with Shared Continuous Local Perception and Event-Driven Visual Fallback**  

---

## 1. Where Perception Should Live: Architectural Options Analysis (Phase F)

| Option | Description | Verdict | Rationale |
| :--- | :--- | :--- | :--- |
| **1. Independent Shared Infrastructure Service (`perception/`)** | A bounded, runtime-owned service (`PerceptionService`) wired via `bootstrap/composition.py` into `AppRuntime`, publishing immutable `EnvironmentSnapshot` versions consumed read-only by Planner, Executor, Verifier, Browser, and Desktop. | **RECOMMENDED** | Matches SAM's `9R-C8/C9` separation of concerns (`bootstrap/` wires services; `contracts/` holds neutral `EnvironmentSnapshot`; `security/` filters egress; `capabilities/` execute). Prevents redundant screen grabs across Desktop, Browser, and Verifier; preserves `AGENTS.md` invariants. |
| **2. Extension of Executor (`AgentHarness`)** | Embed capture & frame ring inside `AgentHarness` or `ExecutionAgent`. | Rejected | Planner (`PlannerAgent`) and `VerifierAgent` also need fresh observations before/after execution and during idle monitoring; binding capture to Executor causes blind planning and redundant captures. |
| **3. Inside Browser & Desktop Adapters** | Separate capture inside `capabilities/browser/` and `capabilities/desktop/`. | Rejected | Browser and Desktop overlap on the same physical screen (e.g., native OS file dialogs, downloads, multi-app workflows, foreground focus switches). Fragmented observers produce conflicting views. |
| **4. Separate Perception Agent (LLM-driven)** | A 5th PydanticAI agent running continuously on screen frames. | Rejected | Violates efficiency and latency goals; introduces constant expensive VLM inference when deterministic capture + change gating + structured DOM/UIA suffices 90%+ of the time. |

---

## 2. Target Architecture Diagram

```mermaid
flowchart TB
    subgraph OS["Windows 11 OS & Browser Surface"]
        DISP["Display / Active Window\n(mss / DXGI / PrintWindow)"]
        UIA["Windows UIA\n(ElementFromHandleBuildCache)"]
        PW["Playwright 1.60.0 CDP\n(aria_snapshot mode=ai, boxes=True, aria-ref)"]
        HOOKS["Win32 Input Arbiter\n(WH_KEYBOARD_LL / WH_MOUSE_LL + Esc x2)"]
    end

    subgraph Perception["Shared Continuous Perception Service (perception/)"]
        CAP["Local Capture Loop (4 Hz adaptive)\nWDA_EXCLUDEFROMCAPTURE aware"]
        GATE["ChangeGate (96x60 luma diff >= 1.5\n+ 2.0s heartbeat + diff_box)"]
        RING["FrameRing (deque maxlen=8)\nseq, ts, verified_t, region"]
        PRIV["ObservationPrivacyFilter\nApp/URL exclusions + UIA IsPassword mask"]
        STATE["SharedEnvironmentState Store\nAtomic EnvironmentSnapshot (obs_id, epoch, locks)"]
        TRIG["Event Trigger Engine\n(Window change, >2% delta, modal, nav, uncertainty)"]
    end

    subgraph CoreSAM["Canonical SAM Pipeline (Preserved)"]
        MA["MainAgent (Triage)"]
        ORCH["Orchestrator + PlannerAgent"]
        SCHED["DeterministicScheduler -> ExecutionAgent -> AgentHarness"]
        TCL["ToolCallingLayer + PermissionManager + ApprovalManager"]
        VER["VerifierAgent + Domain Verifiers"]
    end

    subgraph HybridExec["Hybrid Execution & Passive Visualization"]
        MCP["Tier 1: Native APIs / MCP Tools"]
        DOMEX["Tier 2: Browser Playwright (aria-ref + Locator)"]
        UIAEX["Tier 3: Windows UIA Patterns"]
        VLM["Tier 4: Selective Visual Fallback\n(Local VLM / Privacy-Gated Cloud + OCR)"]
        VIZ["ExecutionVisualizationController\nWin32 Virtual Cursor (Browser + Desktop)"]
    end

    DISP --> CAP --> GATE --> RING --> PRIV --> STATE
    UIA --> PRIV
    PW --> STATE
    HOOKS -->|User Takeover / KillAll| ORCH
    HOOKS -->|User Takeover / KillAll| TCL

    STATE --> MA
    STATE --> ORCH
    STATE --> SCHED
    STATE --> VER
    TRIG -->|Wake on relevant event| ORCH

    SCHED --> TCL
    TCL --> MCP
    TCL --> DOMEX
    TCL --> UIAEX
    TCL --> VLM
    DOMEX --> VIZ
    UIAEX --> VIZ
    VLM --> VIZ
```

---

## 3. Continuous Capture vs. Continuous Reasoning (Phase F1)

SAM **must strictly decouple local observation from LLM/VLM calls**:

| Layer | Cadence / Trigger | Compute Cost | Purpose |
| :--- | :--- | :--- | :--- |
| **L0: Local Window & Event Listeners** | Event-driven (`SetWinEventHook` / `DesktopContextManager` + Playwright `dialog`/`filechooser`/`framenavigated`) | Negligible (`<1%` CPU) | Tracks foreground HWND, EXE, window bounds, browser tab/URL, and modal interruptions in real time without polling sleeps. |
| **L1: Local Adaptive Screen Capture + `ChangeGate`** | Active task: `4 Hz` (`250 ms`); Idle/background: `0.5 Hz` (`2000 ms`) or paused when excluded app focused | Low (`~2–5 ms` per 1280px capture + 96x60 diff) | Maintains fresh `FrameRing(maxlen=8)` and updates `verified_t` when screen is static; produces `diff_box` bounding rects without touching any LLM. |
| **L2: Structured Extraction (DOM / UIA)** | On-demand per step or upon significant event (`framenavigated`, `diff_frac >= 0.02`, post-action settle) | Low (`~5–30 ms` local IPC/COM) | Captures Playwright `aria_snapshot(mode="ai", boxes=True)` or bounded `WinAx` cache (`MAX_NODES=3000`); keeps semantic state fresh locally. |
| **L3: Text LLM Reasoning (`Qwen3-4B` / Cloud)** | **Strictly event-driven** (user instruction, step cycle, unexpected modal, `needs_replan` after `diff_frac >= 0.02` unexplained by DOM/UIA, verification uncertainty) | Medium (`~2s` local GPU) | Decides semantic next action over compact distilled state (`<= 8,000` chars), never running on idle heartbeat frames. |
| **L4: Multimodal VLM / Visual Grounding** | **Last-resort on-demand only** (`is_dom_grounding_insufficient`, unlabeled custom desktop UI, visual verification dispute, `privacy_allowed=True`) | High (`100s–1000s` tokens / latency) | Grounds `<canvas>`/icon targets or verifies visual outcomes using `scale="css"` / crop / SoM boxes; never continuously streamed. |

---

## 4. Shared Environment State & Concurrency Safety (Phase F2)

Define a runtime-neutral contract in `contracts/perception.py`:

```python
@dataclass(frozen=True)
class EnvironmentSnapshot:
    obs_id: str                     # e.g. "obs_42_a91f"
    epoch: int                      # Monotonic process-scoped counter; invalid across restarts
    captured_monotonic: float       # Local monotonic clock when pixels/tree collected
    verified_monotonic: float       # Updated by ChangeGate when screen confirmed unchanged
    active_app: str                 # Foreground process exe name
    active_pid: int
    window_hwnd: int
    window_title: str
    window_rect: tuple[int, int, int, int]
    dpi_scale: float
    browser_tab_id: str | None
    browser_url: str | None         # Redacted of query secrets
    frame_context: list[str]        # Active iframe chain
    aria_snapshot_yaml: str | None  # Playwright distilled AX YAML with refs
    semantic_elements: tuple[dict, ...] # Unified DOM/UIA refs (transient, epoch-bound)
    focused_element_id: str | None
    pending_ui_events: tuple[str, ...]  # e.g. ("dialog:confirm", "filechooser")
    latest_frame_seq: int | None    # Pointer into local FrameRing (pixels never persisted to DB)
    diff_fraction: float
    privacy_class: str              # "PUBLIC" | "SENSITIVE_APP" | "CREDENTIAL_FIELD" | "EXCLUDED"
```

### Race Conditions, Staleness & Conflict Prevention
1. **Immutable Snapshots + `epoch` Binding:** Consumers receive immutable `EnvironmentSnapshot` instances. Any `ToolCallRequest` targeting a UI element carries `(expected_obs_id, expected_epoch)`. `ToolCallingLayer` / executor rejects stale actions if `current_epoch != expected_epoch` or `active_hwnd` changed unexpectedly (`StaleObservationError`).
2. **Cache vs. Refresh Policy:**
   - **Never persisted across restarts:** `obs_id`, `epoch`, `aria-ref`, and `UIA` handles are strictly transient.
   - **Short reuse (`<= 4s`):** Valid only if `verified_monotonic` confirms no pixel change AND no `framenavigated`/`dialog`/focus switch occurred.
   - **Pixels stay in `FrameRing(maxlen=8)` RAM:** Never dumped to SQLite or disk unless diagnostic opt-in (`SAM_DEBUG_VISION=1`) is enabled on non-sensitive screens.
3. **Dual-Clock Ordering (Freefall Pattern):** Each frame records capture timestamp (`captured_monotonic`) *before* encoding so frames captured prior to an action dispatch can never satisfy post-action `wait_change_after(dispatched_t)`.

---

## 5. Closed-Loop Autonomous Execution & Hybrid Routing (Phase F3 & F4)

### 5.1 Closed-Loop Execution Cycle
Unify `AgentHarness` (`execution/harness.py`) and `BrowserTaskManager` (`capabilities/browser/task_manager.py`) semantics around:

`OBSERVE (SharedEnvironmentState) -> UNDERSTAND (Distill + Diff + Sanitize) -> DECIDE (Deterministic -> Laya -> Local Qwen3-4B -> Privacy-Gated Cloud) -> AUTHORIZE (ToolCallingLayer + PermissionManager + ApprovalManager) -> EXECUTE (Hybrid Tier + Virtual Cursor) -> SETTLE & RE-OBSERVE (Playwright waitForCompletion / FrameRing wait_change_after) -> VERIFY (Deterministic Postcondition + Visual/VLM Fallback) -> RECOVER or CONTINUE`

### 5.2 Hybrid Execution Routing Policy

| Priority Tier | Interface | Target Confidence & Availability | Cost / Latency | Verification & Risk |
| :--- | :--- | :--- | :--- | :--- |
| **1. Native APIs & MCP Tools** | `capabilities/*` (Filesystem, Terminal, Spotify, VSCode, future MCP servers) | Exact programmatic tool match | `<50 ms`, 0 vision tokens | Deterministic return/exit codes; lowest fragility |
| **2. Browser DOM / `aria-ref`** | Playwright `1.60.0` (`aria_snapshot(mode="ai", boxes=True)` + `locator("aria-ref=...")`) | Foreground/managed browser tab; connected ARIA ref | `~20–150 ms`, text tokens only | Playwright actionability + `waitForCompletion` + `FieldLifecycleState` + URL/DOM delta |
| **3. Windows UI Automation** | `capabilities/desktop/uia.py` (upgraded with `TreeScope_Subtree` cache + UIA patterns) | Non-browser Windows app with valid `UIA` control tree (`Invoke`/`Value`/`SelectionItem`) | `~20–100 ms`, 0 vision tokens | Re-read UIA property/state + `FrameRing` delta |
| **4. Native Mouse/Keyboard + UIA** | `MouseController` / `KeyboardController` tagged with `EVENT_TAG` | UIA bounding box exists but pattern fails | `~50–200 ms` | Pre-click `IsEnabled` + foreground HWND check + post-action `wait_change_after` |
| **5. Vision-Guided GUI Action** | `VisualFallbackResolver` / `OmniParser`-style local detector / VLM (`scale="css"` or cropped frame) | Only when Tiers 1–4 unavailable (`<canvas>`, unlabeled icon, repeated DOM/UIA miss) **and** `privacy_class == "PUBLIC"` | `500–3000 ms`, VLM tokens | Pre-click `elementFromPoint`/foreground check + `FrameRing` visual delta + `VerificationDebt` |

---

## 6. Virtual Cursor Architecture Extension (Phase H)

SAM **already possesses** an architecture-compliant Win32 passive virtual cursor in [capabilities/browser/drivers/windows_cursor_overlay.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/windows_cursor_overlay.py) + [execution/visualization/controller.py](file:///c:/Users/kvred/projects/ai-assistant/execution/visualization/controller.py). Investigation confirms:

1. **What Works Already:** `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` + `WM_NCHITTEST -> HTTRANSPARENT` never steals focus, never blocks user clicks, never moves `SetCursorPos`, and coalesces stale motion frames in `Queue(maxsize=32)`.
2. **Required Upgrades for Continuous Perception & Desktop Use:**
   - **Prevent Capture Contamination (`SetWindowDisplayAffinity`):** Call `user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`, Windows 10 2004+) on the Win32 overlay window so continuous screen capture (`mss` / WGC / `ImageGrab`) **never sees SAM's own virtual cursor or `"SAM Clicking..."` pill badge**! (Currently SAM hides CDP highlights before `screenshot()`, but the Win32 overlay would appear in full-desktop captures without `WDA_EXCLUDEFROMCAPTURE`.)
   - **Unify Desktop & Browser Bounds:** Extend `VisualizationTargetBounds` to accept UIA `CachedBoundingRectangle` physical screen rects directly (avoiding browser chrome offset math when `is_desktop_native=True`), while keeping `scale="css"` / `device_scale_factor` + `frame_offset_x/y` for browser targets.
   - **Honest Action Semantics:** Only animate the pointer when `is_coordinate_backed=True` (actual GUI click/type/hover/scroll at a screen rect). Programmatic API/MCP/terminal/file tools (`desktop.open_app`, `terminal.execute`, `file.write`, `NAVIGATE`) must emit status-only (`THINKING`/`NAVIGATING`/`READING`, `is_coordinate_backed=False`) indicators so the cursor never fakes mouse interactions that did not happen.
   - **Relocate Driver:** Move `windows_cursor_overlay.py` from `capabilities/browser/drivers/` to `execution/visualization/windows_overlay.py` so Desktop and Browser share it cleanly without cross-capability imports.

---

## 7. Models, Libraries & Hardware Assessment (Phase I)

### 7.1 Inspected Local Hardware & Runtime
- **CPU:** Intel Core Ultra 7 258V (8 cores / 8 threads)
- **GPU:** Intel Arc 140V integrated GPU (16 GB reported/shared) + Intel NPU (OpenVINO `2026.x`)
- **RAM:** 31.6 GiB (`33,957,662,720` bytes)
- **OS / Runtime:** Windows 11 Home (`10.0.26300`), Python `3.14.3`, Node `v24.14.0`

### 7.2 Capability-to-Technology Mapping & Dependency Footprint

| Capability Needed | Recommended Implementation | Model / Library | License | Local vs Cloud | Justification & Hardware Fit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Continuous Capture + Diff Gate** | Deterministic SW | `mss` (`~90 KB`, pure Python/ctypes) + existing `Pillow==12.3.0` | `MIT` | **Local** | Much faster than `PIL.ImageGrab` (`~10–25 ms` vs `50–120 ms`), thread-safe per-grab context, zero heavy C++/Rust build chain needed for PoC. Optional `dxcam` later if >15 Hz needed. |
| **Browser DOM + AX + Actionability** | Deterministic SW | Existing `playwright==1.60.0` (`aria_snapshot`, `aria-ref=`, `scale='css'`) | `Apache-2.0` | **Local** | Zero new dependency; already installed. |
| **Desktop UIA & Input Hooks** | Deterministic SW | Existing `comtypes==1.4+` + `pywin32` + `ctypes` (`WH_KEYBOARD_LL`, `WH_MOUSE_LL`, `WDA_EXCLUDEFROMCAPTURE`) | Built-in / `MIT`/`PSF` | **Local** | Zero new dependency. |
| **OCR (When UIA/DOM Lacks Text)** | Local Lightweight OCR | **Phase P0–P1:** None (avoid bloat). **Phase P3 (only if measured gap):** Windows built-in `WinRT Windows.Media.Ocr` (via `winrt` or PowerShell/COM bridge) or `rapidocr-onnxruntime` (`Apache-2.0`) | OS built-in / `Apache-2.0` | **Local** | Avoid heavy `PaddlePaddle` stack (`UFO` uses PaddleOCR); Windows native OCR or ONNX Runtime (already in `requirements.txt`!) fits 32 GB RAM cleanly. |
| **Intent, Planning & Text Browser Reasoning** | Existing Local LLM + Cloud Fallback | Existing `Qwen3-4B-Instruct-2507-int4-ov` (OpenVINO GPU) + Gemini / OpenRouter | Existing | **Local-first** | Verified `8/8` (`100%`) at `2.08s` avg on this hardware in `16R-E2R2`. |
| **Visual Grounding (Tier 4 Fallback)** | Fix existing + Optional Local VLM | Fix `VisionManager` (`core/vision_manager.py:145`), wire existing `Qwen2.5-VL` OpenVINO / `OllamaVisionProvider` (`qwen2.5vl:3b/7b`) or privacy-gated `GeminiVisionProvider` | Existing | **Local-first / Privacy-gated Cloud** | On Arc 140V 16 GB shared memory, keep **only one** resident LLM/VLM at a time or use `Qwen2.5-VL-3B/7B-int4-ov` on demand (`providers/resource_manager/`) so STT (NPU) + Qwen3-4B (GPU) do not OOM. |
| **Realtime Audio+Video Streaming Model** | **Do NOT adopt as primary** | (`gemini-live` / `gpt-realtime`) | Commercial | Cloud | Continuous cloud video streaming destroys privacy, burns tokens, bypasses deterministic approval gates, and lacks DOM precision. Keep SAM's local Whisper NPU + Kokoro TTS + OpenVINO Qwen3-4B pipeline. |
