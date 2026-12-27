# Audio Integration Hotfix — 06. Final Audio Handover

## **VERDICT: `READY FOR PHYSICAL AUDIO RETEST`** *(Not claiming `AUDIO_FIXED` until you physically hear output and speak `"Hey Sam"`!)*

## 1. All Root Causes Found & Fixed

| Defect | Exact Root Cause | Fix |
|---|---|---|
| **`BACKEND_MIC` became `CLIENT_INGRESS`** | `AudioInputRuntime.__init__()` hardcoded `CLIENT_INGRESS` ignoring `SAM_AUDIO_MODE`, AND `start(mode=...)` returned `True` early if `_running` was already set lazily | Added canonical `resolve_effective_audio_mode()`, defaulted `__init__` to it, and `start()` stops & switches cleanly if `target_mode != self.mode` |
| **Startup greeting `PLAYBACK_ACK_TIMEOUT`** | `tts.py:985` read unstarted lazy singleton `.mode` instead of `SAM_AUDIO_MODE`; `ws.py:995` had fallback `ON/True/True` | `tts.py` now uses `resolve_effective_audio_mode()`; `ws.py` fallback set to honest `OFF/False/False` |
| **Inaudible speaker output** | `audio_output.py` hardcoded **Realtek Speaker + WASAPI-only** (ignoring your active **`Headphones (OnePlus Buds 4)`**!), hardcoded `48000 Hz` resampling, skipped duplicating `(N, 1)` mono to stereo (`channels=1` on a 2ch device!), and overflowed `int16` RMS | Resolves **active Windows default physical output** (excludes virtual cables!), resamples to native device rate (`44100`/`48000 Hz`), duplicates `(N, 1)` mono to stereo `channels=2`, fixes `float64` RMS, records `_last_playback_result` |
| **OVMS `incompatible_existing_service` (`models=[]`)** | Initializing OVMS briefly returns `200 {"data": []}` | `ui/launcher.py` distinguishes `initializing_empty_models` and retries up to 30s |
| **Short typed text `IGNORE`** | `layer1_router.py` treated bare addressing (`"Sam"`) as `IGNORE` even for explicit typed sources | Explicit typed sources (`TEXT`, `TEXT_UI`, `FLOATING_DOCK`, `REACT_DESKTOP`) route as `CHAT` |
| **No in-app audio test UI** | Tray **Microphone Settings** opened dead `#settings-voice` | Replaced with compact native **`_AudioDiagnosticsDialog`** + `GET /api/audio/diagnostics` + `POST /api/audio/test-speaker` |

## 2. Live Hardware & Clean Test Evidence

- **Live `AudioInputRuntime` (`BACKEND_MIC`):** `total_frames=11215`, `frames_arriving=True`, `rms=0.238629`, `peak=0.82489`, `nonzero_ratio=1.0`, `zero_signal_warning=False` (`Windows DirectSound`, `44100 Hz`, `2 ch`), clean `MUTED` startup & `OWNER_RELEASED`.
- **Live `AudioOutput` (`STEREO-CHK`):** **`COMPLETED`** on **`Headphones (OnePlus Buds 4)`** (`Windows DirectSound`, **`44100 Hz`, `channels=2`**, `frames=15435`, `expected_sec=0.35`, `elapsed_sec=0.691`, zero warnings).
- **Single clean combined backend suite:** **`94 passed in 69.39s`** (0 failed, 0 skipped).

## 3. Deliverables (`docs/audits/audio_integration_hotfix/`)

- [x] `AUDIO_MODE_ROOT_CAUSE.md`
- [x] `MICROPHONE_CAPTURE_ACCEPTANCE.md`
- [x] `NATIVE_SPEAKER_PLAYBACK_ACCEPTANCE.md`
- [x] `LIVE_AUDIO_PIPELINE_TRACE.csv`
- [x] `REGRESSION_AND_OWNER_RETEST.md`
- [x] `FINAL_AUDIO_HANDOVER.md`

## 4. Launch Command

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

Then right-click the blue `S` tray icon → **Microphone Settings** to test tone, Kokoro voice, and live mic input meter.
