# 10 — Executive Engineering Report

**Investigation Date:** 2026-12-16  
**Target System:** SAM V2 (`c:\Users\kvred\projects\ai-assistant`, branch `automation/browser`, commit `fc3ad19`)  
**Reference Systems Inspected:** Freefall (`0.2.0`, MIT), Microsoft UFO (`UFO² v2.0.0` + `UFO³`, MIT), Playwright (`1.67.0-next` vs SAM's installed `1.60.0`, Apache-2.0)  
**Source Modifications Made:** **Zero** (`investigation-only`)  

---

## 1. Most Important Investigation Findings

1. **Continuous Visual Perception Does NOT Automatically Fix SAM's Browser Failures:** Source-level trace evidence (`Phase 16R-E2`–`16R-E2R3`) proves SAM's prior failures on Wikipedia (`Pythonidae` drift), dynamic autocomplete (`redbus.in`, `MakeMyTrip`), and prompt bloat (`24,305` chars) stemmed from **DOM scraping bugs, widget state-machine errors, validator ordering, and stripping Playwright's native `aria-ref` tags**—not from missing screen pixels or `Qwen3-4B` weakness (which scored `8/8` on clean contexts).
2. **SAM Already Has Unused High-Value Capabilities on Disk:**
   - SAM's installed `playwright==1.60.0` already ships `page.aria_snapshot(mode="ai", boxes=True)` and the `aria-ref=` selector engine (`coreBundle.js:15901`), yet `dom_analyzer.py:354` strips `[ref=...]` and rebuilds a custom DOM scraper.
   - SAM already built a non-blocking Win32 click-through Virtual Cursor (`capabilities/browser/drivers/windows_cursor_overlay.py` + `execution/visualization/controller.py`), though it currently lacks `WDA_EXCLUDEFROMCAPTURE` and is wired only to Browser, not Desktop.
3. **Critical Local Vision Bug in SAM:** `core/vision_manager.py:145-168` (`_analyze_with_local_model`) contains unreachable dead code inside its `except` block, breaking local VLM parsing and returning `None` on success.
4. **Desktop Automation Is Asymmetric:** `UIAutomationCapability` and `VisionAutomationCapability` exist behind `DesktopAutomationRouter`, yet `bootstrap/capabilities.py` exposes only `open_app`, `window_control`, and `media_control`—no general desktop `click`, `type`, `hotkey`, or `observe` tools exist, and there is no OS-level user-takeover / kill switch (`WH_KEYBOARD_LL`/`WH_MOUSE_LL`).
5. **The Three Reference Repositories Are Strictly Complementary:** None should replace SAM's architecture; each solves a distinct layer cleanly.

---

## 2. Current SAM Architectural Weaknesses

| Area | Source-Verified Weakness |
| :--- | :--- |
| **Perception** | No background continuous screen capture, no pixel change gate, no timestamped `FrameRing`, and no shared `EnvironmentSnapshot` across Planner, Executor, Verifier, Browser, and Desktop. |
| **Browser Grounding** | `dom_analyzer.py` strips Playwright's `aria-ref=`; `VisualFallbackResolver` omits `scale="css"` screenshots; targetless `PRESS_KEY('Escape')` fails routing on SPAs (`B3` redBus). |
| **Desktop Automation** | General UIA/Vision desktop actions are unexposed in `ToolRegistry`; `VisionManager._analyze_with_local_model` has dead code; `DesktopWindowControlTool` has `has_verification=False`. |
| **OS Safety & Arbitration** | No global low-level Windows input hook (`WH_KEYBOARD_LL`/`WH_MOUSE_LL`) to detect physical user mouse/keyboard takeover or provide an instant `Esc x 2` hardware emergency stop. |
| **Prompt Hygiene & MCP** | Lacks UFO-style XML untrusted-observation fencing across desktop/UIA observations and has zero MCP client/server integration. |

---

## 3. Best Mechanisms Discovered per Repository

- **Freefall (`MIT`):**
  1. **Local Capture vs. Inference Separation:** `Capturer` + `ChangeGate` (`96x60` luma diff + `2s` heartbeat + `verified_t` freshness) + `FrameRing(size=8)` (`capture/capturer.py`, `gate.py`, `ring.py`).
  2. **Windows OS Hardware Safety & Cached UIA:** `WH_KEYBOARD_LL`/`WH_MOUSE_LL` with `EXTRA_INFO` agent-input tagging + `Esc x 2` `KillSwitch` (`clients/windows/src/hooks.rs`, `killswitch.py`), `Windows.Graphics.Capture` private-window capture (`win/capture.rs`), and `ElementFromHandleBuildCache` with fail-closed `IsPassword` subtree blocking (`win/ax.rs`).
- **Microsoft UFO (`MIT`):**
  1. **`PrintWindow(..., PW_RENDERFULLCONTENT=2)` Fallback (`screenshot.py`):** Captures occluded/background/RDP windows cleanly on Windows.
  2. **Hybrid UIA + Visual SoM Merging & MCP Separation (`app_agent_processing_strategy.py`, `ui_mcp_server.py`):** Combines structured UIA with visual detections via IoU overlap and cleanly separates DataCollection vs. Action MCP tools.
  3. **Prompt & SSRF Hygiene (`prompt_sanitizer.py`, `url_security.py`, `path_validator.py`):** Deterministic delimiter wrapping and path/SSRF checks.
- **Playwright (`Apache-2.0`):**
  1. **`aria_snapshot(mode="ai", boxes=True)` + `aria-ref=` Engine (`ariaSnapshot.ts`, `injectedScript.ts`):** Already inside SAM's `playwright==1.60.0`; eliminates brittle selector guessing across shadow DOM and iframes.
  2. **Actionability + Hit-Target Interception + Modal Races + `scale="css"` (`dom.ts`, `tab.ts`, `utils.ts`, `screenshot.ts`):** Progressive retries, sticky-scroll cycling, utility-world `setupHitTargetInterceptor`, `waitForCompletion`, `raceAgainstModalStates`, and DPI-neutral `scale="css"` screenshots.

---

## 4. Adopt vs. Avoid Summary

- **Adopt / Adapt:**
  - `PerceptionService` (`mss` + `ChangeGate` + `FrameRing` + `SharedEnvironmentState`) kept strictly **local-first in RAM**.
  - Playwright `aria-ref=` + `boxes=True` + `scale="css"` + `waitForCompletion` + `raceAgainstModalStates`.
  - Freefall's `WH_KEYBOARD_LL`/`WH_MOUSE_LL` (`EVENT_TAG`) user-takeover + `Esc x 2` kill switch, and `WinAx` cached `TreeScope_Subtree` + `IsPassword` fail-closed guard.
  - UFO's `PrintWindow` fallback, `PromptSanitizer` `<untrusted_observation>` fencing, and UIA+Visual IoU merge (using **local** models only).
  - Extending SAM's existing `WindowsCursorOverlay` with `WDA_EXCLUDEFROMCAPTURE` and Desktop UIA bounds.
- **Avoid / Reject:**
  - **Reject** replacing SAM's pipeline with Freefall's end-to-end cloud Realtime/Live streaming loop (burns multimodal tokens, breaks offline privacy, bypasses `ApprovalManager`).
  - **Reject** UFO's `OMNIPARSER.ENDPOINT` public Gradio URL default, UFO's stubbed `WebReceiver`, UFO's heavy lossless PNG step dumps + 1s sleeps, and UFO's LLM-only inline verification.
  - **Reject** adopting Browser Use's arbitrary Python REPL or Playwright MCP as a competing sub-agent outside `ToolCallingLayer`.

---

## 5. Recommended Architecture & Trade-Offs

**Recommendation:** **Option C — Structured-First Hybrid Architecture with Shared Continuous Local Perception and Event-Driven Visual Fallback**, keeping SAM's canonical 4-agent + `Orchestrator` + `ToolCallingLayer` + `ApprovalManager` backbone intact.

- **Advantages:** Preserves SAM's deterministic security & verification invariants; cuts unnecessary cloud/VLM token burn (`0` VLM tokens on static or DOM/UIA-solvable steps); eliminates browser selector fragility via `aria-ref=`; enables safe general Windows desktop automation with hardware kill switch.
- **Trade-Offs:** Introduces a new `perception/` runtime service and `WH_KEYBOARD_LL`/`WH_MOUSE_LL` thread to maintain cleanly across startup/shutdown; requires strict memory/GPU discipline on the 16 GB shared Arc 140V laptop so local VLM fallback never starves OpenVINO `Qwen3-4B` or NPU `Whisper`.

---

## 6. Implementation Risks, Unresolved Questions & Owner Decisions

### Key Implementation Risks
1. **GPU/RAM Contention on Shared-Memory Laptop:** Loading both `Qwen3-4B` (text) and a local VLM (`Qwen2.5-VL-7B`) simultaneously could exceed comfortable shared GPU memory on the Intel Core Ultra 7 258V / Arc 140V (31.6 GB total RAM). Must arbitrate via `providers/resource_manager/` or use a smaller VLM (`3B` / privacy-gated cloud fallback).
2. **Windows Monitor Capture vs. Toast Leaks:** Unlike macOS `ScreenCaptureKit`, Windows monitor-level `mss` cannot exclude a single window by PID; private/toast windows require pausing capture on foreground/overlay detection or per-HWND `PrintWindow`/WGC capture.
3. **Hook Thread Lifecycle (`WH_KEYBOARD_LL`):** Hook callbacks must return instantaneously (`<50 ms`) on a dedicated message-pump thread without blocking on Python locks, or Windows silently unhooks them.

### Unresolved Questions & Required Owner Decisions
1. **Continuous Perception Default State:** Should background screen capture be **off until an active task/voice-screen mode starts**, or **always-on locally when SAM launches** (with a persistent privacy indicator and app-exclusion list)?
2. **Local VLM Choice for Tier 4 Visual Fallback:** Should SAM standardize on a local OpenVINO/Ollama VLM (`Qwen2.5-VL-3B/7B` managed via `providers/resource_manager/`), or use local `Qwen3-4B` + `WinRT OCR` + privacy-gated `Gemini` vision for rare Tier 4 steps?
3. **Lightweight `mss` Dependency Approval:** Approve adding `mss` (`MIT`, `~90 KB`) in Phase P0, or start solely with `PIL.ImageGrab` + `PrintWindow`?
4. **Desktop Action Exposure Scope:** Approve exposing `desktop.observe`, `desktop.click`, `desktop.type`, `desktop.hotkey` through `ToolCallingLayer` + `ApprovalManager` in Phase P3?
5. **Optional `fastmcp` Integration:** Approve deferring MCP client hosting to Phase P4 until P0–P3 browser/desktop reliability gates pass?

---

## 7. Recommended First Implementation Task

Execute **Phase P0** (`08_IMPLEMENTATION_ROADMAP.md`):
1. Fix the unreachable local-vision bug in `core/vision_manager.py:145-168`.
2. Add `WDA_EXCLUDEFROMCAPTURE` to `capabilities/browser/drivers/windows_cursor_overlay.py`.
3. Implement `contracts/perception.py` + `perception/` (`ChangeGate`, `FrameRing`, `MssCapturer`/`PrintWindow`, `ObservationPrivacyFilter`) + `security/input_arbiter.py` (`Esc x 2` `KillSwitch`), wired behind `SAM_ENABLE_CONTINUOUS_PERCEPTION` in `bootstrap/composition.py` and verified with `T1–T3` tests.
