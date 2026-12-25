# 02 — Freefall Source-Level Analysis

**Investigation Date:** 2026-12-16  
**Repository:** `c:\Users\kvred\projects\freefall` (`https://github.com/walidboulanouar/freefall`)  
**Git Metadata:** Downloaded without `.git` directory (branch and commit hash unavailable locally)  
**Version:** `0.2.0` (`pyproject.toml`, `docs/release-notes/v0.2.0.md`)  
**License:** `MIT License` (`Copyright (c) 2026 Freefall contributors`, [LICENSE](file:///c:/Users/kvred/projects/freefall/LICENSE))  

---

## 1. Architecture Overview (Phase B1)

Despite its `pyproject.toml` description (*"Open-source, model-agnostic voice-and-screen computer-use agent for macOS, with an experimental Windows CLI"*), Freefall (`0.2.0`) is structured as a **three-layer, multi-platform client-brain architecture**:

1. **Python Brain (`src/freefall/`):** Model-agnostic orchestration, capture ring, change gating, safety gate, accessibility/vision target resolution, and two execution engines:
   - **Live Mode (`live/agent.py:LiveAgent`):** Always-on bidirectional WebSocket session (`GeminiLive`, `OpenAIRealtime`, `Qwen`) streaming mic PCM + change-gated/paced frames and invoking tools (`act`, `find`, `check`, `say`, `task`, `draw`).
   - **Planner Mode (`brain/loop.py`):** Multi-turn streaming line-command planner (`click`, `type`, `press`, `open`, `scroll`, `wait`, `done`) with incremental `StreamGuard`, post-action `wait_change_after`, `needs_replan`, and `step_done` verification.
   - **Control Plane (`server/session.py`, `server/dispatch.py`, `mcp/__init__.py`):** WebSocket/loopback IPC server (`Session`) and optional FastMCP server (`LocalHTTP`).
2. **Native macOS Client (`app/Sources/` — Swift):** Menu-bar app (`FreefallApp`), `ScreenCapturer` (`ScreenCaptureKit`), `AX` accessibility reader, `CGEvent` executor, `DrawingStore` HUD overlay, and `InputTap` user-takeover monitor.
3. **Native Rust Clients (`clients/`):** Shared protocol/safety/privacy core (`clients/core/`, `clients/protocol/`, `clients/brain/{gate,lines}`) with native OS backends for **Windows** (`clients/windows/`: `Windows.Graphics.Capture`, `CUIAutomation`, `SendInput`, `WH_KEYBOARD_LL`/`WH_MOUSE_LL`) and **Linux** (`clients/linux/`: X11/PipeWire/AT-SPI).

### Verified Entry Points & Threading Model
- **CLI / Server:** `src/freefall/__main__.py` -> `cli.py` (spawns `Capturer` background thread + `asyncio` event loop for `Session`, `LiveAgent`, and `BrainLoop`).
- **Rust Windows CLI:** `clients/windows/src/main.py` -> `clients/core/src/runner.rs` (connects over WebSocket to Python brain; note `runner.rs:55-65` explicitly **refuses `Mode::Drive`** on Windows pending consent UI and desktop testing).
- **Concurrency:** Capture runs on a dedicated OS thread (`Capturer._run` in Python, `Direct3D11CaptureFramePool` free-threaded + WIC on Windows Rust, `SCStream` `DispatchQueue` on macOS Swift), bridging into Python's `asyncio` loop via `loop.call_soon_threadsafe(ready.set)` inside `FrameRing` (`capture/ring.py:48-55`).

---

## 2. Continuous Screen Perception (Phase B2)

Freefall **strictly separates local continuous capture from multimodal model inference**.

### 2.1 Local Capture & Change Gating
- **Python Capturer (`src/freefall/capture/capturer.py:17-109`):**
  - Runs at `fps = 4.0` (`250 ms` period) on a daemon thread (`freefall-capture`).
  - Grabs selected `DisplayGeometry` downscaled to `max_edge = 1280` using `SCKBackend` (`ScreenCaptureKit` GPU scaling + `exclude_bundle_ids` on macOS 14+) or `MSSBackend` (`mss.MSS` CPU downscale on Windows; `backends.py:143-145` raises `CaptureError` if `--exclude-app` is requested on Windows).
  - Runs `ChangeGate.check(img, t)` (`src/freefall/capture/gate.py:47-67`): converts frame to a `96x60` grayscale `BILINEAR` thumbnail (`THUMB = (96, 60)`), computes mean absolute pixel difference (`ImageStat.Stat(ImageChops.difference(a, b)).mean[0]`, range `0..255`), and keeps the frame **only if** `score >= 1.5` (`changed=True`) OR `heartbeat_s = 2.0` has elapsed.
  - **Freshness Without Duplication:** When a frame is identical and dropped (`not keep`), `Capturer.capture_once()` (`lines 58-64`) stamps `newest.meta["verified_t"] = t` on the newest kept frame in `FrameRing` so downstream staleness checks reflect *last verified screen freshness*, not gate hold time.
  - Kept frames are JPEG-encoded (`quality=70`) and pushed into `FrameRing(size=8)` (`src/freefall/capture/ring.py:12-126`) with monotonic `seq`, `t`, `changed`, `diff`, and optional `meta["captured"]` client clock timestamp.

- **Windows Rust Client (`clients/windows/src/win/capture.rs:127-250`):**
  - Uses **`Windows.Graphics.Capture`** (`Direct3D11CaptureFramePool::CreateFreeThreaded` + `GraphicsCaptureSession`) with D3D11 staging texture readback (`D3d::read`, `lines 88-124`) and WIC JPEG compression (`jpeg.rs`).
  - Only reads back frames when Windows queues a new surface (`TryGetNextFrame()`), and handles minimized/mid-resize empty frames (`!frame::has_pixels`) and dynamic resize (`pool.Recreate`).
  - Supports **Private Mode**: captures only the bound `(pid, start_time)` process's top-level windows composited on black (`lines 1-5`), failing closed if no window exists (never falling back to full display).

- **macOS Swift Client (`app/Sources/FreefallClient/Capture.swift:66-250`):**
  - Uses `SCStream` (`maxFPS = 4`, `maxEdge = 1280`, `jpegQuality = 0.7`, `heartbeat = 1.0s`), `SCContentFilter` excluding Freefall's own windows or including only `targetPID`, plus `refreshRegionIfDue()` every 1s to track moved/resized target windows while guarding against geometry mismatches (`regionPending`).

### 2.2 Continuous Streaming & Inference Avoidance
Freefall avoids burning multimodal tokens in two distinct ways:
1. **Planner Mode (`brain/loop.py`):** Pulls only `frames_per_turn = 1` newest frame per turn (`FrameRing.newest()`). Post-action settle uses `ring.wait_change_after(dispatched_t, 1.5s)` (`line 1476`). Mid-turn unexpected screen changes (`> 2%` area) check the local AX element table first (`replans_skipped` when AX explains it) before calling a fast `needs_replan` binary decider (`lines 1776-1806`).
2. **Live Mode (`live/agent.py:324-377`):**
   - `LiveAgent._frames()` waits on `ring.wait_for(seq > last_seq)` and enforces **activity-adaptive pacing (`frame_gap()`)**: sends at `1 / backend.max_fps` (clamped to `<= 1.0 fps` in `gemini_live.py:34`) **only** when `user_voiced` (`< 1.0s`), `last_tool_t` (`< 4.0s`), or active `tasks` exist; otherwise drops to **`idle_gap_s = 3.0s`** (`0.33 fps`).
   - Runs a second pixel diff `diff_box(prev, img, threshold=24)` on a `160px`-wide grayscale thumbnail (`lines 145-162`). If nothing changed (`box is None`), increments `frames_skipped` and sends nothing.
   - If `backend.prefers_crops` is True and changed area `< 0.30` (`crop_below`), sends only a `+24px`-padded JPEG crop (`_crop()`, `lines 367-377`) with a coordinate text note.
   - Sends a keepalive frame after `60s` (`keepalive_s`) to avoid Gemini Live's `120s` idle timeout.

---

## 3. Visual Grounding & Accessibility Integration (Phase B3)

Freefall never trusts the live voice model with raw pixel coordinates (`live/agent.py:552-563` explicitly rejects raw coordinates outside `±16px` of a resolved `Found` ref!). Instead, `Resolver` (`src/freefall/live/resolve.py:253-371`) implements a **3-tier cheapest-first cascade**:

1. **Tier 1 — Accessibility Tree Fuzzy Match (`match_ax`, `lines 155-193`):**
   - Queries client AX tree (`ax_query()`), scores candidates by stemmed token overlap, role affinity (`TEXT_ROLES`, `BUTTON_ROLES`), layer priority (popovers/menus/dialogs beat background elements), reading-order ordinals (`first`, `second`, `last`), and non-zero bounding box. Zero model cost (`~ms`), retries on `AX_POLL_S = 0.25s` up to `wait_s = 1.5s` woken early by `ElementStore.next_table()`.
2. **Tier 2 — Text-Only AX Choice (`_choose`, `lines 286-316`):**
   - When fuzzy match fails and `chooser` is configured, formats up to `40` reading-order AX controls as numbered text options and asks a lightweight `Decider` (`timeout=6s`, confidence `>= 0.4`)—still **zero image upload**.
3. **Tier 3 — Visual Grounder (`ProviderGrounder.locate`, `lines 195-247`):**
   - Falls back to a VLM (`gemini-computer-use` on `0..1000` grid via `NORM1000`, or OpenAI-compatible/MLX VLM in pixels) on `FrameRing.newest()` (`timeout=15s`).
   - **No OCR engine** is used in Python `Resolver` (`ax` + VLM only).

### Windows AX Grounding (`clients/windows/src/win/ax.rs`)
- Uses `IUIAutomation::ElementFromHandleBuildCache` with `TreeScope_Subtree` and `ControlViewCondition`, bounded to `MAX_NODES = 3000`, `MAX_DEPTH = 40`.
- Maps screen coordinates to frame pixels (`map_rects`), handles Store apps via `CoreWindow` (`winlist::owner`), and executes UIA patterns (`Invoke`, `Toggle`, `SelectionItem`, `ExpandCollapse`, `ValuePattern.SetValue`, `LegacyIAccessible`) without touching the mouse pointer.
- **Disagreement / Staleness:** `WinAx.act()` re-locates the element in `self.last` + `self.store` (`lines 205-210`) and returns `"stale_target"` if absent; `BrainLoop` checks `wait_change_after` and `needs_replan`, and refuses pixel clicks if the target app lost focus.

---

## 4. Real-Time Interaction & Operations (Phase B4)

- **Audio/Screen Sync (`live/agent.py:314-455`):** `_audio()` streams 24 kHz PCM16LE (`voiced()` energy check updates `last_voice_t` to speed up `frame_gap()`), `_frames()` streams gated frames, and `_events()` processes `tool_call`, `tool_cancel`, `transcript_in`, `transcript_out`, `audio_out`, `activity`, `interrupted`, `turn_complete`.
- **Tool Operations (`live/agent.py:56-106`, `457-678`):**
  - `find(target)` -> `Resolver.find()` -> draws temporary blue circle (`ink.draw`, `ttl_ms=900`), returns `ref` (`t1`, `t2`...).
  - `act(lines)` -> acquires `act_lock` + `Session.live_turn()` exclusivity, resolves `@"target"` / `@tN` per line, runs `parse_line` + `SafetyGate` + client executor, fails closed on `act_failed(status)`.
  - `check(question)` -> waits for post-action frame (`f.t > last_act_t + 0.15`, `timeout=1.2s`), asks `Decider` (`Question(kind="predicate")`).
  - `draw(lines)` -> renders non-acting HUD shapes (`circle`, `arrow`, `step`, `label`, `answer`).
  - `task(op, text)` -> `"delegate"` launches `BrainLoop` (`s.start(text, user=False)`) in background while live voice continues, notifying via `backend.send_text` upon completion (`_watch_delegate`); `"stop"` cancels running tasks.
- **Barge-In, Interruption & Emergency Stop:**
  - `GeminiLive` configures `START_OF_ACTIVITY_INTERRUPTS` + `contextWindowCompression` + `sessionResumption` (`gemini_live.py:64-160`).
  - Native user input hooks (`hooks.rs` on Windows, `InputTap.swift` on macOS) tag agent input (`EXTRA_INFO`) so **any physical user mouse/key input** triggers `Decision::Interrupt` (takeover) and **`Esc` twice within 1.0s** triggers `KillSwitch` (`killswitch.py:8-31`) / `Decision::KillAll`. Loss of the OS hook pump (`hooks_lost`) also triggers `KillAll` fail-safely!
  - Reconnect duplicate-call protection: `LiveAgent._answered` caches last 64 `call_id` results (`lines 395-402`), and `StreamGuard` (`brain/stream_guard.py`) deduplicates/orders streamed planner text deltas and aborts on plan divergence.

---

## 5. Safety & Privacy (Phase B5)

### Strengths
1. **Multi-Tier `SafetyGate` (`safety/gate.py`):** (1) Hard regex deny rules for destructive Unix (`DENY_TEXT`) and Windows (`WINDOWS_DENY_TEXT`: `del`, `rd`, `diskpart`, `reg delete`, `powershell -enc`, etc.) shell commands and self-spawning agent commands (`_FREEFALL_AGENT`); (2) Always-confirm close/quit/delete combos and multiline text (embedded Return); (3) Risk classifier `Decider` with offline heuristic fallback (`LocalDecider`); (4) Element-name floor (`Delete`, `Send`, `Submit`, `Pay`); (5) `fast_path` strictly limited to named non-password text/search fields outside dialogs.
2. **Process-Wide `acting.lock` (`safety/acting.py`):** Exclusive `flock` / `msvcrt.locking` at `~/.freefall/acting.lock` guarantees only one agent acts on the desktop at once.
3. **Password Isolation (`win/ax.rs:94,115`):** `is_password` defaults to `true` when unknown; password fields and all descendants under them never have values read or written by UIA.
4. **Private Capture Mode & `FrameGuard` (`privacy.py`, `win/capture.rs`):** Window-only capture composited on black (`lit_outside_rects <= 0.5%`), failing closed if window rects are unknown for `> 2.0s`.
5. **Prompt Injection Framing (`server/session.py:60-108`):** Fences `memory_hint` and `history_hint` with stripped delimiter markers (`<<<...>>>`) and labels model-generated tasks separately from user-typed tasks.
6. **Credential Redaction (`redact.py`):** Linear-time scrubbing of URL credentials, `Bearer`/`Basic`/`ApiKey`, query signatures, `sk-`/`AIza`/`eyJ` tokens, env secret values, and proxy passwords (capped at `MAX_SCAN = 64 KiB`).

### Weaknesses & Gaps for SAM
- **No domain-level policy / approval ledger:** Freefall confirms interactively in terminal/UI with no SQLite audit ledger, HMAC capability tokens, or two-sided attempt binding like SAM's `ApprovalManager`.
- **Full-screen default leaks context to cloud:** Unless `--private NAME` is used, `LiveAgent` streams the entire primary display (`<= 1 fps`) to cloud Realtime/Live APIs (`Gemini`/`OpenAI`), which can expose background apps/notifications/credentials.
- **No browser DOM or URL-egress privacy gate:** Freefall has no Playwright/CDP integration and no URL/title privacy classifier before screenshot capture (unlike SAM's `assess_browser_privacy`).
- **Windows `drive` mode unfinished:** Explicitly disabled in `clients/core/src/runner.rs:55-65`.

---

## 6. Windows Portability Assessment (Phase B6)

Freefall targets macOS first (`FreefallApp` SwiftUI/AppKit + `ScreenCaptureKit` + `AXUIElement` + `CGEvent`), **but** already includes a functional Python Windows path (`MSSBackend` + `interrupt_win.py`) and an advanced Rust Windows client (`clients/windows/`).

| Freefall Mechanism | Source | Portability Classification | Practical Windows Equivalent / Recommendation for SAM |
| :--- | :--- | :--- | :--- |
| `ChangeGate` (`96x60` gray diff + heartbeat) | `capture/gate.py` | **Directly reusable** (pure Pillow / Python) | Adapt directly into SAM's `PerceptionService` (already uses `Pillow==12.3.0`). |
| `FrameRing` (thread-safe deque + `verified_t` + async waiters) | `capture/ring.py` | **Directly reusable** (pure Python stdlib) | Adapt directly (plus thread-safe sync wait for SAM's `ThreadPoolExecutor` agents). |
| Activity-adaptive `frame_gap()` + `diff_box` cropper | `live/agent.py` | **Adopt architectural pattern** | Adapt pacing logic (`busy` vs `idle`) for SAM event triggers without adopting `LiveAgent` directly. |
| `KillSwitch` (`Esc x 2` in 1s) + `InputArbiter` (`EVENT_TAG` user takeover) | `safety/killswitch.py`, `clients/windows/src/hooks.rs` | **Requires Windows-specific replacement** (already prototyped in Rust `hooks.rs` & Python `interrupt_win.py`) | Implement in SAM via Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` (`ctypes`) tagging SAM's own synthetic inputs with a magic `dwExtraInfo` constant. |
| `Windows.Graphics.Capture` D3D11 stream + Private window capture | `clients/windows/src/win/capture.rs` | **Requires Windows-specific replacement** | Prefer `mss` / DXGI Desktop Duplication (`dxcam` or WinRT WGC via `winsdk`/C++ helper) over `PIL.ImageGrab` BitBlt; use `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` on SAM's own overlay. |
| `WinAx` (`ElementFromHandleBuildCache` + `is_password` fail-closed + UIA patterns) | `clients/windows/src/win/ax.rs` | **Adopt architectural pattern** | Upgrade SAM's existing `comtypes` `capabilities/desktop/uia.py` to use `CreateCacheRequest()` (`TreeScope_Subtree`) + `IsPassword` redaction + `MAX_NODES` bounds. |
| `Resolver` 3-tier cascade (`AX -> choice -> VLM`) | `live/resolve.py` | **Adopt architectural pattern** | Fits SAM's structured-first design cleanly (MCP/API -> Browser DOM -> Desktop UIA -> VLM). |
| `StreamGuard` & `acting.lock` | `brain/stream_guard.py`, `safety/acting.py` | **Substantial redesign / Not applicable** | SAM uses structured Pydantic outputs + `ResourceManager` (`APP_FOCUS`) + `DeterministicScheduler`, not streamed command-line text. |
| `FreefallApp` Swift UI & `LiveAgent` end-to-end voice+video loop | `app/Sources/`, `live/agent.py` | **Not applicable / Reject full port** | Do NOT port Freefall or replace SAM's `ConversationSession` + `Orchestrator` + `ToolCallingLayer`. |
