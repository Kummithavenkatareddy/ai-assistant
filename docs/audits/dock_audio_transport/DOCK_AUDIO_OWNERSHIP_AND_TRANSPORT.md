# Dock-Owned Audio Transport — 02. Dock Audio Ownership and Transport

## 1. Final Deployment Architecture

| Layer | Ownership |
|---|---|
| **PySide6 Floating Dock (`ui/dock_audio.py`, `ui/floating_dock.py`)** | **Sole** physical microphone capture owner (`DockMicCapture`) & **sole** physical speaker playback owner (`DockSpeakerPlayback`) |
| **Backend (`CLIENT_INGRESS`)** | Audio ingestion (`AudioIngressGateway`), OpenWakeWord, VAD, Whisper STT, `ConversationSession`, `UnifiedInputPipeline`, reasoning, execution, Kokoro synthesis |
| **React Dashboard** | Management & read-only monitoring ONLY (zero mic, zero speaker, zero chat) |

## 2. Reused Canonical Binary Protocol (Zero Parallel Protocols)

- **Mic Ingress (`Dock → Backend`, `SAM1`):**
  - Added symmetric `pack_audio_input_frame()` in `services/audio/audio_protocol.py` matching existing `unpack_audio_input_frame()` and `server/audio_ingress.py:AudioIngressGateway` (32-byte Big-Endian header, `16 kHz`, mono, `PCM_S16LE`, `1280` samples = `2592` bytes/frame).
  - Bounded non-blocking WS binary send queue (`maxsize=32`, drops oldest if saturated).
  - Registers `AUDIO_SESSION_START` (`role="DOCK_AUDIO_OWNER"`), sends `CLIENT_MIC_STATUS: LISTENING`, and stops/releases hardware on mute/disconnect/quit (`CLIENT_MIC_STATUS: MUTED` + `AUDIO_SESSION_STOP`).
- **Speaker Egress (`Backend → Dock`, `SAM2`):**
  - Reuses existing `TTS_AUDIO_START` → binary `SAM2` chunks (`pack_audio_output_chunk`) → `TTS_AUDIO_END` / `TTS_AUDIO_CANCEL`.
  - `DockSpeakerPlayback` reassembles chunks strictly by `chunkIndex` (out-of-order safe), converts `int16 → float32`, plays through active Windows default physical output via `AudioOutput` (re-resolved **at playback time** for Bluetooth switches!), and sends **`PLAYBACK_COMPLETED` ONLY after actual hardware playback ends!**
- **Manual Command Listening:**
  - Clicking the dock mic icon from muted sends `MANUAL_LISTEN_START` → `server/ws.py` invokes existing `ConversationSession.activate(async_ack=False)` so the owner can speak immediately without first saying `"Hey Sam"`.
  - Live waveform in `FloatingDockWindow` is driven directly by `DockMicCapture`'s real captured PCM RMS (`local_audio_level` Qt signal) — zero fake animations!
- **Launcher Default (`scripts/launch_sam.ps1`, `ui/launcher.py`):**
  - Now defaults to `AudioMode = "client_ingress"` (`SAM_AUDIO_MODE=CLIENT_INGRESS`, `SAM_AUTO_START_MIC=0`), opening **zero** backend physical microphone streams and **zero** backend physical speaker streams.
