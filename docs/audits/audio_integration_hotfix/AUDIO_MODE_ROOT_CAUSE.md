# Audio Integration Hotfix — 01. Audio Mode Root Cause

**Status:** Fixed and verified live (`resolve_effective_audio_mode()` + `AudioInputRuntime.start()` mode-switch fix)

## 1. Exact Contradiction Observed by Owner

```text
13:46:22       — launcher selected audio_mode=BACKEND_MIC
13:46:42.119   — AssistantManager reported AUDIO INITIALIZING mode=BACKEND_MIC
13:46:42.173   — AudioInputRuntime started in exclusive CLIENT_INGRESS mode (no backend PyAudio stream)
13:46:42.375   — DirectSound microphone device resolved successfully
13:47:13.287   — clicking mic changed listening=ON, device_name="Frontend Microphone (Client Ingress)"
```

## 2. Exact Source Root Causes

1. **`services/audio/audio_input_runtime.py:39`:**
   `def __init__(..., mode: str = "CLIENT_INGRESS")` ignored `SAM_AUDIO_MODE` completely.
2. **`services/audio/audio_input_runtime.py:331`:**
   `start(mode=...)` executed `if self._running: return True` **before** switching `self.mode` when the singleton had already been started lazily in `CLIENT_INGRESS` (for example, by dock WebSocket `CLIENT_READY` arriving before `AssistantManager.start()` finished!).
3. **`interaction/voice/tts.py:985`:**
   `is_client_ingress_mode` inspected the unstarted lazy singleton (`get_audio_input_runtime().mode`) instead of the authoritative `SAM_AUDIO_MODE` env var — routing the startup greeting into the WebSocket client-ACK branch (`PLAYBACK_ACK_TIMEOUT` within `7.22s`).
4. **`server/ws.py:995`:**
   Had fallback default `mic_status = {"status": "ON", "listening": True, "streaming": True}`.

## 3. Fixes Applied

- Added single authoritative `resolve_effective_audio_mode(explicit_mode=None)` in `services/audio/audio_input_runtime.py`.
- `AudioInputRuntime.__init__()` defaults `mode=None` → `resolve_effective_audio_mode()`.
- `AudioInputRuntime.start(mode=...)` now stops and switches cleanly whenever `target_mode != self.mode` instead of returning `True` in the wrong mode.
- `interaction/voice/tts.py:985` now uses `resolve_effective_audio_mode() == "CLIENT_INGRESS"`, preventing startup greeting from ever entering the WS ACK branch during a `BACKEND_MIC` launch.
- `server/ws.py:995` fallback changed to honest `{"status": "OFF", "listening": False, "streaming": False}`.
- `ui/launcher.py:334` distinguishes `initializing_empty_models` (retries up to 30s) from genuinely incompatible OVMS services.
- `interaction/routing/layer1_router.py:261` routes explicit typed addressing (`source in ("TEXT", "TEXT_UI", "FLOATING_DOCK", "REACT_DESKTOP")`) as `CHAT` instead of `IGNORE`.
