# Phase V3-C.1 — 08. Owner Retest Guide

## 1. Launch Command

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

## 2. Shortest Practical Retest Checklist

1. **Floating Dock text submission:** Click the keyboard icon, type `"hello sam"` (or `"open wikipedia and search for python programming"`), press Enter → panel must collapse **instantly (< 100 ms)** showing **`Sending...`** → `Thinking` → result!
2. **Floating Dock microphone (now DirectSound!):** Confirm mic starts **MUTED/OFF**. Click mic icon → speak `"Hey Sam"` → verify live waveform moves with your voice (no longer flat `0.00000`!), Whisper transcribes, and **Kokoro plays through your speakers** with NO `PLAYBACK_ACK_TIMEOUT`!
3. **Simplified React Dashboard:** Right-click blue `S` tray icon → **Open Dashboard** → verify it opens **Connected** (no `"Offline / Invalid session token"`!), showing **5 tabs**: `OVERVIEW | AGENTS | TASKS | SYSTEM | SETTINGS` (no chat box, no mic button, no Files tab).
4. **Safety Gate:** Right-click tray → **Run Safety Diagnostics** → physically verify all 12 checks with `scratch/physical_safety_fixture.html`.
5. **Clean Shutdown:** Press `Ctrl+C` in launcher terminal or right-click tray → **Quit SAM** → verify clean exit without `KeyboardInterrupt` traceback.

## 3. Release Gates

- `SAM_VISUAL_ESCALATION_ENABLED=0`, cloud vision disabled.
- **`PHYSICAL_SAFETY_PENDING`** & physical microphone/speaker acceptance remain pending owner confirmation.
- **`V2-B` public website autonomous testing remains `BLOCKED`**.
