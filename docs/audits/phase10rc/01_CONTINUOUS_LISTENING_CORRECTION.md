# SAM Phase 10R-C — Persistent Active Listening, Voice-State Reconciliation & Task Independence

**Status:** `CLOSED — FUNCTIONALLY ACCEPTED (Owner-Operated Live Browser Acceptance PASSED; 12 Engineering Defects Carried Open to Phase 11 Mandatory Opening Gate)`

> **Evidence Note:** `03_FINAL_LIVE_RUNTIME_CORRECTION.md` does not exist in `docs/audits/phase10rc/` (nor elsewhere in `docs/`). All post-acceptance engineering defects identified in the December 4 evening trace are therefore recorded as **OPEN** and carried into the mandatory opening gate of Phase 11 rather than reopening another Phase 10 remediation cycle.

---

## 1. Root Causes Identified in the December 4 Runtime Logs (`11:00:36–11:04:50`)

1. **`SESSION_STATE_CHANGED` Payload Shadowing in `server/ws.py` (`WP2` — Primary Cause of `"Passive wakeword listening"` Regression):**
   - `events/state.py:emit_event("SESSION_STATE_CHANGED", data)` wraps `data` inside `payload["data"]` while setting `payload["state"] = "SESSION_STATE_CHANGED"`.
   - `server/ws.py:_on_event_bus_event()` evaluated `payload.get("state") or data_inner.get("state")`, which resolved to the outer literal `"SESSION_STATE_CHANGED"` instead of the session state `"WAITING_FOR_USER"` / `"ACTIVE_LISTENING"`.
   - Consequently `frontend/src/App.tsx` received `msg.state === "SESSION_STATE_CHANGED"`, `orbPresentation.ts` fell through every active voice branch to `else if (state.listening)` (`"Passive wakeword listening"` / `'Standby — say "Hey SAM"'`), and `websocketService.ts` wrote `"SESSION_STATE_CHANGED"` into `systemState`.
2. **Unconditional `IDLE` Reset in `ConversationSession.recover_from_error()` (`WP1`):**
   - Whenever the frontend sent `CLIENT_MIC_STATUS: "LISTENING"` (`server/ws.py:964`), `ConversationSession.recover_from_error()` unconditionally transitioned `WAITING_FOR_USER` / `ACTIVE_LISTENING -> IDLE` even when the session was not in `ERROR`.
3. **Startup `UnboundLocalError` on `os` (`WP1/WP3`):**
   - In `services/assistant_manager.py:start()`, `os.environ.get("TESTING")` ran at line 276 before nested `import os` statements inside the same function body (`11:00:48,175`), aborting wake-cue warmup (`TTSWakeCueWarmup`).
4. **Actionable Task Waiting for 15s Watchdog (`WP4`):**
   - At `11:02:17,962`, `UnifiedInputPipeline.submit()` durably admitted `"play some songs."` (`ACTIONABLE_TASK`), but emitted only `INPUT_ACCEPTED` and never notified `ConversationSession`, leaving `ConversationSession` in `PROCESSING` until `[SESSION] Watchdog timeout in PROCESSING (15s)` fired at `11:02:32,817`. Moreover, `_on_task_finished()` listened to `TASK_*` instead of canonical `ORCHESTRATOR_TASK_FINALIZED`.
5. **Follow-Up Speech Gate Rejection, False Barge-In & `interrupt_speech` Import Recursion (`WP5`):**
   - Natural continuous-session utterances without an imperative prefix (`"I'm so happy to be here."` at `11:01:49,743`, `"kinesh h4 news in chrome"` at `11:03:53,807`) scored `0.40–0.45` (`UNCERTAIN` < `0.65`) and were dropped.
   - During `PROCESSING`, `2` frames at low RMS (`0.0127–0.0156`) triggered false barge-in (`11:01:22,803`, `11:01:47,203`, `11:03:47,281`), spawning short hallucination rejections (`"Oh."`, `"Bye."`, `"Thank you."`) and calling `providers/voice/local_voice.py:interrupt()`, which failed with `cannot import name 'interrupt_speech' from 'interaction.voice.tts'`.
6. **Kokoro `AUDIO_DURATION_LIMIT` Rejection (`17.94s > 15.0s`) & Dropped Incremental Streaming (`WP6`):**
   - `"What is Rag?"` (`383` chars at `config/settings.json` `tts.speed = 0.8`) exceeded 15s (`17.94s` at `11:03:10,396`) because `TTSRuntime.segment_text(max_chars=240)` exceeded 15s at `0.8x` speed and `providers/llm/local_conversation_provider.py` ignored `gateway.py`'s `on_text_chunk` streaming callback.
7. **`MainAgent` 15s Timeout Extended to ~25s + Stale Turn Re-Generation on Qwen (`WP7`):**
   - After `MainAgent` hit `asyncio.TimeoutError` at `11:03:55,458` (`15.01s`), `asyncio.run(...)` blocked until `11:04:05,381` (`+9.92s`) in `loop.shutdown_default_executor()` waiting on `OpenRouterProvider.chat()` (which also fell back to non-streaming after a streaming timeout), and `UnifiedInputPipeline` re-called `sess.create_generation(turn_id)` and invoked Qwen before discarding `VOICE_GENERATION_DISCARDED` at `11:04:06,882`.

---

## 2. Implemented Changes

- **`server/ws.py`**: Fixed `SESSION_STATE_CHANGED` extraction to prioritize `data_inner.get("state")` and exposed passive OpenWakeWord diagnostics in `_build_voice_readiness` (`voice_session_active`, `wakeword_model_loaded`, `wakeword_detector_active`, `wakeword_frames_processed`, `last_wakeword_inference`, `last_wakeword_score`, `microphone_signal_level`).
- **`frontend/src/App.tsx`, `frontend/src/services/websocketService.ts`, `frontend/src/types/events.ts`, `frontend/src/state/orbPresentation.test.ts`**: Prevented `SESSION_STATE_CHANGED` from overwriting `systemState`, safely extracted `msg.data?.state`, kept continuous listening copy active across voice processing states, and rebuilt production `frontend/dist`.
- **`services/assistant_manager.py`**: Moved `import os` to module scope so `start()` runs `warmup_wake_cues()` cleanly.
- **`interaction/voice/session.py`**: Added `reason`/`owner` tracing on state changes; guarded `recover_from_error()` to only reset from `ERROR`; subscribed `TASK_ADMITTED` & `ORCHESTRATOR_TASK_FINALIZED` with `notify_task_admitted()` for immediate return from `PROCESSING` -> `WAITING_FOR_USER`; raised `PROCESSING` barge-in threshold to `3` frames & `rms >= 0.018` (`0.032` unvoiced); kept `SPEAKING` active until final queued segment (`has_more_segments`); propagated turn `CancellationToken`.
- **`interaction/voice/speech_gate.py`**: Promoted non-casual multi-word / conversational follow-ups inside active sessions (`ACTIVE_LISTENING`, `WAITING_FOR_USER`, `TRANSCRIBING`, `INPUT_READY`, etc.) to `ACCEPT` while keeping `IDLE` and casual noise filtering intact.
- **`interaction/input_pipeline.py` & `interaction/voice/speak.py`**: Emitted `TASK_ADMITTED` on durable `ACTIONABLE_TASK` admission; passed/honored turn `CancellationToken` before & after `MainAgent.classify_sync` and preserved invalidated turn generation state; prevented duplicate `SAM_RESPONSE` events during incremental chat segments (`emit_user_event=False`); avoided duplicate `TTSService.interrupt()` on `LOCAL` pipelines.
- **`interaction/voice/tts.py`**: Added speed-aware segmentation (`effective_segment_char_limit()` -> `132` chars at `speed=0.8`), adaptive bisection before rejecting at `> 15.0s`, and `has_more_segments` lifecycle metadata.
- **`providers/llm/local_conversation_provider.py`, `providers/llm/gateway.py`, `providers/llm/openrouter_provider.py`, `providers/llm/pydantic_ai_adapter.py`, `agents/main_agent.py`**: Wired `on_text_chunk` to Qwen `streamer_callback`; skipped secondary non-streaming retry on OpenRouter `Timeout`/cancellation; added `model_request_cancellation_scope` with daemon-thread execution so timeout/cancellation exits promptly without blocking `asyncio.run` executor teardown.
- **`providers/voice/local_voice.py`**: Fixed `interrupt()` to delegate directly to `get_tts_service().interrupt()` without recursion or `ImportError`.

---

## 3. Verification Summary

- **Backend Impacted Suite:** `109 passed in 43.50s` (`pytest` across `tests/services/test_phase10rc_continuous_listening.py`, `test_phase10rb_voice_responsiveness.py`, `test_phase10r_wake_remediation.py`, `test_phase10_continuous_voice.py`, `test_wake_diagnostics.py`, `tests/core/test_phase3_barge_in.py`, `tests/routing/test_main_agent_reliability.py`, `tests/routing/test_main_agent_voice_text_parity.py`, `tests/pipelines/test_unified_input_pipeline.py`, `tests/server/test_audio_ingress.py`, `tests/services/test_frontend_audio_architecture.py`, `tests/services/test_phase9c_voice_decoupling.py`, `tests/agents/test_phase9r_c4_agents_and_concurrency.py`).
- **Frontend Tests & Build:** `74 passed` across 11 Vitest files (`npm.cmd test -- --run`) and `tsc && vite build` exited `0` (`dist/assets/index-CGuIwEGL.js`).
- **Wakeword Artifact Check:** `python scripts/diagnose_wakeword_model.py` exited `0` (`models/wakeword/hey_sam.onnx`, `threshold=0.380`, positive WAV `max_score=0.9673`, `confirmed_events=1`; silence `max_score=0.0007`).
- **Real Kokoro Multi-Segment Check:** `TTSRuntime` (`speed=0.8`, `af_heart`) segmented a 338-char RAG explanation into `4` segments `[39, 127, 77, 94]` chars producing `[3.18s, 10.73s, 5.95s, 6.27s]` (max `10.73s <= 15.0s`).
- **Architecture Suite Note:** Earlier combined run showed 1 pre-existing cycle failure in `test_dependency_cycle_scc_baseline_does_not_grow` (`interaction.routing.layer1_router <-> interaction.routing.pending_resolver`, untouched by Phase 10R-C). Full offline `T5` suite was intentionally omitted per `AGENTS.md` §5.

---

## 4. December 4 Evening Live Runtime Reconciliation (`22:12:26–22:19:06`) & Closure

### Owner-Reported Live Acceptance
- All `13` live interactive scenarios via `python main.py --server` and the browser runtime were completed and reported **PASSED** by the repository owner.

### Independently Logged Runtime Evidence (`logs/sam.log`, `22:12:26,877–22:19:06,625`, `21,215` lines)
- **Wakeword Detections & Reactivation:** Two confirmed `hey sam` neural detections at scores `0.912` (`22:13:44,762`) and `0.965` (`22:18:04,125`), cleanly resuming passive wakeword detection after explicit exit and reactivating on speech.
- **Persistent Continuous Session:** Initial activation at `22:13:44,762` remained continuously open for **`~252.88s`** (~253s) across multi-turn speech and task execution until explicit user exit (`"Stop listening."` -> `INPUT_READY -> IDLE reason=explicit_exit:stop listening` at `22:17:57,642`).
- **Zero-Drop Ingress & Request Throughput:** Audio ingress session `sess_6ca61449e7e6` received **`3,609` frames with `0` dropped frames** (`frames_received=3609 frames_dropped=0` at `22:19:02,869`); **`14` voice requests** were submitted (`UnifiedInputPipeline.submit(source="VOICE", ...)`).
- **Contextual Follow-Ups & Task Execution:** Multi-turn contextual conversation succeeded (e.g., `"explain artificial intelligence"` -> `"explain it in simpler words"`). `"open notepad"` (`22:16:11,122`) returned the voice session immediately to `WAITING_FOR_USER` upon `TASK_ADMITTED` (`22:16:11,282`) and completed with **Level 2 independent verification** (`VerifierAgent`: `VERIFIER_EVIDENCE_EVALUATED` + `VERIFIER_VERIFICATION_PASSED`, `Launched/Focused notepad` at `22:16:12,985`).
- **Live Barge-In & Classification Cancellation:** Live barge-ins during `SPEAKING` and `PROCESSING` promptly cancelled in-flight `MainAgent` model classification (`VOICE_GENERATION_DISCARDED reason='turn_cancelled_during_classification'` at `22:14:58,218`, `22:15:51,564`, `22:16:08,044`, `22:17:33,484`).
- **Items Not Independently Evidenced in This Specific Trace:** **Calculator execution** (`"calculator"` rejected as `UNCERTAIN` at `22:15:43,053`; `"one calculator"` interrupted at `22:16:08,040`) and **uninterrupted 60-second acoustic silence** are **owner-reported PASSED** but are not independently established by the `22:12:26–22:19:06` trace.

---

## 5. Open Engineering Defects Carried to Mandatory Phase 11 Opening Gate (`12` Items)

1. Cross-turn task-finalization race previously demonstrated remains unverified against the exact race condition in the evening trace.
2. `TASK_ADMITTED` callback diagnostic log still prints empty `task_id=` (`22:16:11,282: [SESSION] Background task admitted (task_id=)`) because `emit_event` nests `task_id` inside `payload["data"]`.
3. Potential delayed TTS lifecycle events affecting newer conversational turns remain open.
4. `PROCESSING` 15s watchdog fired (`22:14:42,413`) ~48ms before `MainAgent` model classification timeout fallback completed (`22:14:42,461`).
5. Spoken `"mute microphone"` (`22:18:14,434`) routed through `PlannerAgent` OpenRouter planning (~23.05s, `23049.5ms`) to `desktop.media_control` (`No media key mapping for: mute_microphone` -> task `FAILED`; SpotifyAutomation failure path reported by owner).
6. Simple conversational requests and readiness queries still triggered unnecessary OpenRouter cloud `MainAgent` classification calls (e.g., `8.3s`, `15.0s`, `7.5s`, `13.7s`, `8.6s`).
7. Excessive partial OpenVINO Whisper inferences (`71` `[STT_STAGE_METRICS]` calls across the session; `8` `REJECT` subtitle hallucinations) and intermittent `UNCERTAIN`/filtered utterances (`"calculator"`, `"so"`).
8. Missing or insufficient deterministic spoken task acknowledgements and spoken outcome feedback (`"open notepad"` / `"mute microphone"`).
9. Incorrect registry path in [capabilities/desktop/app_actions.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/app_actions.py#L52) (`C:\Users\kvred\projects\config\apps.json` missing `Errno 2` logged at `22:16:11,532`, although Notepad succeeded via `AppResolver`).
10. Inaccurate `0.0s` task `duration_seconds` telemetry on finalized task events (`22:16:12,985`, `22:18:39,129`).
11. Pre-existing `Layer1IntentRouter` / `PendingInteractionResolver` dependency cycle (`test_dependency_cycle_scc_baseline_does_not_grow`).
12. Bounded resource-accounting verification required for cancelled daemon-thread provider calls (`_run_cancellable_daemon_call` detached worker accounting under sustained cancellations).
