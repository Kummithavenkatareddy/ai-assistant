# Phase V3-C.1 — 03. Native TTS Playback and Voice Lifecycle

## 1. Root Cause of `[PLAYBACK_ACK_TIMEOUT]`

Owner logs showed:
```text
[PLAYBACK_ACK_TIMEOUT] Frontend did not ACK completion within 7.95s
[PLAYBACK_ACK_TIMEOUT] Frontend did not ACK completion within 8.18s
```

In `interaction/voice/tts.py:997`, the egress branch previously checked only:
```python
if has_client:
```
Because the PySide6 dock connected as a WebSocket client, `TTSRuntime` assumed a legacy React/Tauri frontend would receive binary `SAM2` audio chunks, play them via browser `AudioContext`, and send back a playback completion ACK — **even in `BACKEND_MIC` mode when React was closed!**

## 2. Fix Applied (`interaction/voice/tts.py:997–998`)

```python
# In BACKEND_MIC mode, backend owns speaker playback directly (never wait on React ACK!).
if has_client and is_client_ingress_mode:
```

Now in `BACKEND_MIC` mode:
- `TTSRuntime` skips the WebSocket client-ACK wait completely.
- It executes the existing backend-native speaker playback path (`AudioOutput` / Kokoro synthesis / playback queue / start & completion events / barge-in / cancellation).
- No synthetic completion ACKs are fabricated.
- React never owns `AudioContext` or speaker playback.

## 3. Privacy-Safe Defaults & Shutdown

- `SAM_AUTO_START_MIC=0` enforced on launcher startup (`AudioInputRuntime` stays `MUTED` / `listening=False` until explicit dock click).
- Ctrl+C / `SIGINT` handler installed in `ui/launcher.py` (`signal.signal(signal.SIGINT, ...)` → `QtCore.QTimer.singleShot(0, _quit_sam)`) and `KeyboardInterrupt` handled gracefully in `FloatingDockWindow._tick_visuals()`.
- Physical audible Kokoro speaker playback & barge-in remain **PENDING physical owner retest**.
