# 08 — Incremental Implementation Roadmap

**Investigation Date:** 2026-12-16  
**Constraint:** Zero big-bang rewrites. Preserve SAM's canonical pipeline (`UnifiedInputPipeline -> MainAgent -> Orchestrator -> PlannerAgent -> DeterministicScheduler -> ExecutionAgent -> ToolCallingLayer -> BaseTool -> VerifierAgent`). Security fundamentals are embedded from Phase P0.  

---

## 1. Smallest Useful Proof of Concept (Phase P0)

**Objective:** Fix SAM's broken local vision path, unlock Playwright `1.60.0` native `aria-ref=` + `scale='css'`, and stand up an **independent, read-only local `PerceptionService` PoC** (local `mss` capture + `ChangeGate` + `FrameRing` + privacy/app-exclusion gate + `Esc x 2` kill switch) **without yet wiring autonomous desktop clicking**.

This lets the team validate continuous capture overhead (`<5%` CPU, RAM stability), change gating accuracy, privacy blocking, and Playwright `aria-ref` reliability independently before touching `DesktopTools` or `AgentHarness`.

---

## 2. Staged Phase Plan (P0–P4)

### Phase P0 — Perception Foundation, Bug Fixes & Security Primitives (PoC)
- **Objective:** Establish `PerceptionService` (`FrameRing` + `ChangeGate` + `mss`), fix `VisionManager` unreachable local-vision bug, wire `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` on `WindowsCursorOverlay`, and add basic `WH_KEYBOARD_LL`/`WH_MOUSE_LL` emergency kill switch (`Esc x 2`).
- **Existing Modules Affected:**
  - [core/vision_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/vision_manager.py) (fix unreachable lines `147–168` in `_analyze_with_local_model`)
  - [capabilities/browser/drivers/windows_cursor_overlay.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/windows_cursor_overlay.py) (add `WDA_EXCLUDEFROMCAPTURE`)
  - [bootstrap/composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py) & [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py) (optional `PerceptionService` lifecycle)
- **New Modules Required:**
  - `contracts/perception.py` (`EnvironmentSnapshot`, `FrameMetadata`, `PrivacyClassification`)
  - `perception/gate.py` (`ChangeGate`, `diff_box`), `perception/ring.py` (`FrameRing`), `perception/capture.py` (`MssCapturer` + `PrintWindow` window capture), `perception/privacy.py` (app/title exclusions), `perception/service.py` (`PerceptionService`)
  - `security/input_arbiter.py` (`KillSwitch` + `WH_KEYBOARD_LL`/`WH_MOUSE_LL` hook thread)
- **Dependencies:** `mss` (`MIT`, lightweight pure Python/ctypes) — optional fallback to `PIL.ImageGrab` if absent. Zero new ML models.
- **Security Requirements:** Capture **opt-in/paused by default**; zero disk writes; `SENSITIVE_APP` pauses capture immediately; `Esc x 2` trips global `CancellationToken`.
- **Acceptance Criteria:**
  1. Static screen drops `>95%` duplicate frames while updating `verified_t`.
  2. Opening a blocked app (`keepass`/`1password`/mocked sensitive window) forces `privacy_class="EXCLUDED"` and clears/holds `FrameRing`.
  3. `Esc` twice within `1s` cancels an active mock task in `<100 ms`.
  4. `VisionManager._analyze_with_local_model` returns `LOCAL_VISION_SUCCESS` / `LOCAL_VISION_NO_RESULT` properly in unit tests.
- **Regression Tests:** `T1/T2` unit tests for `PerceptionService`, `VisionManager`, `KillSwitch`; `T3` `test_architecture_rules.py`, `test_contract_integrity.py`.
- **Rollback Strategy:** Feature-flag `SAM_ENABLE_CONTINUOUS_PERCEPTION=0` (default off until P1 verified); revert P0 modules with zero impact on existing browser/voice flows.
- **Estimated Complexity:** **Low–Medium** (3–4 focused PRs).

---

### Phase P1 — Playwright Native `aria-ref` + Modal Race + `scale='css'` Browser Upgrade
- **Objective:** Eliminate SAM's DOM/locator split by using installed `playwright==1.60.0` `aria_snapshot(mode="ai", boxes=True)` + `page.locator("aria-ref=...")`, distillation, `waitForCompletion`-style XHR/fetch tracking, and `scale="css"` screenshots for `VisualFallbackResolver`.
- **Existing Modules Affected:**
  - [capabilities/browser/drivers/dom_analyzer.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/dom_analyzer.py) (stop stripping `[ref=...]` at line 354; retain `aria_ref`, `boxes=True`, and distill redundant wrapper generics cleanly)
  - [capabilities/browser/generic_engine.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/generic_engine.py) (resolve `aria-ref=` first with connected/epoch check, fall back to semantic locators; pass `scale="css"` in `screenshot()`; adopt Playwright `waitForCompletion` settle + `raceAgainstModalStates`)
  - [capabilities/browser/context_builder.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/context_builder.py) (add `<untrusted_observation>` fence sanitization per `PromptSanitizer`)
  - [capabilities/browser/task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py) (fix targetless `PRESS_KEY('Escape')` routing gap observed in `B3` redBus trace)
- **Prerequisites:** Phase P0 (`contracts/perception.py` optional snapshot integration).
- **Security Requirements:** Never allow `force=True` on occluded clicks; keep `aria-ref` strictly transient (`epoch`-bound); keep `assess_browser_privacy` before any screenshot capture.
- **Acceptance Criteria:**
  1. `B1` Wikipedia + follow-up, `B2` readonly delayed portal, and nested-iframe fixture pass with `<= 8,000` char prompts and zero `AMBIGUOUS_TARGET` regressions.
  2. Native `alert`/`confirm`/`filechooser` interrupts immediately without stalling.
  3. `scale="css"` visual fallback coordinates align 1:1 with `page.mouse.click(x, y)` at `125%` and `150%` Windows DPI scaling.
- **Regression Tests:** All `tests/execution/test_phase16*` suites (`T2`) + `test_browser_session_ownership.py` + `T3` security tests.
- **Rollback Strategy:** Toggle `SAM_USE_PLAYWRIGHT_ARIA_REF=0` to revert to `obs_N_eK` CSS/role fallback.
- **Estimated Complexity:** **Medium**.

---

### Phase P2 — Shared `EnvironmentSnapshot` & Event-Driven Context Integration
- **Objective:** Merge `DesktopContextManager` (`1s` metadata poll) with `PerceptionService` (`FrameRing` + `ChangeGate` + browser tab state) into a unified `SharedEnvironmentState` provider consumed by `ContextAssembler`, `PlannerAgent`, `BrowserTaskManager`, and `VerifierAgent`.
- **Existing Modules Affected:**
  - [core/desktop_context_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/desktop_context_manager.py) (become a lightweight event/metadata producer feeding `PerceptionService`, replacing duplicate `VisionManager.invalidate_cache()` calls)
  - [interaction/context/assembler.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/context/assembler.py) (inject bounded `EnvironmentSnapshot` summary into `DecisionContext`)
  - [agents/verifier_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/verifier_agent.py) (read `EnvironmentSnapshot` + post-action `FrameRing` delta as read-only evidence)
- **New Modules Required:** `perception/state_store.py` (`SharedEnvironmentState`), `perception/triggers.py` (event trigger classifier: window switch, `diff_frac >= 0.02`, modal pop-up).
- **Security Requirements:** Enforce `PromptSanitizer` fencing on `window_title` / `browser_url` / `semantic_elements` before entering `PlannerContext` or `ExecutorContext`; strip query secrets from `browser_url`.
- **Acceptance Criteria:**
  1. Mid-execution unexpected OS/browser dialog triggers `needs_replan` / recovery within `<500 ms` without waiting for a 3.5s click timeout.
  2. Idle CPU usage remains `<3%` and `Qwen3-4B` is **never** invoked on background heartbeats.
- **Regression Tests:** `T2` context/orchestration/verifier tests + `T3` `test_architecture_rules.py` & `test_contract_integrity.py`.
- **Rollback Strategy:** Fall back to `DesktopContextManager` legacy dict in `ContextAssembler`.
- **Estimated Complexity:** **Medium**.

---

### Phase P3 — Hardened Desktop Hybrid Execution (`WinAx` + Virtual Cursor + Local Visual Fallback)
- **Objective:** Expose safe, capability-gated desktop tools (`desktop.observe`, `desktop.click`, `desktop.type`, `desktop.hotkey`) through `ToolRegistry` + `ToolCallingLayer` + `ApprovalManager` using upgraded cached UIA (`TreeScope_Subtree` + `IsPassword` guard), `PrintWindow` window capture, tagged `SendInput` (`EVENT_TAG`), user-takeover preemption, and unified Win32 virtual cursor visualization.
- **Existing Modules Affected:**
  - [bootstrap/capabilities.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/capabilities.py) (register new desktop tools & verifiers)
  - [capabilities/desktop/uia.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/uia.py), [capabilities/desktop/tools.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/tools.py), [capabilities/desktop/capability.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/capability.py), [capabilities/desktop/verification.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/verification.py)
  - Relocate [capabilities/browser/drivers/windows_cursor_overlay.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/windows_cursor_overlay.py) -> `execution/visualization/windows_overlay.py`
  - [security/permission_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py) (risk policies for `desktop.click`/`type`/`hotkey`, password/elevated/system window protection)
- **Prerequisites:** Phases P0, P1, P2.
- **Security Requirements (Mandatory):**
  - `desktop.type` / `desktop.hotkey` on `cmd`/`powershell`/admin windows or password fields **blocked or `CONFIRMATION_REQUIRED`**.
  - Foreground HWND + process `start_time` verified right before `SendInput`.
  - Physical user mouse/keyboard input (`!SAM_EVENT_TAG`) immediately interrupts execution (`USER_TAKEOVER`).
  - `desktop.click`/`type` require `expected_obs_id` + `expected_epoch`.
- **Acceptance Criteria:**
  1. Operate an unfamiliar native Windows app (e.g., Calculator / Notepad / Settings dialog) end-to-end via UIA patterns without mouse hijacking, plus visual fallback when UIA omits a label.
  2. Virtual cursor aligns accurately over target UIA bounds and does not appear in `FrameRing` captures (`WDA_EXCLUDEFROMCAPTURE`).
  3. Physical user mouse move/click interrupts the desktop task cleanly within `<100 ms`.
- **Regression Tests:** `T2` desktop/visualization tests + `T3` `test_security_*`, `test_approval_manager_*`, `test_architecture_rules.py`.
- **Rollback Strategy:** Unregister `desktop.click`/`type`/`hotkey`/`observe` in `bootstrap/capabilities.py` (keeps `open_app`/`window_control`/`media_control` intact).
- **Estimated Complexity:** **High**.

---

### Phase P4 — Optional MCP Tool Bridge & Local Visual/OCR Tuning (Evaluate After P3)
- **Objective:** Evaluate adding a lightweight `fastmcp` client adapter inside `capabilities/mcp/` (strictly routed through `ToolCallingLayer` + `PermissionManager` + `ApprovalManager`, never bypassing SAM security) and optional local `WinRT OCR` / `Qwen2.5-VL-int4-ov` (managed by `providers/resource_manager/`) if P3 benchmarks still show unlabeled-control gaps.
- **Complexity:** **Medium** (deferred until P1–P3 empirical metrics justify it).
