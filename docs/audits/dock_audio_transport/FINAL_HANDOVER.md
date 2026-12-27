# Dock-Owned Audio Transport — 07. Final Handover

## **VERDICT: `READY FOR PHYSICAL RETEST`** *(Not claiming `AUDIO_FIXED` until actual owner speech recognition & audible playback are confirmed!)*

## 1. Exact Architecture Now Active

- **PySide6 Floating Dock (`ui/dock_audio.py`, `ui/floating_dock.py`):** **Sole** physical microphone owner (`DockMicCapture` → paced `SAM1` 16 kHz mono 1280-sample frames) & **sole** physical speaker owner (`DockSpeakerPlayback` ← `SAM2` ordered chunks → active Windows default physical output → `PLAYBACK_COMPLETED` only after real playback finishes).
- **Backend (`CLIENT_INGRESS` default):** OpenWakeWord, VAD, Whisper STT, `ConversationSession`, `UnifiedInputPipeline`, reasoning, execution, Kokoro synthesis — **zero** backend physical mic or speaker streams opened!
- **React Dashboard:** Management & read-only monitoring ONLY.

## 2. Key Fixes Completed

| Area | Fix |
|---|---|
| **381 chunks/sec DirectSound timing bug** | Replaced unpaced `stream.read` loop with `resample_poly` + bounded 10-frame FIFO + monotonic 80 ms pacing in both `ui/dock_audio.py:DockMicCapture` and `services/audio/audio_input_runtime.py:_capture_loop()`. Verified live: **`23` unique frames / `29,440` samples in `2.14s` (`UNIQUE_SEQS=True`, `RMS=0.086..0.289`)**! |
| **Reused `SAM1`/`SAM2` protocol** | Added symmetric `pack_audio_input_frame()` in `services/audio/audio_protocol.py` matching existing `AudioIngressGateway`; wired `SAM2` reassembly & hardware completion ACK in `ui/dock_audio.py` + `ui/floating_dock.py`. |
| **Launcher default** | `ui/launcher.py` and `scripts/launch_sam.ps1` now default to `client_ingress` (`SAM_AUDIO_MODE=CLIENT_INGRESS`, `SAM_AUTO_START_MIC=0`). |
| **Manual listening (no wake word required)** | Added `MANUAL_LISTEN_START` handler in `server/ws.py` calling `ConversationSession.activate(async_ack=False)` on dock mic click. |
| **Live local waveform** | `FloatingDockWindow` drives waveform directly from `DockMicCapture`'s real PCM RMS (`local_audio_level` Qt signal); clears to `0.0` on mute/disconnect. |
| **Clean shutdown / disconnect** | Disconnect and `Quit SAM` immediately stop `DockMicCapture`, cancel `DockSpeakerPlayback`, and release hardware. |
| **Single clean regression suite** | **`97 passed in 71.60s`** (0 failed, 0 skipped). |

## 3. Deliverables (`docs/audits/dock_audio_transport/`)

- [x] `AUDIO_TIMING_ROOT_CAUSE.md`
- [x] `DOCK_AUDIO_OWNERSHIP_AND_TRANSPORT.md`
- [x] `MICROPHONE_AND_WAKE_WORD_ACCEPTANCE.md`
- [x] `SPEAKER_PLAYBACK_AND_COMPLETION.md`
- [x] `COMPLETE_VOICE_PIPELINE_TRACE.csv`
- [x] `REGRESSION_AND_OWNER_RETEST.md`
- [x] `FINAL_HANDOVER.md`

## 4. Exact Startup Command

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```
