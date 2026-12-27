# Native Audio Closure — 02. Audio Adapter Comparison

Measured on the owner's actual Windows 11 Intel SST laptop (`PySide6 6.11.2`):

| Criterion | PyAudio (DirectSound) | PyAudio (WASAPI) | **Qt Multimedia (`QAudioSource`/`QAudioSink`)** |
|---|---|---|---|
| **Fresh PCM uniqueness (2.5s)** | **5 / 30 (`83.3%` stale dups!)** | Near-zero (`rms=0.00001`) | **`31 / 31` (`0` dups, `100.0%` fresh!)** |
| **Native 16 kHz mono Int16** | No (`44.1 kHz` stereo → resampled) | No (`48 kHz` stereo → resampled) | **`FORMAT_SUPPORTED=True` (zero resampling!)** |
| **Stable endpoint IDs** | No (numeric indices shift `8 → 7`!) | No | **Yes (Core Audio hex endpoint GUID)** |
| **Follow Windows default + live switch** | Manual polling | Manual polling | **Native `audioInputsChanged` / `audioOutputsChanged` signals** |
| **Pull-mode drained playback** | Blocking `write()` + sleep | Hardcoded Realtek-only | **`_PCMReadDevice` + `QAudioSink` state check (`0.35s` → `0.50s`, `EVENTS_ELAPSED=0.329s`)** |
| **Extra dependencies** | PortAudio / PyAudio | PortAudio / PyAudio | **Zero (already ships in `PySide6`)** |

**Decision:** Adopted **`PySide6.QtMultimedia`** as the dock's sole hardware adapter while keeping `SAM1`/`SAM2` transport and all backend processing unchanged. Zero dual-adapter operation.
