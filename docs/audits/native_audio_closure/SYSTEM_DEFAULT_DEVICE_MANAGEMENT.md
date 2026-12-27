# Native Audio Closure — 03. System Default Device Management

Implemented **`DockAudioDeviceManager`** inside `ui/dock_audio.py`:

- **Default Policies:** `INPUT_POLICY = FOLLOW_SYSTEM_DEFAULT`, `OUTPUT_POLICY = FOLLOW_SYSTEM_DEFAULT`.
- **Stable Identities:** Uses Core Audio hex endpoint IDs (`bytes(dev.id()).hex()`) — never persists temporary PortAudio indices.
- **No Hardcoding:** Zero hardcoded Intel SST, Realtek, OnePlus, WASAPI, or DirectSound preferences.
- **Dynamic Switching:** Subscribes to `QMediaDevices.audioInputsChanged` and `audioOutputsChanged`.
  - When muted, device changes **never** activate recording.
  - When actively listening, `switch_device_if_active()` stops the old stream, flushes FIFO & raw buffers, increments `generation`, and opens the new endpoint cleanly.
  - On playback, `resolve_output()` resolves the active Windows default endpoint **at playback time** (never silently redirects an explicit missing device to an unrelated speaker).
- **Standalone Diagnostics Mode (`--audio-diag` / `-AudioDiag`):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -AudioDiag
  ```
  Opens the native Qt Multimedia audio settings & diagnostic dialog **instantly without starting OVMS or waiting for AI models**.
