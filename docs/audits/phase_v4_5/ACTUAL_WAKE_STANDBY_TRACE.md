# Phase V4.5 — Actual Wake Standby Trace & STT Greeting Filter

**Date:** 2026-12-28

## 1. Clear Three-Mode Dock Microphone Controls (`ui/floating_dock.py`)

Separated the dock context menu into three explicit, independent actions:
1. **`Enable Hands-Free Wake Standby (Hey SAM)`** → `enable_wake_standby()` — opens selected Intel microphone, sends `AUDIO_SESSION_START(mode="WAKE_STANDBY")` + `CLIENT_MIC_STATUS(status="WAKE_STANDBY")`, **never** calls `MANUAL_LISTEN_START`.
2. **`Activate Manual Command Listening`** → `activate_manual_listen()` — explicit manual capture without requiring `"Hey SAM"`.
3. **`Mute Microphone`** → `mute_microphone()` — stops and releases `QAudioSource`, sends `CLIENT_MIC_STATUS(status="MUTED")` + `AUDIO_SESSION_STOP`, keeps speaker playback enabled.

## 2. Live Production Dock → Backend → OpenWakeWord Measurement (`task-2584` Test G)

| Metric | Measured Value |
|--------|----------------|
| Action invoked | `dock.enable_wake_standby()` |
| Physical mic opened | `Microphone Array (Intel® Smart Sound Technology for Digital Microphones)` |
| Frames emitted by `DockMicCapture` | `27` |
| Duplicate frames | **`0`** (`100%` fresh unique PCM) |
| Backend `AudioInputRuntime` status | **`WAKE_STANDBY`** |
| Backend `streaming` / `listening` | `true` / `false` |
| Backend frames received | **`27`** (zero drops) |
| `ConversationSession` state during standby | **`IDLE`** (no spurious `MANUAL_LISTEN_ACTIVATED`) |
| `mic_running_after_mute` | **`false`** (`QAudioSource` stopped & released) |
| Frames leaked during Test F mute window | **`0`** |

## 3. STT Short-Greeting Hallucination Filter Fix

- **Root Cause (`providers/stt/faster_whisper.py:37`):** Regex `^(?:you|bye|goodbye|see you|hello|hi|hey)[\.\!\?]*$` unconditionally rejected `"Hello."` even when `speech_prob=0.95` and `audio_dur=3.76 s` (`SUBTITLE_HALLUCINATION_PATTERN_Hello.`).
- **Fix:** Moved short conversational greetings (`hello`, `hi`, `hey`, `bye`, `goodbye`, `see you`) out of the unconditional list into a context-gated rule in `providers/stt/openvino_whisper.py:433` — rejected **only** when `no_speech_prob > 0.40 or audio_dur < 0.6`.
- **Verified:**
  - `('Hello.', avg_logprob=-0.2, no_speech_prob=0.05, audio_dur=1.5, cr=1.0)` → **`None` (ACCEPTED)**
  - `('Hello.', avg_logprob=-0.9, no_speech_prob=0.80, audio_dur=0.4, cr=1.0)` → **`SHORT_GREETING_LOW_CONFIDENCE_hello` (REJECTED)**
  - `('Hello.', avg_logprob=-0.2, no_speech_prob=0.05, audio_dur=0.3, cr=1.0)` → **`SHORT_GREETING_LOW_CONFIDENCE_hello` (REJECTED)**
  - `('Thank you for watching.', -0.2, 0.05, 2.0, 1.0)` → **`SUBTITLE_HALLUCINATION_PATTERN_Thank you for watchi` (REJECTED)**

*Physical live-room `"Hey SAM"` wake activation from the owner's voice remains pending owner verification (after unmuting Python in Windows Volume Mixer).*
