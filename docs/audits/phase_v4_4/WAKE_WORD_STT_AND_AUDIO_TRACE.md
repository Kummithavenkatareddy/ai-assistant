# Phase V4.4 — Wake Word, STT & 60s Audio Continuity Trace

**Evidence Source:** Real production path execution (`scratch/run_v4_4_gate1_voice.py` → `scratch/v4_4_gate1_results.json`, and `scratch/run_v4_4_followup_checks.py` → `scratch/v4_4_followup_results.json`) using `agent\Scripts\python.exe` (OpenVINO `2026.3.0`).

> **Note on physical owner gating:** Synthetic/Kokoro-rendered waveforms transported through real `SAM1` binary packets prove backend ingestion, wake-word inference, mute gating, and Whisper NPU decoding end-to-end. Live room acoustics and owner voice phrasing remain for the final brief owner mic check.

## 1. Explicit Microphone State Transitions

Measured on `AudioInputRuntime` + `AudioIngressGateway` (`mode=CLIENT_INGRESS`):

| State Transition | `status` | `listening` | `streaming` | Frames Reaching Consumer |
|------------------|----------|-------------|-------------|--------------------------|
| Initial / idle | `OFF` | `false` | `false` | `0` |
| `WAKE_STANDBY` | `WAKE_STANDBY` | `false` | `true` | `1 / 1` delivered |
| `LISTENING` | `ON` | `true` | `true` | delivered |
| `MUTED` | `MUTED` | `false` | `false` | **`0` leaked** |

**Root Cause Closed:** Previously, `report_client_status()` ignored `"WAKE_STANDBY"` (leaving `_listening_enabled=False` and dropping all wake-word frames before `OpenWakeWord`), and `get_status()` reported `streaming=True` while `status="MUTED"`.

## 2. 60-Second Sustained `SAM1` Continuity + Real `OpenWakeWord` (`hey_sam.onnx`)

| Metric | Measured Value |
|--------|----------------|
| Wake engine | `SamWakeWordEngine` (`models/wakeword/hey_sam.onnx`, threshold `0.380`) |
| Duration | `59.93 s` |
| Frames sent (`1280` samples @ `16 kHz` int16) | `750` |
| Samples sent | `960,000` |
| Samples received by `AudioIngressGateway` | **`960,000`** |
| Samples consumed by wake detector | **`960,000`** |
| Wake inference invocations | **`750`** |
| Frame cadence (`[AUDIO_INGRESS_SIGNAL]`) | `79.3–81.2 ms` (`~12.5 fps`, zero restarts) |
| Sequence errors / dropped frames | **`0 / 0`** |
| Consumer dtype | `float32` (converted to `int16` via `clip(frame * 32768.0)` inside consumer) |
| Background low-noise silence scores | `0.0007–0.0008` (vs threshold `0.380`, zero false triggers) |
| Embedded Kokoro `"Hey Sam"` (~30s mark, invocation `383`) | **Confirmed detection `score=0.963` (`confirmed=1`)**, debounce suppressed `0.961`, `0.958` |

## 3. Known-Speech Whisper Large-v3 NPU STT via Real `SAM1` Packets

- **Model / Device:** `OpenVINOWhisperSTT(device="NPU")`, model `large-v3`
- **Cache Status:** **`HIT`** (`models/cache/openvino/npu/openvino-whisper-large-v3-int8`, `cache_load_sec=11.83s`) — persistent `2026.3.0` cache preserved untouched.
- **Transport:** Kokoro TTS (`af_heart`, `24 kHz`) → resampled to `16 kHz` mono `int16` → sliced into `1280`-sample `SAM1` frames → `AudioIngressGateway.process_binary_frame()` → `AudioInputRuntime` → `OpenVINOWhisperSTT.transcribe()`. Zero transcript injection.

| Expected Phrase | Actual Whisper NPU Transcript | Audio Dur | Infer Latency | RTF |
|-----------------|-------------------------------|-----------|---------------|-----|
| `What is the status of my AI Assistant project` | `What is the status of my AI assistant project?` | `2.80 s` | `1,564.9 ms` | `0.56` |
| `Pause Spotify` | `Pause Spotify.` | `1.20 s` | `808.8 ms` | `0.67` |
| `Play Naatu Naatu from RRR` | `Play Naru Naru from RRR.` | `2.00 s` | `690.6 ms` | `0.35` |

*Honest note:* Kokoro's English `af_heart` voice anglicizes Telugu `"Naatu"`, which accounts for `"Naru"` in the synthetic probe. English command transcription was verbatim (`100%` word accuracy on the first two commands).

## 4. Historical Note on `test_25` Barge-In

`tests/core/test_phase3_barge_in.py::TestPhase3BargeIn::test_25_genuine_sustained_speech_triggers_barge_in` feeds a synthetic dual-sine tone (`300 Hz + 600 Hz`, `rms=0.032`). Silero neural VAD rightly rejects pure sine waves during TTS playback echo protection; VAD/echo thresholds were **not** lowered.
