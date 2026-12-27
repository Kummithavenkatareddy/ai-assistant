# Audio Integration Hotfix — 05. Regression and Owner Retest

## 1. Single Clean Combined Backend Regression Run (`AGENTS.md` §5)

Executed in **ONE** clean run after all final source modifications (zero failures, zero skips):

```powershell
python -m pytest tests/ui/ tests/safety/ tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py tests/perception/test_v2a_integrated_app.py tests/perception/test_v2_closure_postconditions.py -q --tb=short
```

Result: **`94 passed in 69.39s`**

| Suite / File | Tests | Result |
|---|---:|---|
| `tests/architecture/test_architecture_rules.py` | 18 | PASS |
| `tests/perception/test_v2_closure_postconditions.py` | 2 | PASS |
| `tests/perception/test_v2a_integrated_app.py` | 4 | PASS |
| `tests/safety/test_safety_concurrency_and_execution_gates.py` | 10 | PASS |
| `tests/safety/test_safety_contracts_and_killswitch.py` | 7 | PASS |
| `tests/safety/test_windows_input_arbiter_and_security.py` | 6 | PASS |
| `tests/services/test_voice_session.py` | 16 | PASS (incl. hardened `test_17` virtual-cable rejection!) |
| `tests/ui/test_floating_dock.py` | 5 | PASS |
| `tests/ui/test_permission_centre.py` | 4 | PASS |
| `tests/ui/test_v3b_annotations_and_lifecycle.py` | 4 | PASS |
| `tests/ui/test_v3c_launcher_tray_and_integration.py` | 6 | PASS |
| `tests/ui/test_launcher_readiness_hotfix.py` | 4 | PASS |
| `tests/ui/test_v3c1_fixes.py` | 4 | PASS |
| `tests/ui/test_audio_integration_hotfix.py` | 4 | PASS |
| **Total** | **94** | **94 passed (single clean run)** |

## 2. Shortest Physical Audio Retest Procedure

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

Keep the React dashboard **closed** initially:
1. Right-click blue `S` tray icon → **Microphone Settings** (opens **Native Audio Diagnostics & Test** panel).
2. Verify:
   - `Effective mode: BACKEND_MIC | Runtime mode: BACKEND_MIC (consistent=True)`
   - `Output: Headphones (OnePlus Buds 4) (Windows DirectSound, 44100 Hz)` (or your active Windows default output!)
3. Click **Test Speaker (Tone)** → confirm you **hear the 440 Hz beep** clearly.
4. Click **Test SAM Voice** → confirm you **hear Kokoro speak** `"Sam native audio output test complete."` with **zero `PLAYBACK_ACK_TIMEOUT`**.
5. Click the floating dock **microphone icon** → speak `"Hey Sam"` → watch the live input-level meter jump (`zero_warn=False`, `frames_arriving=True`) and confirm Whisper transcribes + SAM answers audibly!
6. Click the dock **microphone icon** again → confirm it mutes cleanly.

## 3. Release Gates

- `SAM_VISUAL_ESCALATION_ENABLED=0`, cloud vision disabled.
- **`PHYSICAL_SAFETY_PENDING`**, physical owner speech, and physical audibility confirmation remain pending owner execution.
- **`V2-B` public website autonomous testing remains `BLOCKED`**.
