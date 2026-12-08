# SAM Continuous Voice Architecture & Streaming Design Report (Phase 10)

## 1. Consolidated Voice & Execution Ownership Model

Phase 10 operates strictly inside the Phase `9R-C9` consolidated architecture:

```text
Desktop Browser/WebView2 Mic (AudioInputManager.ts, SAM1 Binary Frames, MAX_FRAME_AGE_MS=1500)
   └─▶ WS /ws/audio (server/audio_ingress.py: AudioIngressGateway)
          └─▶ AudioInputRuntime [mode=CLIENT_INGRESS] (sole capture gate & status tracker)
                 ├─ IDLE / WAITING_FOR_USER ─▶ WakeWordDetector (if armed) / pre-roll ring (6 frames)
                 └─ ACTIVE_LISTENING / TRANSCRIBING ─▶ ConversationSession (interaction/voice/session.py)
                        ├─ StreamingSTTEngine (chunked_retranscription outside _lock, bounded 30s)
                        ├─ TurnManager (max_turn_duration_sec >= 20s) + TranscriptQualityGate + EchoGate
                        └─▶ UnifiedInputPipeline ─▶ MainAgent (priority="interactive", 2 reserved slots)
                               ├─ CHAT fast-path ─▶ Gateway generate_chat(on_segment) ─▶ TTSRuntime.segment_text ─▶ WS Audio Out ─▶ AudioPlaybackManager.ts
                               └─ ACTION / TASK ─▶ Orchestrator ─▶ PlannerAgent ─▶ TaskStateStore ─▶ DeterministicScheduler (background semaphore)
```

---

## 2. Key Concurrency, Cycle-Freedom, and Backpressure Guarantees

1. **No Import Cycle With `bootstrap.composition`:**
   - `interaction/voice/session.py` exposes `register_runtime_status_resolver(...)` rather than importing `bootstrap.composition`.
   - `bootstrap/composition.py` binds `_current_runtime_status()` onto `interaction.voice.session`, keeping `bootstrap.*`, `contracts.*`, and `events.*` acyclic under `tests/architecture/test_architecture_rules.py`.
2. **Non-Blocking Streaming STT (`providers/stt/streaming_stt.py`):**
   - Audio buffers (`np.ndarray`) and state (`_stt_generation`, `_cancellation_token`) are copied under `self._lock`; `backend.transcribe` runs entirely outside `self._lock` so slow CPU/NPU transcription never starves concurrent `append_audio`, `reset`, or `cancel` operations.
   - Partial outputs require a loaded STT provider and matching generation/token before emitting observational `PARTIAL_TRANSCRIPT` UI events (`Voice` submissions still funnel cleanly through final transcript gates).
3. **Interactive Capacity Reservation (`agents/_concurrency.py`):**
   - `BoundedAgentCallRunner` bounds total work via `_semaphore` (`max_in_flight=8`) and background planning/execution via `_background_semaphore` (`max(1, max_in_flight - interactive_reserved_slots)`), reserving `2` slots when `max_in_flight >= 6` so `MainAgent.classify_sync` (`priority="interactive"`) remains responsive while background tasks run concurrently.
4. **Incremental Sentence Generation -> Segmented TTS (`providers/llm/` + `interaction/voice/tts.py`):**
   - `OpenRouterProvider.chat` parses SSE deltas incrementally, aborts immediately on `cancellation_token.is_cancelled`, and yields completed sentences via `on_segment` in `providers/llm/gateway.py` into `TTSRuntime.speak(...)` (skipping redundant final full-text replay when streamed).
   - Long replies split at sentence/word boundaries (`segment_text`, `max_chars=240`, `max_queued_segments=64`) with abort checks between chunks.
5. **Session-Bound Client Acks, Disconnect Wakeup & Reconnect Resync:**
   - `WS /ws` stamps `INITIAL_SNAPSHOT` with `runtime_instance_id`, synchronizes `CLIENT_MIC_STATUS`, validates `session_id` on `PLAYBACK_*` notifications, resets binary sequence tracking cleanly on `seq=0` reconnects (`AudioIngressGateway`), and immediately unblocks `TTSRuntime` playback waiters via `on_client_disconnected(...)`.
   - Frontend `AudioInputManager.ts` and `AudioPlaybackManager.ts` reset sequence/frame queues cleanly (`resetForReconnect`) and drop queued mic frames older than `1500ms`.

---

## 3. Speech Interruption vs Background Task Independence

- Saying `"stop talking"` / `"stop speaking"` (when assistant output or speaking state is active) invokes `interrupt_speech()` to cancel only the active `TTSRuntime` playback / LLM chat response generation and transitions `ConversationSession` to `WAITING_FOR_USER`.
- Durable tasks tracked in `TaskStateStore` / `DeterministicScheduler` are **not** cancelled unless an explicit task cancellation command is processed through `Orchestrator` / `TaskCancellationCoordinator`.
- Saying `"stop listening"` / goodbye transitions `ConversationSession` cleanly to `IDLE`.

---

## 4. Latency Stages & Observability

`core/latency_instrumentation.py` tracks bounded per-request timings (`_MAX_TRACKED_REQUESTS=256`, `OrderedDict` FIFO eviction) using `time.perf_counter()` across monotonic milestones:
- `SPEECH_ONSET` -> `STT_FIRST_PARTIAL` (`stt_partial_latency_ms`)
- `SPEECH_ENDPOINT` -> `STT_FINAL` (`endpoint_to_final_ms`)
- `BARGE_IN_DETECTED` -> `PLAYBACK_STOPPED` (`barge_in_stop_ms`)
- Combined end-to-end turn stages (`stt_latency_ms`, `tts_first_audio_ms`, `turn_dispatch`).

Privacy rule upheld: voice metrics snapshots expose counters and states only (`buffered_turn_chunks`, `idle_pre_roll_chunks`, `stt_buffer_samples`, `duplicate_admissions_prevented`, `self_echo_rejected`, `quality_gate_rejected`, `barge_in_count`, `partial_transcripts_emitted`) without leaking raw PCM audio or persistent sensitive transcript content.
