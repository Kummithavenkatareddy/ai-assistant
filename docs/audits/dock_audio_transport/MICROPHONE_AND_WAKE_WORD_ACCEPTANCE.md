# Dock-Owned Audio Transport — 03. Microphone and Wake-Word Acceptance

## 1. Live `DockMicCapture` Proof (Real Windows 11 Intel SST DirectSound)

- Device resolved dynamically: `Microphone Array (Intel® Smart Sound Technology for Digital Microphones)` (`Windows DirectSound`, `44100 Hz`, `2 ch`, resampled via `resample_poly` to `16000 Hz` mono).
- Privacy-safe startup: physical mic stays closed until explicit user click on the dock microphone icon.
- Real-time sample accounting (`2.14s` capture):
  - `total_frames_emitted = 23` unique `1280`-sample frames
  - `total_samples_captured = 29,440` samples (`1.84s` unique PCM audio)
  - `UNIQUE_SEQS = True` (`0, 1, 2, ..., 22`)
  - `RMS_MIN = 0.08627`, `RMS_MAX = 0.28859` (meaningful live signal!)
- Clean release on `stop()`: stream stopped, closed, PyAudio terminated, `local_mic_rms = 0.0`.

## 2. Protocol Round-Trip Verification (`tests/ui/test_dock_audio_transport.py`)

- `test_sam1_pack_unpack_and_ingress_gateway_roundtrip`: **PASS** (`len == 2592`, exact header/sequence/sample integrity, accepted by `AudioIngressGateway.process_binary_frame()`).
- `test_launcher_defaults_to_client_ingress_and_privacy_safe_mic`: **PASS** (`SAM_AUDIO_MODE=CLIENT_INGRESS`, `SAM_AUTO_START_MIC=0`).

## 3. Honest Boundary

Physical owner speech saying `"Hey Sam"`, real wake-word triggering in the live full app, and Whisper transcription from your voice remain **PENDING physical owner retest**.
