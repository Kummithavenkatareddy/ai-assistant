# Voice Interaction, Lock Remediation & Transport Isolation Report (`9R-C7`)

## 1. Canonical Voice Consolidation (`interaction/voice/`)

Relocated voice coordination and turn management modules into `interaction/voice/` while keeping physical audio device drivers (`services/audio/*`) and wakeword hardware detectors (`services/wakeword/*`, `providers/wakeword/*`) cleanly outside `interaction/`:

- `interaction/voice/session.py` (`ConversationSession`, `ConversationSessionState`, `reset_conversation_session`)
- `interaction/voice/turn_manager.py` (`TurnManager`, `VoiceSessionManager`, `VoiceSessionState`, `reset_voice_session_manager`)
- `interaction/voice/tts.py` (`TTSRuntime`, `register_audio_egress_handler`, `clear_audio_egress_handler`, `reset_tts_runtime`)
- `interaction/voice/{events,runtime_state,quality_gate,speech_gate,speech_input,speak,listen,base_pipeline,pipeline,pipeline_factory,streaming_stt,local_conversation_runtime}.py`
- `interaction/voice/__init__.py` (`reset_voice_singletons()`)

Legacy paths under `services/voice/*.py` and `pipelines/voice/*.py` remain zero-logic compatibility shims pending `9R-C9`. Phase 10 streaming STT/TTS redesign was explicitly kept out of scope.

## 2. Phase 9A `ConversationSession` Lock Defect Fixed

- **Root Cause:** `ConversationSession._process_turn_async()` held `with self._lock:` across blocking TTS `speak("Goodbye!")` / `speak("Yes, I'm here.")`, `Layer1IntentRouter.classify()`, and synchronous `self._submit_to_pipeline(...)` (which invokes `MainAgent.classify_sync()`). Any concurrent barge-in (`trigger_barge_in()`, `interrupt()`) attempting to acquire `self._lock` stalled behind pipeline inference or TTS.
- **Fix Applied (`interaction/voice/session.py`):** Restricted `self._lock` strictly to state checks, state transitions, and turn/request ID allocation; executed `speak(...)`, `Layer1IntentRouter.classify()`, and `_submit_to_pipeline()` **outside** `self._lock`. Verified by unit test `test_conversation_session_releases_lock_during_pipeline_submission_and_barge_in` and Scenario `39`.

## 3. Transport & Dimension Isolation

- **Decoupled Audio Egress (`tts.py` <-> `server/ws.py`):** Removed all `from server.ws import ws_manager` imports from `interaction/voice/tts.py`. Replaced with `register_audio_egress_handler(has_clients, send_audio, cancel_audio)`, registered by `WebSocketConnectionManager._register_audio_egress()`.
- **Non-Blocking EventBus Delivery & Dimension Separation:** `server/ws.py` subscribes with `non_blocking=True` (bounded 2-worker executor) so slow/stalled WebSockets never stall EventBus publishers, while voice transitions (`LISTENING`, `INTERRUPTED`) update `voice_input_state` / `speech_playback_state` without clobbering `RUNNING` or `WAITING_FOR_USER` task states.
