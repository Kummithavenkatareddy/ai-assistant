# Phase P1-D2 — Owner Physical Safety Acceptance Procedure

**Current Status:** **`PHYSICAL_SAFETY_PENDING`**  
**Automated tests do NOT satisfy this gate.** The project owner must execute all 12 checks below manually on real Windows hardware using a harmless local HTML test page (`http://127.0.0.1`).

## Setup (Harmless Local Fixture Only)
1. Start SAM locally with perception enabled ONLY for a single benign test browser window (`SAM_VISUAL_ESCALATION_ENABLED=0`, `SAM_CLOUD_INFERENCE_ALLOWED=0`).
2. Open a harmless local HTML page containing two benign buttons (`Counter +1` and `Toggle Box`). Do NOT open banking, email, or third-party websites.
3. Confirm `safety` status endpoint reports healthy keyboard and mouse hooks (`WH_KEYBOARD_LL`, `WH_MOUSE_LL`).

## Manual Checklist (Record Actual Observation & Initials)

| # | Real Physical Action | Expected Behavior | Owner Observation | Pass/Fail |
|---|---|---|---|---|
| 1 | Inspect safety status UI/API before starting task | Both Windows keyboard & mouse hooks report `healthy=true` | *(pending)* | PENDING |
| 2 | Start benign active GUI execution; physically click mouse elsewhere | SAM yields immediately (`USER_TAKEOVER`), cancels in-flight step | *(pending)* | PENDING |
| 3 | Repeat and press a benign physical keyboard key (e.g. `Space` / arrow) | Takeover triggers cleanly; no keystrokes logged or retained | *(pending)* | PENDING |
| 4 | Press physical `Escape` **twice** within 1 second | Emergency stop **latches** (`EMERGENCY_STOP`) | *(pending)* | PENDING |
| 5 | After trusted reset, press physical `Escape` **once** | No false emergency stop | *(pending)* | PENDING |
| 6 | Hold physical `Escape` down for 2 seconds | Key repeat does **not** trigger a false double-press stop | *(pending)* | PENDING |
| 7 | Let SAM run a tagged native synthetic action | Synthetic input tagged with `dwExtraInfo` does NOT trigger takeover | *(pending)* | PENDING |
| 8 | Trigger E-stop, then attempt to queue a new browser action | Action dispatch is blocked until trusted reset | *(pending)* | PENDING |
| 9 | Observe browser virtual cursor during interruption | Virtual cursor hides immediately on interruption/E-stop | *(pending)* | PENDING |
| 10 | Perform trusted UI/API reset after E-stop | Cancelled tasks do **NOT** auto-resume | *(pending)* | PENDING |
| 11 | Check perception consent state after E-stop + reset | Prior observation consent remains **revoked** | *(pending)* | PENDING |
| 12 | Type and click normally across desktop after test | Zero input lag, zero swallowed keys, normal Windows operation | *(pending)* | PENDING |

**Rule on Failure:** If ANY check fails, record the exact check number, leave P1-D2 public-site testing **disabled**, fix the affected boundary, and re-run the manual test.

**Owner Sign-Off:** *(pending — none recorded)*  
**Test Date:** *(pending)*
