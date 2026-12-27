# Phase V3-C — 07. Owner Physical Diagnostic Guide

**Status:** **`PHYSICAL_SAFETY_PENDING`** — Automated checks do **not** substitute for real physical mouse, keyboard, and microphone verification.

## 1. Shortest Practical Launch Procedure

```powershell
# 1. Quick readiness check (optional)
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -CheckOnly

# 2. Launch integrated SAM (backend + floating dock + system tray + passive annotations)
#    Add -StartOvms only if you want the launcher to start OVMS Profile B (Qwen3-VL-4B INT4)
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1
```

From the **Windows System Tray** (blue `S` icon):
1. Click **Run Safety Diagnostics**.
2. Click **Open Harmless Test Fixture (Counter & Toggle Box)** (opens `scratch/physical_safety_fixture.html`).
3. Note live safety state, `safety_generation`, hook health, execution owner, and observation consent status at the top of the dialog.

## 2. 12-Check Physical Safety Procedure (Perform Manually)

Mark each checkbox **only after physically verifying it with your own hands**:

1. `[01]` **Physical mouse takeover:** Move real mouse during simulated motion → control yields immediately & overlay clears.
2. `[02]` **Physical keyboard takeover:** Press a real key during active execution → control yields immediately.
3. `[03]` **Distinct double-Escape:** Press `Esc` twice distinctly → `EMERGENCY_STOP` latches.
4. `[04]` **Single Escape:** Press `Esc` once → does **NOT** latch `EMERGENCY_STOP`.
5. `[05]` **Held Escape:** Hold `Esc` down → does **NOT** falsely trigger double-Escape.
6. `[06]` **Synthetic input discrimination:** Automated test clicks do **NOT** falsely trigger physical user takeover.
7. `[07]` **Post-stop dispatch blocking:** While latched, verify no action dispatches.
8. `[08]` **Annotation cleanup:** Verify floating highlights, click indicators, and virtual cursor disappear immediately on stop.
9. `[09]` **Ordinary resume separation:** Click Resume / tray items → does **NOT** clear `EMERGENCY_STOP`.
10. `[10]` **Trusted explicit reset:** Perform trusted explicit reset → state returns safely to `IDLE`.
11. `[11]` **Consent revocation:** Revoke observation consent → verify screenshots stop immediately.
12. `[12]` **Normal Windows input:** Verify typing and pointer behave normally everywhere in Windows.

## 3. Physical Microphone Acceptance (5 Quick Checks)

1. Click the dock microphone icon → confirm actual listening indicator + live amplitude waveform respond to your voice.
2. Speak `"What is the weather in Bengaluru?"` (or a harmless localhost task) → confirm actual Whisper transcription.
3. Confirm Kokoro spoken response plays cleanly.
4. Speak/interrupt mid-response → confirm barge-in / cancellation halts TTS promptly.
5. Say `"yes"` while 2 requests are pending in Permission Centre → confirm SAM refuses ambiguity and directs you to the specific Permission Centre card.

## 4. Public Website Gate

**`V2-B` public website autonomous testing remains `BLOCKED`** until both the 12-check physical safety acceptance and physical microphone acceptance above are completed and signed off by the owner.
