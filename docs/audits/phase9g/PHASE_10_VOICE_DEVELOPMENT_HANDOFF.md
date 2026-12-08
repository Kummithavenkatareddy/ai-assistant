# SAM — Phase 10 Continuous Voice Development Handoff (Phase 9G)

**Purpose:** Technical baseline and readiness handoff from stabilized orchestration/runtime (Phase 9G) to Phase 10 continuous voice development. Phase 10 voice features were NOT started during Phase 9G.

---

## 1. Current Verified Voice Architecture Inventory

### A. Frontend Physical Audio Ownership ([frontend/src/services/audio/](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/services/audio/))
- **Capture ([AudioInputManager.ts](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/services/audio/AudioInputManager.ts)):**
  - Single physical microphone owner (`navigator.mediaDevices.getUserMedia`) using `AudioWorklet` (with `ScriptProcessor` fallback), capturing `16kHz` mono PCM16 frames (`80ms` / `1280` samples) packed as binary `SAM1` frames over WebSocket (`MAX_QUEUE_DEPTH = 50`).
  - Telemetry & lifecycle state (`UNINITIALIZED`, `PERMISSION_REQUIRED`, `REQUESTING_PERMISSION`, `READY`, `LISTENING`, `STOPPING`, `STOPPED`) wired cleanly to [App.tsx](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/App.tsx).
- **Playback ([AudioPlaybackManager.ts](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/services/audio/AudioPlaybackManager.ts)):**
  - Single physical speaker owner via Web Audio API receiving chunked binary `SAM2` audio egress frames (`IDLE`, `BUFFERING`, `PLAYING`, `COMPLETED`, `INTERRUPTED`, `ERROR`), tracking `cancelledRequestHashes`, and reporting `PLAYBACK_STARTED` / `PLAYBACK_COMPLETED` / `PLAYBACK_INTERRUPTED` back to backend WebSocket (`ws.py`).

### B. Backend Transport & Client Ingress ([server/audio_ingress.py](file:///c:/Users/kvred/projects/ai-assistant/server/audio_ingress.py), [server/ws.py](file:///c:/Users/kvred/projects/ai-assistant/server/ws.py), [audio_input_runtime.py](file:///c:/Users/kvred/projects/ai-assistant/services/audio/audio_input_runtime.py))
- `AudioIngressGateway.process_binary_frame` unpacks `SAM1` 32-byte Big-Endian headers, validates magic (`b"SAM1"`), version `1`, `16000Hz` mono, `1280` samples (`MAX_FRAME_SIZE_LIMIT = 10240`), tracks per-session sequence gaps (`frames_dropped`), decodes PCM16 -> normalized float32, and feeds `AudioInputRuntime.feed_client_frame`.
- `AudioInputRuntime` defaults to `mode="CLIENT_INGRESS"` so the backend avoids opening duplicate physical PyAudio streams when desktop frontend clients own audio capture.
- `TTSRuntime` ([interaction/voice/tts.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/tts.py)) checks `_SCOPED_AUDIO_EGRESS` / `_audio_egress_send` (`server/ws.py:send_tts_audio_sync`) to stream `SAM2` frames back to connected clients, enforcing a `15.0s` max synthesized duration limit and `SAM_DEBUG_AUDIO_DUMP=1` opt-in isolation.

### C. Turn Coordination, Gating & Providers ([interaction/voice/](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/), [providers/](file:///c:/Users/kvred/projects/ai-assistant/providers/))
- **`ConversationSession` ([session.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/session.py)):** State machine (`IDLE -> ACTIVATING -> ACTIVE_LISTENING -> TRANSCRIBING -> INPUT_READY -> PROCESSING -> SPEAKING -> WAITING_FOR_USER`, plus `INTERRUPTING`), barge-in handling (`_handle_barge_in` invalidates generation/epoch and halts TTS while leaving background tasks untouched), non-blocking release of `self._lock` before `_submit_to_pipeline` and `speak()`.
- **`TurnManager` & `VoiceSessionManager` ([turn_manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/turn_manager.py)):** Silero VAD / energy speech boundaries (`min_silence_ms=800`, `min_speech_duration_ms=250`, `max_turn_duration_sec=10.0`), streaming STT idempotency (`_finalized_turn_keys` ensures partial transcripts stay telemetry-only while `FINAL_TRANSCRIPT` submits once).
- **Pre-Admission Gates:** [TranscriptQualityGate](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/quality_gate.py) (filters Whisper hallucinations/low confidence/loops) -> [IntentionalSpeechGate](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/speech_gate.py) (`ACCEPT` / `UNCERTAIN` / `DISCARD`) -> `Layer1IntentRouter` -> `UnifiedInputPipeline.submit(source="VOICE", ...)`.
- **Pipeline / Provider Implementations:** `OpenWakeWordDetector` (`providers/wakeword/openwakeword_provider.py` + `services/wakeword/speaker_verifier.py`), `StreamingSTTEngine` (`providers/stt/streaming_stt.py` + Faster-Whisper / OpenVINO), `LocalVoicePipeline` / `CloudVoicePipeline` / `SarvamVoicePipeline`, started from `services/assistant_manager.py`.

---

## 2. Current Verified Voice Baseline Counts

- **Backend Voice (`T2` impacted run via `scripts/select_tests.py --subsystem voice --tier T2 --run`):** `10` target files -> **`65 passed in 24.54s`** (`27.26s` total selector wall time).
  Includes `test_audio_ingress.py`, `test_phase9c_voice_decoupling.py`, `test_tts_debug_audio_control.py`, `test_voice_foundation.py`, `test_voice_session.py`, `test_openwakeword_stabilization.py`, `test_stt_startup_resolution.py`, plus `T0` contract/bootstrap/registry checks.
- **Frontend Audio (`AudioInputManager.test.ts`, `AudioPlaybackManager.test.ts`):** `2` test files -> **`12 passed in 1.59s`**.
- **Not Audited/Exercised Under Real Hardware (`T4` on-demand):** Live microphone acoustic echo cancellation (AEC) under room noise, OpenVINO NPU Whisper caching latency, and physical Kokoro ONNX prosody/timing were intentionally isolated under offline `TESTING=1`.

---

## 3. Identified Concrete Technical Risks & Priorities for Phase 10

1. **Coexisting Overlapping Voice Coordinators (`High Priority`):**
   - `AssistantManager.start()` (`services/assistant_manager.py`) currently initializes `AudioInputRuntime` + `ConversationSession`, AND when `CONTINUOUS_LISTEN=true` in `LOCAL` mode also starts `WakeWordSupervisor(self._run_loop)` which branches separately into `VoiceSessionManager` (`voice_mode == "streaming"`), `CloudVoicePipeline`, or `SpeechService.listen()`.
   - Additionally, `TurnManager.py` docstring still references retired `FastRouter`/`ActionExecutor`, and `LocalVoicePipeline` (`providers/voice/local_voice.py`) delegates to `VoiceSessionManager` + `TTSService` separately from `ConversationSession`.
   - **Phase 10 Recommendation:** Unify live continuous client-ingress voice around a single authoritative owner (`ConversationSession` backed by streaming VAD + streaming STT + `UnifiedInputPipeline`) and retire redundant parallel turn loops.
2. **Thread-Blocking STT & Client-Playback Timeout Fallback (`High Priority`):**
   - In `ConversationSession._process_turn_async()`, `provider.transcribe(audio_data)` runs synchronously on the worker thread, and `TTSRuntime._worker_loop` blocks waiting up to `expected_dur + 4.0s` on `_client_playback_event` if a frontend disconnects before emitting `PLAYBACK_COMPLETED`.
   - **Phase 10 Recommendation:** Use cancellation-aware streaming STT + non-blocking async egress wait tied directly to WS disconnect / `PLAYBACK_INTERRUPTED` cancellation so reconnect or barge-in clears playback wait immediately instead of holding the TTS worker up to `expected_dur + 4.0s`.
3. **WS Reconnect vs Voice Session & Audio Ingress State Continuity (`Medium Priority`):**
   - `AudioIngressGateway` holds `IngressSessionState` in process memory (`_sessions`) keyed by `session_id` and cleans it on `ws_manager.disconnect`. During flaky WebSocket reconnects or backend restarts while a voice conversation session is active, frontend `AudioInputManager` and backend `ConversationSession` need explicit session resynchronization (`CLIENT_READY` / `session_id` continuity + clearing stale half-buffered turn audio).
4. **Full-Duplex Barge-In & Echo Isolation (`Medium Priority`):**
   - Backend barge-in in `ConversationSession` currently triggers off `rms_thresh` / `rms >= 0.035` + `TurnManager.detect_speech_chunk` across consecutive frames even if speaker bleed hits the mic (`Frontend getUserMedia` enables browser `echoCancellation: true`, but hardware AEC differs across Windows drivers). Real acoustic barge-in tuning (`T4` hardware harness) is needed in Phase 10 so TTS playback never self-interrupts while user barge-in remains fast without interrupting unrelated background DAG tasks in `DeterministicScheduler`.
5. **Fast Voice Regression Loop:**
   - Phase 10 developers should iterate with:
     `.\agent\Scripts\python.exe scripts/select_tests.py --subsystem voice --tier T2 --include-frontend --run`
     (`~27s` total vs `51+m` legacy full runs), escalating to `--tier T3` before merging changes touching `interaction/input_pipeline.py`, `contracts/`, or `server/ws.py`.
