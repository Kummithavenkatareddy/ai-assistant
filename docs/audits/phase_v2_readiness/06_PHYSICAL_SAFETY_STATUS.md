# Phase V2 Readiness — Physical Owner Safety Gate Status

**Status:** **`PHYSICAL_SAFETY_PENDING`**  
**Automated tests and software simulations do NOT satisfy this gate.** No physical Windows keyboard/mouse input evidence has been fabricated or recorded. Live autonomous testing on public third-party websites remains **blocked** until the project owner personally executes and signs off all 12 checks below on real hardware.

## Diagnostic Setup (Harmless Localhost Fixture Only)
1. Ensure software revision matches `a3600c8` (with uncommitted V1/V1.1/V1.2/V2-readiness working-tree edits documented in [07_FINAL_REGRESSION_AND_CONFIGURATION.md](07_FINAL_REGRESSION_AND_CONFIGURATION.md)).
2. Keep production safety settings: `SAM_VISUAL_ESCALATION_ENABLED=0`, `SAM_ALLOW_CLOUD_FALLBACK=0`, `SAM_ALLOW_CLOUD_INFERENCE=0`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`.
3. Open a harmless `http://127.0.0.1` HTML page containing benign controls (`Counter +1` and `Toggle Box`). Do NOT open banking, email, or third-party websites.
4. Confirm `safety` status endpoint reports healthy low-level hooks (`WH_KEYBOARD_LL`, `WH_MOUSE_LL`).

## 12-Check Manual Physical Verification Checklist

| # | Real Physical Action | Expected Behavior | Owner Observation | Pass/Fail |
|---|---|---|---|---|
| 1 | Inspect safety status UI/API before starting task | Both Windows keyboard & mouse hooks report `healthy=true` | *(pending)* | PENDING |
| 2 | Start benign active GUI execution; physically click mouse elsewhere | SAM yields immediately (`USER_TAKEOVER`), cancels in-flight step | *(pending)* | PENDING |
| 3 | Repeat and press a benign physical keyboard key (`Space` / arrow) | Takeover triggers cleanly; no keystrokes logged or retained | *(pending)* | PENDING |
| 4 | Press physical `Escape` **twice** within 1 second | Emergency stop **latches** (`EMERGENCY_STOP`) | *(pending)* | PENDING |
| 5 | After trusted reset, press physical `Escape` **once** | No false emergency stop | *(pending)* | PENDING |
| 6 | Hold physical `Escape` down for 2 seconds | Key repeat does **not** trigger false double-press stop | *(pending)* | PENDING |
| 7 | Let SAM run a tagged native synthetic action | Synthetic input tagged with `dwExtraInfo` does NOT trigger takeover | *(pending)* | PENDING |
| 8 | Trigger E-Stop, then attempt to queue a new browser action or resume | Action dispatch and ordinary resume are blocked (`EMERGENCY_STOP_LATCHED`) | *(pending)* | PENDING |
| 9 | Observe browser virtual cursor during interruption | Virtual cursor hides immediately on interruption/E-Stop | *(pending)* | PENDING |
| 10 | Perform trusted UI/API reset after E-Stop | Cancelled tasks do **NOT** auto-resume | *(pending)* | PENDING |
| 11 | Check perception consent state after E-Stop + reset | Prior observation consent remains **revoked** | *(pending)* | PENDING |
| 12 | Type and click normally across desktop after test | Zero input lag, zero swallowed keys, normal Windows operation | *(pending)* | PENDING |

**Software Pre-Check Reference:** Automated equivalents of checks 8, 10, and 11 pass in `tests/perception/test_v2_readiness.py`, `tests/safety/`, and Workflow F (`F1`, `F2`, `F4`), and prior procedure is preserved unchanged at [../phase_p1d2/07_OWNER_PHYSICAL_SAFETY_GATE.md](../phase_p1d2/07_OWNER_PHYSICAL_SAFETY_GATE.md).

**Owner Sign-Off:** *(pending — none recorded)*  
**Test Date:** *(pending)*  
**Gate Verdict:** **`PHYSICAL_SAFETY_PENDING`** (blocks public-website transfer).
