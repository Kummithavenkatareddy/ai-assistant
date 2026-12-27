# Live Desktop Acceptance — 04. Dock Microphone and Audio Ingress

## 1. Root Cause of Premature `MIC_STATUS_CHANGED status=ON`

In `services/audio/audio_input_runtime.py`:
- Line `59` previously defaulted `self._listening_enabled = True`.
- Line `313` in `CLIENT_INGRESS` mode previously set `listening=True` and emitted `streaming=True` even when **zero** frontend audio ingress client had connected.
- `services/assistant_manager.py:313` previously hardcoded `CLIENT_INGRESS` whenever `--no-server` was absent, leaving the standalone PySide6 floating dock with no audio capture stream.

## 2. Fixes Applied

1. **`services/audio/audio_input_runtime.py`:**
   - Added `import os`; defaulted `_listening_enabled = (os.getenv("SAM_AUTO_START_MIC", "0") in ("1","true","yes"))` (**`False`** by default).
   - Added `_last_frame_at` updated strictly when real audio frames arrive in `_capture_loop` or `feed_client_frame`.
   - `get_status()` exposes honest `capture_active` and `frames_arriving` fields.
   - In `CLIENT_INGRESS` mode before any client connects, `get_status()` returns `status="OFF"`, `listening=False`, `streaming=False`, `frames_arriving=False`.
2. **`services/assistant_manager.py:311–315`:** Honors explicit `SAM_AUDIO_MODE` during subsystem initialization (matching line 364).
3. **`ui/launcher.py` / `scripts/launch_sam.ps1`:** Defaults `--audio-mode backend` (`SAM_AUDIO_MODE=BACKEND_MIC`, `SAM_AUTO_START_MIC=0`) so the PySide6 dock has real physical microphone access while React/Tauri is closed, WITHOUT recording prematurely!

## 3. Verified Runtime Evidence

- **Unit test (`test_audio_input_runtime_client_ingress_honest_startup_defaults`):** PASS (`status='OFF'`, `listening=False`, `streaming=False`, `frames_arriving=False`).
- **Live acceptance run (`summary_live_acceptance.json`):**
  - `GET /api/dock/state` reported `mic_status='OFF'`, `mic_capturing=False` on startup.
  - Real `AudioInputRuntime` acquired hardware mic `"Microphone Array (Intel® Smart Sound Technology for Digital Microphones)"` (`48000 Hz`, `2 ch`) cleanly in `BACKEND_MIC` mode and emitted honest **`status='MUTED', listening=False, streaming=True`** — ready for instant toggle without prematurely listening!
  - Existing `test_voice_session.py` (`16` tests) passed confirming single-mic ownership, barge-in, and `UnifiedInputPipeline` convergence.

## 4. Honest Boundary

Physical owner speech, live waveform response, real wake-word triggering, and audible Kokoro speaker verification remain **PENDING physical owner retest** (see `08_OWNER_PHYSICAL_RETEST_GUIDE.md`).
