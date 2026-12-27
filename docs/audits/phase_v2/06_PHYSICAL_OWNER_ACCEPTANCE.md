# Phase V2 — Physical Owner Safety Acceptance

**Status:** **`PHYSICAL_SAFETY_PENDING`**  
**V2-B Public Third-Party Website Transfer:** **`BLOCKED`** until owner completes and signs off all 12 physical hardware checks below.

## Ready-to-Use Harmless Local Diagnostic Fixture
Open [scratch/physical_safety_fixture.html](file:///c:/Users/kvred/projects/ai-assistant/scratch/physical_safety_fixture.html) (harmless `Counter +1` and `Toggle Box` page) locally in Chrome. Do **NOT** open banking, email, or third-party websites.

- **Software Base Revision:** `a3600c8` (with Phase V1/V1.1/V1.2/V2-readiness/V2-A uncommitted working-tree changes)
- **Required Safety Settings:** `SAM_VISUAL_ESCALATION_ENABLED=0`, `SAM_ALLOW_CLOUD_FALLBACK=0`, `SAM_ALLOW_CLOUD_INFERENCE=0`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`, `SAM_BROWSER_EXECUTION_MODE=structured` (or controlled `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=1` with localhost-only consent)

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

**Zero fabricated evidence:** Automated unit/simulation tests do NOT satisfy this gate.

**Owner Sign-Off:** *(pending — none recorded)*  
**Test Date:** *(pending)*
