# Live Desktop Acceptance — 08. Owner Physical Retest Guide

**Status:** **`READY FOR PHYSICAL RETEST`** — All startup, readiness, Profile B unified routing, microphone default, and dashboard-serving defects found in the owner's first launch have been fixed and verified live.

## 1. Exact Launch Commands (Shortest Path)

```powershell
# Optional: check readiness before launching
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -CheckOnly

# Launch integrated SAM with unified OVMS Profile B (Qwen3-VL-4B-Instruct on Intel Arc GPU)
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

**What you should see:**
1. `[SAM LAUNCHER] Starting OVMS role='unified' on port 8101 (model=Qwen3-VL-4B-Instruct)...` (~8s)
2. `[SAM LAUNCHER] Launching backend (profile=B, audio_mode=BACKEND_MIC, endpoint=http://127.0.0.1:8101/v1)...` (~8–15s warm; up to ~212s cold NPU)
3. `[SAM LAUNCHER] Readiness phase: ready ()`
4. Floating dock pill appears near top center (mic **OFF/MUTED** — privacy-safe!) and blue `S` system tray icon appears.
5. Right-click tray → **Open Dashboard** serves the React dashboard automatically even if `:5173` dev server is closed.
6. Right-click tray → **Quit SAM** cleanly stops owned backend, static dashboard, and owned OVMS `unified` service.

## 2. 12-Check Physical Safety Retest (Tray → Run Safety Diagnostics)

Click **Open Harmless Test Fixture** (`scratch/physical_safety_fixture.html`) and verify physically (all checkboxes start unchecked):
1. `[01]` Healthy keyboard & mouse hooks reported in dialog header.
2. `[02]` Physical mouse takeover yields control immediately.
3. `[03]` Physical keyboard takeover yields control immediately.
4. `[04]` Two distinct Escape presses (< 1s) latch `EMERGENCY_STOP`.
5. `[05]` Single Escape does NOT latch `EMERGENCY_STOP`.
6. `[06]` Held Escape does NOT falsely trigger double-Escape.
7. `[07]` SAM-tagged synthetic input does NOT trigger false takeover.
8. `[08]` Emergency stop blocks new dispatch & ordinary resume.
9. `[09]` Virtual cursor & passive annotations disappear on stop.
10. `[10]` Trusted explicit reset does NOT resurrect cancelled tasks.
11. `[11]` Prior observation consent remains revoked after reset.
12. `[12]` Normal Windows keyboard & mouse behave normally.

## 3. Physical Microphone Retest

1. Confirm dock starts **MUTED/OFF** (no fake waveform!).
2. Click the dock microphone button → verify live waveform responds to your voice.
3. Say `"Hey Sam"` or speak a harmless query → verify Whisper transcription + local `Qwen3-VL-4B-Instruct` reply + audible Kokoro voice.
4. Interrupt mid-speech → verify barge-in stops TTS promptly.
5. Click mic again → verify capture mutes cleanly.

## 4. Release-Gate Note

**`V2-B` public website execution remains `BLOCKED`** until both physical safety and physical microphone retests above are signed off by the owner.
