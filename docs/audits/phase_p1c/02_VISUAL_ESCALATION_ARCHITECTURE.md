# Phase P1-C — Selective Visual Escalation Architecture

## 1. Preserved Core Architecture

Phase P1-C introduces **zero** new LLM agents, schedulers, browser frameworks, capture loops, or model servers. All visual capabilities integrate cleanly into existing SAM boundaries:

- **Contracts:** `contracts/browser.py` (stdlib-only immutable `VisualGroundingStatus`, `CoordinateSpace`, `ScreenshotGeometry`, `VisualGroundingRequest`, `VisualCandidateRegion`, `VisualGroundingProposal`, `VisualVerificationEvidence`, plus optional `BrowserAction.visual_metadata` stripping raw image bytes on `to_dict()`).
- **Feature Flags (`config/settings.py`):**
  - `SAM_VISUAL_ESCALATION_ENABLED` (`is_visual_escalation_enabled()`, default **`False` / `0`**). Disabling restores exact P1-B structured-only behavior with zero VLM calls.
  - `SAM_VISUAL_ESCALATION_MAX_PER_ACTION` (default `1`, capped `3`).
  - `SAM_VISUAL_ESCALATION_MAX_PER_TASK` (default `3`, capped `10`).
- **Screenshot Acquisition:** `capabilities/browser/drivers/controller.py` and `capabilities/browser/generic_engine.py` capture `page.screenshot(scale="css")` strictly **in memory** (`bytes_b64`, `path=None` by default — zero temp files written to disk).
- **Escalation & Grounding:** `capabilities/browser/visual_fallback.py` (`evaluate_visual_escalation`, `is_dom_grounding_insufficient`, `VisualFallbackResolver`, `transform_visual_coordinates`, `validate_visual_action_freshness`).
- **Decision / Execution / Validation / Verification:**
  - `capabilities/browser/decision_engine.py` passes `engine`, `task_id`, `safety_generation`, `cancellation_token`, and escalation budgets into `VisualFallbackResolver` strictly when `evaluate_visual_escalation()` returns `True`.
  - `capabilities/browser/validator.py` Step `5b` enforces flag enabled, geometry provenance metadata, viewport bounds, tab/safety-generation match, and consequential-target blocking (`CONFIRMATION_REQUIRED`).
  - `capabilities/browser/task_manager.py` tracks `visual_escalations_used`, propagates `visual_metadata`, routes `visual:<x>,<y>` clicks through `engine.click_coordinates(...)` with freshness revalidation, and labels virtual cursor events accurately as `"Visual Coordinate Click"` (never fabricating DOM bounds).
  - `capabilities/browser/verification.py` adds `BrowserVerifier.verify_visual_postcondition(...)` returning `VisualVerificationEvidence`.

## 2. Structured-First Escalation Sequence

```mermaid
flowchart TD
    A[Structured ARIA/DOM Observation] --> B{Structured target sufficient?}
    B -->|Yes| C[Native Locator / Semantic Execution]
    B -->|No| D{Non-escalatable gate?<br/>CAPTCHA / Auth / Permission / E-Stop / Privacy / Cancel}
    D -->|Yes| E[Fail Closed / Request User]
    D -->|No| F{Flag ON & Budget Available?}
    F -->|No| G[No VLM Call - P1-B Behavior]
    F -->|Yes| H[In-Memory CSS Screenshot + Privacy Check]
    H --> I[Local-Only OVMS Qwen3-VL-4B Proposal<br/>Untrusted JSON + Anti-Injection Prompt]
    I --> J{Post-VLM Safety & Cancel Valid?}
    J -->|No| K[Discard Late Result]
    J -->|Yes| L{Strict Validation Passed?<br/>Unique / Interactive / Low-Risk / In-Bounds}
    L -->|No| M[Return AMBIGUOUS / UNSUPPORTED / INSUFFICIENT]
    L -->|Yes| N{elementFromPoint matches unique DOM node?}
    N -->|Yes| O[Click Structured Semantic Element ID]
    N -->|No| P[10-Point Freshness Check -> Coordinate Click]
```

## 3. Non-Escalatable Boundaries

The following never trigger visual escalation:
`PERMISSION_DENIED`, `CANCELLED`, `EMERGENCY_STOP`, `USER_TAKEOVER`, `CAPTCHA_REQUIRED`, `AUTH_REQUIRED`, `AUTHENTICATION_REQUIRED`, `PRIVACY_BLOCKED`, `BLOCKED_PRIVACY`, `SAFETY_BLOCKED`, `SECURITY_MISSING_AUTHORITY`, `CONFIRMATION_REQUIRED`, `TARGET_CLARIFICATION_REQUIRED`.

A ChangeGate pixel change alone never triggers VLM inference.
