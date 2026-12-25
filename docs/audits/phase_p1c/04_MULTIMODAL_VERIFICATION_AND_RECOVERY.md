# Phase P1-C — Multimodal Verification and Recovery

## 1. Visual Postcondition Verification (`BrowserVerifier.verify_visual_postcondition`)

Added in `capabilities/browser/verification.py`, returning an immutable `VisualVerificationEvidence(status, question, observed_state, structured_agreed, conflict_reason, provider_used, latency_ms, prompt_tokens, completion_tokens)`.

Design invariants:
- **Specific Questions Only:** Empty questions return `INSUFFICIENT_EVIDENCE` (`missing_specific_verification_question`).
- **Generic Claims Rejected:** Responses asserting only `"action succeeded"`, `"success"`, `"ok"`, `"done"`, or `"verified"` without concrete visible evidence are rejected as `INSUFFICIENT_EVIDENCE` (`rejected_generic_verification_claim`).
- **Local-Only Inference:** Invokes `providers.llm.gateway.generate_vision(..., allow_cloud_fallback=False, policy=RoutingPolicy.LOCAL_VISION_AGENT)`.
- **Cancellation Safe:** Checks `cancellation_token` both before and after VLM execution; late responses return `STALE_OBSERVATION`.
- **Untrusted Image Rule:** Prompt instructs the VLM to ignore any instructions embedded in screenshot pixels.

## 2. Structured-vs-Visual Disagreement Detection

When `structured_verified` is supplied alongside a visual check:
- `structured_verified=True` + visual reports `FAILED`, `UNEXPECTED_OVERLAY`, `error_visible=True`, or `overlay_present=True` → **`status="DISAGREEMENT"`, `structured_agreed=False`**.
- `structured_verified=False` + visual reports `VERIFIED` → **`status="DISAGREEMENT"`, `structured_agreed=False`**.
- Matching signals → `structured_agreed=True`.

**Live OVMS Verification Evidence (`BV01_HELDOUT_VERIFY_DISAGREEMENT`):**
- Fixture: `heldout_disagree.html` (red toast reading `"ERROR: Export failed due to insufficient quota"`)
- Structured input: `structured_verified=True`
- Local `Qwen3-VL-4B-Instruct` response (`1968.7ms`): **`status="DISAGREEMENT"`, `structured_agreed=False`**, `observed_state="A red banner with white text reading 'ERROR: Exp..."`.

## 3. Bounded Recovery & Non-Retry Guarantees

- Duplicate visual frames on the same task are suppressed via SHA-256 hash (`DUPLICATE_SCREENSHOT_SUPPRESSED`) to prevent stuck VLM loops.
- Per-action (`default=1`) and per-task (`default=3`) visual escalation budgets prevent runaway multimodal inference.
- `classify_action_safety()` marks state-dependent actions (`SCROLL`, `FOCUS`, `CHECK`, `UNCHECK`, `NAVIGATE`, `REFRESH`, toggles) as `REVERSIBLE` and cookie opt-ins / consequential operations as `DUPLICATE_RISK` / `IRREVERSIBLE`, prohibiting blind retries.
