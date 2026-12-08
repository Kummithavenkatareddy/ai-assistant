# Phase 9R-C6: Independent State Dimensions & Voice/Task Isolation Report

**Phase:** `9R-C6`  
**Authoritative Modules:** `events/state.py`, `events/user_stream.py`, `core/request_context.py`  
**Compatibility Shims:** `core/events.py`, `core/user_event_stream.py`

---

## 1. Separation of Concerns

UI indicator labels, microphone/VAD metrics, voice conversation turns, and durable multi-step task lifecycles operate on independent cadence boundaries. Phase `9R-C6` ensures transient audio/voice events (such as barge-in interruptions) never overwrite durable task records in `TaskStateStore`.

## 2. Independent Runtime Dimensions in `events/state.py`

`events/state.py` tracks explicit thread-safe dimensions alongside backward-compatible `get_system_state()`:

- `voice_input_state`: updated on `LISTENING`, `CAPTURING`, `TRANSCRIBING`, `IDLE`
- `speech_playback_state`: updated on `SPEAKING`, `TTS`, `INTERRUPTED`
- `conversation_state`: updated on `THINKING`, `RESPONDING`
- `pending_clarification`: boolean flag
- Exposed safely via `update_runtime_dimension()`, `get_runtime_dimensions()`, and `events.projections.runtime.project_runtime_readiness()`, reset cleanly via `reset_runtime_state()` in test teardown.

## 3. Unidirectional Request Context Decoupling (`core/request_context.py`)

To keep `events/` strictly dependency-free from `core/` and avoid a `events.state -> core.request_context -> logs.logger -> ...` cycle:

- `events/state.py` exposes `register_request_id_resolver()` and internal `_resolve_request_id()`.
- `core/request_context.py` registers `get_request_id` unidirectionally into `events.state`.
- Result: `events/` imports zero `core/` or `logs/` modules while preserving `request_id` correlation fields on emitted event payloads (`test_dependency_cycle_scc_baseline_does_not_grow` and `test_dependency_direction_phase9r_c6_boundaries` pass).

## 4. Compatibility Shims

- `core/events.py`: Forwards all state accessors and emitters from `events.state`, using module-level `__getattr__` (PEP 562) so reads of `audio_frames_received` / `vad_active` remain live across reloads.
- `core/user_event_stream.py`: Forwards `emit_user_event` and `VALID_USER_EVENT_TYPES` from `events.user_stream`.
