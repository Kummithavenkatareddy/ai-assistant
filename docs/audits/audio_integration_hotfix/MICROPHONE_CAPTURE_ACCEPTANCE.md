# Audio Integration Hotfix — 02. Microphone Capture Acceptance

## 1. Live Production `AudioInputRuntime` Proof

Executed directly with `SAM_AUDIO_MODE=BACKEND_MIC`, `SAM_AUTO_START_MIC=0` (no mocking, real Intel SST hardware):

```text
EFF_MODE = BACKEND_MIC
MIC_START_OK = True
MODE = BACKEND_MIC
DEV = Microphone Array (Intel® Smart Sound Technology for Digital Microphones)
hostapi = "Windows DirectSound" (index=8, sample_rate=44100, channels=2, resample_target=16000)
MIC_STATUS_CHANGED -> status='MUTED', listening=False, streaming=True   # privacy-safe startup!
set_listening(True) -> 1.0s capture:
MIC_LIVE_STATUS = {
  'status': 'ON',
  'listening': True,
  'streaming': True,
  'capture_active': True,
  'frames_arriving': True,
  'total_frames': 11215,
  'zero_signal_warning': False,
  'signal': {
    'rms': 0.238629,
    'peak': 0.82489,
    'nonzero_ratio': 1.0,
    'zero_signal_warning': False
  }
}
set_listening(False) -> MUTED -> stop() -> OWNER_RELEASED=AudioInputRuntime
```

## 2. Native Audio Diagnostics & Test Panel

Upgraded `ui/system_tray.py` (**Microphone Settings** → `_AudioDiagnosticsDialog`) + `GET /api/audio/diagnostics` & `POST /api/audio/test-speaker` in `server/router.py`:
- Displays `effective_audio_mode`, `runtime_mode`, `mode_consistent`.
- Live input-level meter (`rms`, `peak`, `zero_signal_warning`), `frames_arriving`, `total_frames`.
- **Test Speaker (Tone)** and **Test SAM Voice** buttons exercising real `AudioOutput` (bypasses LLM/planning).
- Last playback result (`status`, `device_name`, `elapsed_sec / expected_sec`).

## 3. Honest Boundary

Real live PCM frames (`total_frames=11215`, `rms=0.238629`, `peak=0.82489`, `nonzero_ratio=1.0`) are confirmed arriving inside production `AudioInputRuntime`. Physical owner wake-word speech & Whisper transcription remain **PENDING physical owner retest**.
