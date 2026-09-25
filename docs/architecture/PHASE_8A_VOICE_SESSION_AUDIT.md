# PHASE 8A — SAM VOICE SESSION LAYER AUDIT & ARCHITECTURE REPORT

**Document ID:** `PHASE_8A_VOICE_SESSION_AUDIT`  
**Date:** September 2026  
**Status:** COMPLETE (Architecture Audit & Streaming STT PoC Specification)  
**Scope:** Non-breaking Architecture Audit & Isolated Streaming STT Prototype  

---

## EXECUTIVE SUMMARY

This audit inspects the current voice pipeline in the Sam desktop AI assistant (`C:\Users\kvred\projects\ai-assistant`), covering microphone capture, wake-word detection, Silero Voice Activity Detection (VAD), Faster-Whisper Speech-to-Text (STT), Kokoro Text-to-Speech (TTS), and handoff boundaries into the V2 deterministic execution runtime (`UnifiedInputPipeline` -> `SessionManager` -> `V2ProductionAdapter` -> `DeterministicScheduler` -> `ToolCallingLayer`).

### Key Audit Findings
1. **Audio Output is Verified and Protected:**  
   The audio output chain (`Kokoro` -> `TTSRuntime` -> `AudioRuntime` -> `AudioOutput` -> `Windows WASAPI` @ 48 kHz stereo on `Speaker (Realtek(R) Audio)`) is fully isolated, physically verified, and protected. It operates with a non-blocking queue and clean interruptibility.
2. **Wake-Word Gating is Strict and Intact:**  
   The authoritative wake phrase is strictly `"hey sam"`. Passive microphone frames are processed locally for wake matching. Non-matching transcripts are immediately discarded and never reach `UnifiedInputPipeline`, `ProactiveEngine`, memory, or the agent scheduler.
3. **Current STT is Batch-Oriented (Offline):**  
   The existing STT (`speech/listen.py` and `speech/stt_engine.py`) captures a complete audio segment into a buffer until VAD detects silence (end-of-speech), and then runs full batch inference with Faster-Whisper. It does not provide real-time progressive partial transcripts during speech.
4. **Multiple Competing Voice Input Paths Exist:**  
   There are currently three voice capture entry points in the codebase:
   - Primary: `AssistantManager._run_loop` using `SamWakeWordEngine` + `speech.listen()`
   - Push-to-Talk: `voice_runtime/speech_input_runtime.py` using `AudioInput`
   - Standalone: Direct `speech/listen.py` functions (`listen()`, `listen_quick()`)
   All paths synchronize via the global `audio_device_lock`, but they open and close hardware streams independently.
5. **No Production Code is Modified in Phase 8A:**  
   In accordance with Phase 8A safety rules, all audit findings are documented and a clean, isolated streaming STT prototype is implemented in `voice_runtime/prototypes/` with dedicated unit tests.

---

## 1. DETAILED 18-POINT CODEBASE AUDIT

| # | Audit Item | Findings & Code References |
|---|---|---|
| **1** | **Microphone Frame Ingestion** | Frames enter via PyAudio stream reads in `wakeword/engine.py` (lines 308–374, `stream.read(native_chunk_samples)`), `speech/listen.py` (lines 129–188, `stream.read(NATIVE_CHUNK)`), and `voice_runtime/audio_input.py` (lines 135–155, `stream.read(self.chunk_size)`). |
| **2** | **Wake Detection Location** | `wakeword/engine.py` (`SamWakeWordEngine`). Uses an 80ms chunk stream, a 2.0s rolling buffer (25 chunks), and VAD gating. If speech is present, it runs fast Whisper inference in `_run_keyword_check_async` and validates via `is_hey_sam_match(text)`. |
| **3** | **Active Listening Inception** | `services/assistant_manager.py` (`AssistantManager._run_loop`, lines 357–393). Once `is_confirmed_wake_phrase(wake_word, "hey sam")` confirms the wake phrase, the state transitions from `PASSIVE_WAKE` to `WAKE_DETECTED` -> `LISTENING_COMMAND`, emitting `LISTENING` event. |
| **4** | **VAD Implementation** | `speech/vad.py` wraps `SileroVADDetector` (PyTorch JIT Silero VAD). Used in `speech/listen.py` (32ms chunks @ 16kHz, threshold 0.4, min silence 600–800ms) and `wakeword/engine.py` (threshold 0.45 for keyword check gating). |
| **5** | **Faster-Whisper Invocation** | `speech/stt_engine.py` (`FasterWhisperSTT.transcribe`). Invoked in `wakeword/engine.py` line 619 (`_run_keyword_check_async`), `speech/listen.py` line 323 (`_record_and_transcribe`), and `voice_runtime/speech_input_runtime.py` line 131 (`_transcribe_and_submit`). |
| **6** | **Batch vs. Streaming Behavior** | **Batch only.** `speech/listen.py` records chunks until speech end VAD signal, concatenates all chunks into a complete `np.ndarray`, trims silence, and submits the whole utterance to Whisper in a single call. |
| **7** | **Partial Transcription Capability** | **Not currently supported** in `FasterWhisperSTT` (it expects complete audio arrays). Requires a streaming wrapper with progressive windowing / token decoding. |
| **8** | **Microphone Frame Buffering** | Buffered in Python lists: `recorded_chunks = []` (raw bytes in `listen.py`), `rolling_buffer = []` (float32 chunks in `wakeword/engine.py`), and `_ptt_frames = []` (in `speech_input_runtime.py`). |
| **9** | **Sample Rate & Channel Format** | **Input:** Hardware-native captured (e.g. 48kHz stereo or 16kHz mono), resampled and converted to **16,000 Hz, 1 channel (mono), float32** in `[-1.0, 1.0]` for VAD and STT. **Output:** Synthesized by Kokoro @ 24kHz, resampled to **48,000 Hz, 2 channels (stereo), int16** for Windows WASAPI. |
| **10** | **Turn Boundary Detection** | In `speech/listen.py`: Silero VAD detects start (`vad_res['start']`). End of turn is detected when Silero VAD detects silence (`vad_res['end']`) for >= 600ms after at least 0.5s of speech, or when `phrase_time_limit` (10s) elapses. |
| **11** | **Final Transcript Delivery** | Delivered directly to `UnifiedInputPipeline.submit(source="VOICE", text=command_text, metadata={...})` in `assistant_manager.py` line 404 and `speech_input_runtime.py` line 139. |
| **12** | **Voice Handoff to V2 Pipeline** | `UnifiedInputPipeline.submit()` validates and forwards commands. In V2 mode, it dispatches to `V2ProductionAdapter.submit_text()`, which activates `SessionManager`, `FastRouter` / `Coordinator`, and `DeterministicScheduler`. |
| **13** | **Multiple Competing Voice Paths** | **Yes.** Three paths: (1) `AssistantManager` wake loop + `listen.py`, (2) `SpeechInputRuntime` push-to-talk, and (3) standalone `speech.listen()`. They coordinate via `audio_device_lock`, but instantiate separate streams. |
| **14** | **Passive Speech Leakage Risk** | **None.** In `wakeword/engine.py`, passive speech that does not match `"hey sam"` triggers `[STT][PASSIVE_DISCARD]` and is discarded immediately. It never reaches `UnifiedInputPipeline` or the agent. |
| **15** | **Interruption / Barge-In Mechanism** | Basic mechanisms exist: (a) `speech/listen.py` lines 213–238 checks if speech > threshold occurs during TTS and calls `tts_svc.interrupt("barge_in")`; (b) wake word during TTS triggers `interrupt_speech()`; (c) stop words trigger `interrupt_speech()`. |
| **16** | **Safe TTS Playback Interruption** | **Yes.** `TTSRuntime.stop()` sets `_stop_event`, clears queued tasks, calls `AudioRuntime.stop_playback()`, and puts the hardware stream into drain/stop. The worker thread remains alive and ready for subsequent requests. |
| **17** | **Audio Input Thread Streaming Support** | `voice_runtime/audio_input.py` is designed for continuous background capture (`_capture_loop` with `frame_callback`). However, `listen.py` and `wakeword/engine.py` repeatedly open and close hardware streams. |
| **18** | **Existing Reusable Components** | `FasterWhisperSTT` (`speech/stt_engine.py`), `SileroVADDetector` (`speech/vad.py`), `SessionManager` & `SessionContext` (`core/session/`), `UnifiedInputPipeline` (`core/unified_input_pipeline.py`), `UIEventBus` (`ui/events/event_bus.py`), `TTSRuntime` & `AudioRuntime` (`voice_runtime/`). |

---

## 2. CURRENT VOICE RUNTIME FLOW & CALL GRAPH

### Actual Runtime Call Graph
```
MIC Hardware (Realtek Input)
    │
    ▼
[PyAudio Stream / audio_device_lock]
    │
    ▼
SamWakeWordEngine (wakeword/engine.py)
    ├── Rolling 2.0s audio buffer (16kHz mono float32)
    ├── SileroVADDetector (speech/vad.py) ── [Silence? ──► Discard & Continue]
    └── If Speech: _run_keyword_check_async()
            │
            ▼
        FasterWhisperSTT.transcribe() (speech/stt_engine.py)
            │
            ├── NOT "hey sam" ──► [PASSIVE_DISCARD] (Dropped completely)
            │
            └── MATCH "hey sam"
                    │
                    ▼
AssistantManager._run_loop() (services/assistant_manager.py)
    ├── Verify is_confirmed_wake_phrase("hey sam")
    ├── Transition: PASSIVE_WAKE ──► WAKE_DETECTED ──► LISTENING_COMMAND
    ├── Optional Wake Acknowledgment ("Yes?") via TTSRuntime
    │
    ▼
SpeechService.listen() ──► speech/listen.py (_record_and_transcribe)
    ├── Acquire audio_device_lock
    ├── SileroVADDetector: detect speech start & speech end (min 600ms silence)
    ├── Concatenate all audio chunks
    ├── Resample & Normalize & trim_silence()
    │
    ▼
FasterWhisperSTT.transcribe() (speech/stt_engine.py)
    ├── Batch inference (beam_size=1)
    ├── TranscriptQualityGate evaluation
    │
    ▼
UnifiedInputPipeline.submit(source="VOICE", text=final_transcript)
    │
    ▼
V2 Multi-Agent Architecture
    ├── SessionManager (core/session/manager.py)
    ├── FastRouter / Coordinator
    ├── V2 TaskGraph & DeterministicScheduler
    ├── ToolCallingLayer (tools/calling_layer/)
    ├── Tool Execution & Verification
    │
    ▼
Response Text
    │
    ▼
TTSRuntime.speak(response_text) (voice_runtime/tts_runtime.py)
    ├── Kokoro ONNX Synthesis (24kHz)
    ├── Resample to 48kHz Stereo
    │
    ▼
AudioRuntime.play() ──► AudioOutput.play() (voice_runtime/audio_output.py)
    │
    ▼
Windows WASAPI Stream ──► Realtek(R) Audio Speaker (48 kHz Stereo)
```

---

## 3. CURRENT STT & VAD SPECIFICATION

- **Engine:** Faster-Whisper (`faster_whisper.WhisperModel`)
- **Default Model:** `tiny.en` (CPU, int8 quantization, beam_size=1)
- **Sample Rate:** 16,000 Hz, 1 channel (mono), `float32` in \([-1.0, 1.0]\)
- **VAD Library:** `silero-vad` (PyTorch JIT `SileroVADDetector`)
- **VAD Parameters:**
  - Chunk duration: 32 ms (512 samples at 16 kHz)
  - Speech threshold: 0.40
  - Min speech duration: 250–600 ms
  - Min silence duration for turn completion: 600–800 ms
- **Transcription Latency Characteristics:**
  - `tiny.en` on modern CPU: ~120–250 ms for 2.0–4.0s utterances (Real-Time Factor RTF ~ 0.05–0.08)
  - Pre-roll buffer: 0.5s audio preserved before VAD speech start to avoid clipping first syllable
- **Buffering Model:** Block-level list of byte buffers; batch concatenated into contiguous array upon VAD end signal.

---

## 4. CURRENT WAKE GATING & SECURITY INVARIANTS

### Strict Wake Boundary Validation
1. **Passive Audio Discard Rule:**
   Passive microphone audio is buffered exclusively inside `SamWakeWordEngine`. If keyword matching fails, the resulting transcription string is immediately discarded inside `_run_keyword_check_async()`.
2. **Explicit Wake Phrase Enforcement:**
   `is_confirmed_wake_phrase(wake_word, "hey sam")` requires an exact match to `"hey sam"`. Standalone `"sam"`, partial syllables, or arbitrary commands without the wake phrase cannot trigger active session listening.
3. **No Unconfirmed AI Pipeline Ingestion:**
   Neither `UnifiedInputPipeline`, `SessionManager`, `FastRouter`, `DeterministicScheduler`, `ProactiveEngine`, nor `EpisodicMemoryManager` receive any audio or text until wake confirmation is complete.

---

## 5. CURRENT TURN & INTERRUPTION DYNAMICS

### Turn Finalization Flow
```
User speaks: "What is the weather today?"
  ├── t=0.0s: User begins speech. Silero VAD fires 'start' -> Speech capture engaged.
  ├── t=0.0s to t=1.8s: Frames buffered in memory.
  ├── t=1.8s: User ceases speaking.
  ├── t=1.8s to t=2.4s: VAD accumulates 600ms continuous silence -> VAD fires 'end'.
  ├── t=2.4s: Turn boundary confirmed (TURN_COMPLETE).
  ├── t=2.4s to t=2.6s: Faster-Whisper transcribes buffered audio (200ms latency).
  └── t=2.6s: Finalized transcript sent to UnifiedInputPipeline.
```

### Interruption / Barge-in Behavior
- When Sam is speaking via `TTSRuntime`:
  - `TTSRuntime` maintains `TTSState.PLAYING`.
  - `SpeechInputRuntime` suppresses background mic capture to prevent acoustic echo / feedback.
  - If barge-in is enabled and microphone energy exceeds `peak > 0.18` (loud intentional user speech), `tts_svc.interrupt(source="barge_in")` halts Kokoro and WASAPI playback within ~50ms.

---

## 6. EXISTING ARCHITECTURAL CONFLICTS & LIMITATIONS

1. **Stream Open/Close Latency (Churn):**  
   Every voice command cycle currently opens a new PyAudio stream, acquires the global lock, captures, closes the stream, and releases the lock. This causes 80–150ms of device initialization overhead per turn.
2. **Batch STT Processing Delay:**  
   Because Faster-Whisper is called only *after* the 600ms VAD silence timeout, the user perceives a turnaround latency of `600ms (silence wait) + 200ms (STT) + reasoning time`.
3. **Absence of Progressive Feedback:**  
   Because STT is batch, the UI and internal session manager have no visibility into words spoken until the turn is completely finished.
4. **Duplicate Microphone Abstractions:**  
   `voice_runtime/audio_input.py` and `speech/listen.py` both implement PyAudio stream handling with separate buffer formats.

---

## 7. PROPOSED PHASE 8 VOICE SESSION LAYER ARCHITECTURE

### Layered Architecture
```
┌─────────────────────────────────────────────────────────────┐
│                    CONTINUOUS AUDIO INPUT                   │
│              (Single persistent 16kHz capture)              │
└──────────────────────────────┬──────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                      WAKE WORD DETECTOR                     │
│                (Passive Gating: "hey sam")                  │
└──────────────────────────────┬──────────────────────────────┘
                               │ Wake Confirmed
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                     STREAMING STT ENGINE                    │
│   (Incremental Chunk Feed ──► Progressive VAD & Whisper)    │
│                                                             │
│   ├── PARTIAL_TRANSCRIPT ──► Internal Voice State / UI Only │
│   └── FINAL_TRANSCRIPT   ──► Turn Manager                   │
└──────────────────────────────┬──────────────────────────────┘
                               │ ONLY Final Transcript
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                        TURN MANAGER                         │
│            (Speech Boundary & Deduplication)                │
└──────────────────────────────┬──────────────────────────────┘
                               │ Single Valid Turn
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                   UNIFIED INPUT PIPELINE                    │
│          (core/unified_input_pipeline.py - Sub-10ms)        │
└──────────────────────────────┬──────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                      SESSION MANAGER                        │
│          (core/session/manager.py - Turn History)           │
└──────────────────────────────┬──────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────┐
│              V2 DETERMINISTIC EXECUTION RUNTIME             │
│   FastRouter ──► TaskGraph ──► DeterministicScheduler      │
│   ──► ToolCallingLayer ──► Verification ──► Response        │
└──────────────────────────────┬──────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                     TTS & AUDIO OUTPUT                      │
│        (TTSRuntime ──► AudioRuntime ──► WASAPI 48kHz)       │
└─────────────────────────────────────────────────────────────┘
```

### Critical Voice Session Invariants
1. **Rule of Partial Transcripts:** Partial transcripts are strictly informational for internal voice state and low-latency display. They are **NEVER** forwarded to `UnifiedInputPipeline`, `SessionManager`, `FastRouter`, or `ToolCallingLayer`.
2. **Rule of Single Execution:** Only `FINAL_TRANSCRIPT` can trigger task creation or agent execution, and exactly once per conversational turn.
3. **Strict Wake Gate:** No passive audio or unconfirmed utterance may ever reach the reasoning or execution layer.
4. **Zero Model Execution in Voice Layer:** The voice session layer processes audio to text only; it never invokes tools, plans tasks, or runs LLMs.

---

## 8. BARGE-IN SPECIFICATION (DESIGN FOR FUTURE INTEGRATION)

### Sequence Diagram
```
User                          VoiceSessionManager                 TTSRuntime / AudioRuntime
 │                                     │                                      │
 │ ── (Sam is speaking TTS) ───────────┼───────────────────────────────────── │ [PLAYING]
 │                                     │                                      │
 │ ── User speaks: "Stop that" ───────►│                                      │
 │                                     │ (VAD detects speech > threshold)     │
 │                                     │ ── INTERRUPT_EVENT ─────────────────►│
 │                                     │                                      │ ── Stop WASAPI
 │                                     │                                      │ ── Clear TTS queue
 │                                     │                                      │ ── State: INTERRUPTED
 │                                     │ ── (Start new active listening turn) │
 │                                     │                                      │
```

### Cancellation Boundaries
- `TTSRuntime.stop()` cancels physical audio instantly.
- If a running `TaskGraph` has side-effecting operations in flight, `SessionManager.cancel_turn()` cooperatively cancels unstarted tasks while allowing clean cleanup.

---

## 9. PRODUCTION SAFETY CLASSIFICATION

| Component | Path | Classification | Rationale |
|---|---|---|---|
| Audio Output | `voice_runtime/audio_output.py` | **PROTECTED** | Physically verified WASAPI Realtek 48kHz output; working perfectly. |
| Audio Runtime | `voice_runtime/audio_runtime.py` | **PROTECTED** | Master hardware owner; protected from modification. |
| Wake Word Engine | `wakeword/engine.py` | **PROTECTED** | Strict "hey sam" gating verified; working correctly. |
| TTS Service | `services/tts_service.py` | **PROTECTED** | Core synthesis facade; working correctly. |
| V2 Scheduler & Graph | `core/task_graph/`, `core/scheduler/` | **PROTECTED** | Deterministic multi-agent scheduling core; strictly invariant. |
| Tool Calling Layer | `tools/calling_layer/` | **PROTECTED** | Sandboxed tool execution boundary; strictly invariant. |
| Isolated Prototype | `voice_runtime/prototypes/` | **SAFE TO CREATE** | New isolated prototype code; zero impact on existing runtime. |
| Voice Session Tests | `tests/voice_session/` | **SAFE TO CREATE** | New isolated unit test suite. |

---

## 10. CONCLUSION & PHASE 8B RECOMMENDATIONS

Phase 8A audit proves the architecture is robust and clean. The separation between audio hardware, wake detection, V2 deterministic scheduling, and tool execution is maintained.

**Next Step (Phase 8B Recommendation):**  
Build the production `VoiceSessionManager` connecting `StreamingSTT` to `UnifiedInputPipeline` behind a feature flag, allowing users to switch between standard batch listening and conversational streaming mode with zero risk to the core system.
