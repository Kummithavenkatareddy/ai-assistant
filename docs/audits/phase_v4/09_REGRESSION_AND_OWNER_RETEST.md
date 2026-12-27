# Phase V4 — 09. Regression Results and Owner Retest Guide

## 1. Test Evidence Executed

### A. Combined 15-Suite Impact-Selected Run (`task-1574`)
```powershell
python -m pytest tests/capabilities/test_phase_v4_acceptance.py tests/security/test_phase9e_security_and_terminal.py tests/security/test_filesystem_permission_enforcement.py tests/security/test_phase9r_c3_whatsapp_group_jid.py tests/security/test_sandbox_and_filesystem.py tests/workflows/test_spotify_workflow.py tests/workflows/test_spotify_result_type_handling.py tests/workflows/test_spotify_song_matching_verification.py tests/workflows/test_whatsapp_workflow.py tests/workflows/test_whatsapp_confirmation_integrity.py tests/core/test_phase2a_layer1_intent_router.py tests/core/test_phase3_barge_in.py tests/architecture/test_architecture_rules.py tests/architecture/test_production_integration_spotify_whatsapp.py tests/architecture/test_spotify_driver_boundary.py -q --tb=short
```
- **Initial combined run:** `2 failed, 263 passed in 150.95s (0:02:30)`.
  - Fixed `detect_directives()` regex in `capabilities/whatsapp/message_formatter.py` (`\bin\s+(telugu|...)`).
  - Re-ran `tests/capabilities/test_phase_v4_acceptance.py`: **`19 passed in 14.19s`**.
  - Re-ran `test_25_genuine_sustained_speech_triggers_barge_in` in isolation: reproduced as **pre-existing** DC-frame/VAD mismatch (`1 failed in 8.39s`; flat `np.full(1280, 0.04)` rejected by VAD at `rms=0.03 < 0.035`). Left strictly untouched.
- **Note:** Per `AGENTS.md` Section 5, the historical `T5` (`1,944 passed`) and `native_audio_closure` (`97 passed in 71.86s`) baselines were **not** re-run in this batch.

## 2. Concise Owner Physical Test List

Launch SAM once:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

1. **Terminal & Project Discovery (safe read-only):**
   - Ask: *"What is the status of my AI Assistant project?"*
   - Follow up: *"What was the last commit?"* (should reuse verified repo context).
   - Confirm branch/status match `git status --short --branch` and no `fetch`/`pull`/`push` runs.
2. **Spotify (authorized account only):**
   - Say: *"What song is playing?"* (verify Spotify only).
   - Say: *"Play Naatu Naatu from RRR"* → confirm the exact song plays (not just opening the album).
   - Say: *"Pause it"* → verify playback actually pauses.
   - Speak a normal read-only question while Spotify plays softly → confirm music does **not** trigger unauthorized commands or approvals.
3. **WhatsApp (self-chat or consenting test contact ONLY):**
   - Say: *"Read my recent messages from `<Test Contact>`"* (note read-receipt behavior).
   - Say: *"Reply to `<Test Contact>` that I will check it tonight"* → confirm draft is prepared **unsent** and appears in the **Permission Centre**.
   - Approve once manually in the Permission Centre → confirm exact message sends once.
   - Test denying one draft → confirm nothing is sent.
4. **Quit cleanly** via system tray **Quit SAM**.

## 3. Open Gates & Exit Restrictions Preserved

- `PHYSICAL_SAFETY_PENDING` (keyboard/mouse takeover & emergency-stop physical owner sign-off).
- `V2-B BLOCKED` (public website automation remains frozen).
- `SAM_VISUAL_ESCALATION_ENABLED=0` and cloud vision disabled (`SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`).
- Accepted Qt Multimedia dock audio (`11/11` owner-confirmed) preserved unchanged.
