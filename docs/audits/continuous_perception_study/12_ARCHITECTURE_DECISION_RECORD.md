# 12 — Architecture Decision Record (ADR): Continuous Perception & Autonomous Computer-Use

**ADR ID:** `ADR-SAM-CP-001`  
**Date:** 2026-12-16  
**Status:** Proposed for Owner Decision  
**Baseline Commit:** `fc3ad19` (`automation/browser`)  

---

## 1. Context & Problem Statement

SAM V2 already has a strongly governed multi-agent, capability-gated execution and security architecture (`bootstrap/`, `agents/`, `orchestration/`, `execution/`, `security/`, `persistence/`) plus a hardened Playwright browser engine (`capabilities/browser/`). However, SAM currently lacks:
1. Continuous local screen perception (change-gated frame history, shared `EnvironmentSnapshot`, and unexpected UI event triggers).
2. Unified browser/desktop visual grounding (`VisionManager._analyze_with_local_model` has dead code; `Browser` strips Playwright's native `aria-ref=` and omits `scale="css"`).
3. Exposed general Windows desktop controls (`desktop.click`/`type`/`hotkey`/`observe`) with hardware user-takeover and emergency stop (`WH_KEYBOARD_LL`/`WH_MOUSE_LL` + `Esc x 2`).

We must choose the target architecture for adding continuous visual awareness and reliable unfamiliar-site / desktop autonomy without destabilizing SAM's security invariants or over-consuming compute/tokens on a single Intel Core Ultra 7 258V / Arc 140V laptop (`31.6 GB` RAM).

---

## 2. Evaluated Architectural Options (Phase J)

### Option A — Incremental Enhancement (Minimal Browser/Desktop Tweaks Only)
Keep `DesktopContextManager` (`1s` metadata poll) and `ScreenCaptureService` (`ImageGrab` on demand), fix `VisionManager` and Playwright `aria-ref`, and add basic screenshots on failure without a shared `PerceptionService` or input hooks.
- **Pros:** Lowest short-term effort.
- **Cons:** Leaves Planner, Verifier, Browser, and Desktop without shared observation versioning or fast `<500 ms` visual change detection (unexpected dialogs/popups still stall timeouts); cannot detect physical user takeover cleanly during desktop actions.

### Option B — Vision-First Architecture (UFO/CUA-Style Pixel Loop)
Treat continuous/per-step screenshots + VLM grounding (`OmniParser` / VLM coordinates) as the primary interaction mechanism across both browser and desktop.
- **Pros:** Uniform UI-agnostic interface.
- **Cons:** Substantially lower grounding precision on dense web forms/autocompletes/hidden portals than Playwright DOM/ARIA; high token/latency cost per step; breaks deterministic DPI invariance across zoom/scroll; increases cloud privacy risk if external VLMs are used; contradicts SAM's verified `Qwen3-4B` text-first performance (`8/8` at `2.08s`).

### Option C — Structured-First Hybrid with Shared Continuous Local Perception & Event-Driven Visual Fallback (**RECOMMENDED**)
Retain SAM's canonical 4-agent + `Orchestrator` + `ToolCallingLayer` + `ApprovalManager` architecture. Add a decoupled, local-first `PerceptionService` (`mss`/`PrintWindow` + `ChangeGate` + `FrameRing` + `SharedEnvironmentState`) and `InputArbiter` (`WH_KEYBOARD_LL`/`WH_MOUSE_LL` + `Esc x 2`), while routing execution strictly **Native API/MCP -> Playwright `aria-ref=` DOM -> Cached Windows UIA -> Tagged Input -> Event-Driven Local/Privacy-Gated VLM Fallback (`scale="css"`)**.
- **Pros:** Preserves every security & durability invariant; near-zero VLM cost on structured workflows; fast local detection of unexpected dialogs/focus shifts; fixes browser fragility via native Playwright `1.60.0` capabilities already installed; supports incremental P0–P4 rollout.
- **Cons:** Requires maintaining a shared `PerceptionService` and low-level Win32 hook thread cleanly across startup/shutdown.

### Option D — Realtime End-to-End Audio+Video Model Loop (Freefall `LiveAgent` Style)
Stream continuous mic audio + `<=1 fps` desktop video to a cloud bidirectional multimodal WebSocket (`Gemini Live` / `OpenAI Realtime`) as the primary assistant loop.
- **Pros:** Lowest conversational-to-visual latency for informal desktop guidance.
- **Cons:** **Unacceptable for SAM:** streams raw screen pixels continuously to cloud (violating local-first privacy), incurs continuous video token billing, lacks offline operation (NPU Whisper + GPU Qwen3-4B), and bypasses SAM's deterministic `MainAgent -> Planner -> ToolCallingLayer -> ApprovalManager` authorization model.

---

## 3. Multi-Criteria Comparison Matrix

| Criterion | Option A (Minimal) | Option B (Vision-First) | Option C (Structured Hybrid + Local Perception) | Option D (Realtime Cloud Stream) |
| :--- | :---: | :---: | :---: | :---: |
| **Task Reliability (Web & Desktop)** | Medium | Low–Medium | **High** | Medium |
| **Unfamiliar Website Generalization** | Medium–High | Medium | **High** | Medium |
| **Autonomous Recovery** | Medium | Medium | **High** | Medium |
| **Safety & Deterministic Auth** | High | Medium | **High** | Low |
| **Privacy (Local-First)** | High | Low–Medium | **High** | Very Low |
| **Latency** | Medium | High (VLM/step) | **Low–Medium** | Low (cloud) |
| **Token Efficiency** | High | Very Low | **High** | Very Low |
| **Local CPU/RAM/GPU Overhead** | Lowest | High (local VLM/YOLO) | **Low–Moderate** | Low local / High net |
| **Compatibility with SAM** | High | Low (rewrites browser) | **Very High** | Very Low (replaces voice & orch) |
| **Regression Risk** | Low | High | **Low (incremental flags)** | Extreme |

---

## 4. Decision & Rationale

**Decision:** Adopt **Option C — Structured-First Hybrid Architecture with Shared Continuous Local Perception and Event-Driven Visual Fallback**.

**Evidence-Backed Reasons:**
1. **Empirical Model Evidence (`phase16re2r2`):** SAM's local `Qwen3-4B-Instruct-2507` achieved `100% (8/8)` accuracy when supplied clean, bounded semantic DOM state—proving structured DOM/AX representation beats pixel-only VLM loops on accuracy, latency, and privacy.
2. **Zero-Dependency Browser Leverage:** SAM's `playwright==1.60.0` already includes `aria_snapshot(mode="ai", boxes=True)`, `aria-ref=`, and `scale="css"`, providing an immediate reliability boost once `dom_analyzer.py` stops discarding `[ref=...]`.
3. **Freefall & UFO Complementarity:** Freefall's `ChangeGate` + `FrameRing` + `WH_KEYBOARD_LL`/`WH_MOUSE_LL` + cached `WinAx` (`IsPassword`) solve continuous local awareness and OS safety cleanly in Python/Win32 without porting Freefall's realtime cloud streaming; UFO's `PrintWindow` and `PromptSanitizer` harden Windows capture and prompt boundaries without adopting UFO's step-by-step PNG/VLM loop.

---

## 5. Consequences & Required Owner Approvals

### Positive Consequences
- All existing security guarantees (`BaseTool.execute`, `ApprovalManager`, `PermissionManager`, `TaskStateStore`) remain untouched and enforced before every browser or desktop mutation.
- Perception can be built and benchmarked read-only in **Phase P0** (`SAM_ENABLE_CONTINUOUS_PERCEPTION`) before exposing desktop click/type tools in **Phase P3**.

### Negative / Managed Consequences
- Adds one lightweight capture library (`mss`, `MIT`) if approved over `PIL.ImageGrab`.
- Requires careful shared GPU/RAM orchestration (`providers/resource_manager/`) if a local VLM is loaded alongside `Qwen3-4B`.

### Decisions Needed Before Phase P0 Begins
1. Confirm default capture policy (opt-in task-scoped vs. opt-in continuous).
2. Confirm `mss` (`MIT`) addition for Phase P0.
3. Confirm Tier 4 visual fallback preference (local VLM vs. WinRT OCR + privacy-gated Gemini).
4. Confirm Phase P3 desktop tool exposure (`desktop.observe/click/type/hotkey`) and Phase P4 MCP deferral.
