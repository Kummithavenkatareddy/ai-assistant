# Native Audio Closure — 06. Regression Suite and Owner Retest Guide

**Date:** 2026-12-27  
**Base Commit:** `a3600c8` (all edits uncommitted; zero commits, resets, stashes, or pushes)

---

## 1. Combined Offline/Integration Regression Result (Single Clean Run)

Command executed (`task-1456`):

```powershell
python -m pytest tests/ui/ tests/safety/ tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py tests/perception/test_v2a_integrated_app.py tests/perception/test_v2_closure_postconditions.py -q --tb=short
```

Result: **`97 passed in 71.86s (0:01:11)`** (exit code `0`, zero failures, zero skips, zero errors).

Test fix included in this batch:
- [`tests/ui/test_dock_audio_transport.py`](../../../tests/ui/test_dock_audio_transport.py): changed `QCoreApplication` to `QtWidgets.QApplication` in `test_dock_speaker_playback_sam2_orders_and_acks_after_completion` so subsequent `QWidget` tests (`FloatingDockWindow`) share a valid Qt GUI application instance within the same pytest process.

---

## 2. Historical Evidence Kept Separate

Per `AGENTS.md` Section 5 (impact-based testing policy):
- The full offline backend regression (`T5`, historical `1,944 passed` baseline in `scratch/pytest_9f_final.xml`) was **not** re-run for this audio/dock closure batch.
- The 97-test suite above covers only the impacted UI, safety, architecture invariants, voice session, and V2-A/V2 closure integration modules.
- No frontend files were modified in this milestone; the prior V3-C.1 frontend build/Vitest evidence (`13/13 files, 81/81 passed`, Vite `2.62s`) remains historical context.

---

## 3. Shortest Owner Physical Retest Steps

### Step A — Fast Standalone Audio Hardware Check (No OVMS / No Models)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -AudioDiag
```

1. Confirm the **Audio Diagnostics** dialog opens immediately with Microphone and Speaker dropdowns defaulting to **Follow Windows Default**.
2. In a quiet room, click **Test Microphone**:
   - Confirm **`dup=0`** and live level stays near the noise floor (not stuck/looping around `0.24..0.31`).
   - Speak normally and verify the level rises with your voice and settles back when silent.
3. Click **Test Speaker (Tone)** and verify you **physically hear** the test tone on your current Windows default output (laptop speakers or connected Bluetooth earbuds).
4. Optional: switch the Windows default input or output device (e.g., connect/disconnect Bluetooth earbuds) and verify the dialog reflects the updated endpoint without restarting SAM.
5. Close the dialog when done.

### Step B — Full Integrated SAM Application Launch

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

1. Confirm the floating dock appears with **flat/calm waveform** while idle/muted or in a quiet room.
2. Click the dock microphone button once:
   - Confirm immediate transition to listening with **no `"I'm here"` spoken ack** delaying capture or triggering barge-in.
   - Confirm waveform bars stay flat in silence and animate strictly when you speak.
3. Speak a simple command (e.g., `"What time is it?"` or `"Hello SAM"`) and verify:
   - Accurate transcription (no looping DirectSound hallucinations like `"I'm sorry."` / `"BOOM"`).
   - **Physically audible** Kokoro spoken response via the active Windows default output device.
4. Click **Test SAM Voice** (from tray **Microphone Settings** / Audio Diagnostics) if needed to isolate Kokoro TTS playback.
5. Optional: change Windows default output device (e.g., earbuds ↔ speakers) and verify SAM follows it automatically without restart.
6. Quit cleanly via system tray **Quit SAM**.

---

## 4. Remaining Open Gates (Not Claimed Passed)

- **Physical audio acceptance (`AUDIO_FIXED`):** **Pending** — requires owner confirmation of real speech recognition and physically audible startup greeting/responses on their hardware.
- **Physical safety acceptance (`PHYSICAL_SAFETY_PENDING`):** **Pending** — keyboard/mouse takeover and emergency-stop physical owner sign-off remain open.
- **Public website testing (`V2-B`):** **`BLOCKED`** — remains gated until physical owner safety acceptance is completed.
- **Feature flags kept disabled:** `SAM_VISUAL_ESCALATION_ENABLED=0`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`.
