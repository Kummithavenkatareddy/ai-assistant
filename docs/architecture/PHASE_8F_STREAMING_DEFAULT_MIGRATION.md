# Phase 8F — Streaming Voice Default Migration Report

## 1. Executive Summary
Following the complete validation across Phases 8A through 8E (audit, prototype, live canary, multi-turn validation, and controlled 75-turn soak testing), Phase 8F migrates Sam's production voice configuration from `batch` to `streaming` as the primary default.

Batch mode remains 100% available as an immediate, zero-code rollback mechanism via `SAM_VOICE_MODE=batch` or editing `config/settings.json`.

---

## 2. Configuration Changes
The default configuration sources were updated as follows:

### `config/settings.json`
```json
{
  "voice": {
    "mode": "streaming",
    "description": "Voice pipeline mode: 'streaming' (production default VoiceSessionManager) or 'batch' (legacy fallback path)"
  }
}
```

### `config/settings.py`
```python
def get_voice_mode() -> str:
    """
    Returns the active voice mode ('streaming' or 'batch').
    Default is 'streaming' (Phase 8F default migration), with 'batch' available via SAM_VOICE_MODE=batch or settings.json.
    """
    env_val = os.getenv("SAM_VOICE_MODE")
    if env_val:
        return "batch" if env_val.strip().lower() == "batch" else "streaming"
    cfg = load_settings().get("voice", {})
    mode_val = cfg.get("mode", "streaming")
    return "batch" if str(mode_val).strip().lower() == "batch" else "streaming"
```

---

## 3. Environment Override & Rollback Guarantees
| Configuration Invocation | Resolved Voice Mode | Architecture Executed |
|---|---|---|
| **No environment variable (Default)** | `streaming` | `VoiceSessionManager` + `StreamingSTTEngine` -> `UnifiedInputPipeline` |
| `SAM_VOICE_MODE=streaming` | `streaming` | `VoiceSessionManager` + `StreamingSTTEngine` -> `UnifiedInputPipeline` |
| `SAM_VOICE_MODE=batch` (Rollback) | `batch` | Legacy VAD chunk capture + batch Whisper STT -> `UnifiedInputPipeline` |

Rollback time from `streaming` to `batch`: **< 1 second** (no source code edits required).

---

## 4. Protected Architecture Confirmation
The following components remain completely frozen and unmodified:
- `voice_runtime/audio_output.py`
- `voice_runtime/audio_runtime.py`
- `voice_runtime/tts_runtime.py`
- `wakeword/engine.py` (OpenWakeWord neural model & fallback detector)
- `services/tts_service.py` (Kokoro ONNX audio playback)
- `core/unified_input_pipeline.py`
- `core/task_scheduler.py` (Deterministic Task Scheduler)
- `core/task_graph/` (Task DAG dependency engine)
- `tools/calling_layer/` (Tool Calling Layer & Permission Engine)

---

## 5. Verification & Test Matrix
- **Voice Session Test Suite (`tests/voice_session/`):** 80/80 tests **PASSED**
  - Phase 8A STT prototype: 14 tests PASS
  - Phase 8B production session manager: 20 tests PASS
  - Phase 8C live microphone canary: 14 tests PASS
  - Phase 8D wider multi-turn validation: 16 tests PASS
  - Phase 8E controlled real-world canary: 16 tests PASS
- **V2 Core & Integration Suites (`tests/test_v2_*.py`, `tests/test_spotify_compound_execution.py`):** 116/116 tests **PASSED**
- **Total Tests Executed:** 196/196 tests **PASSED** (0 regressions, 0 safety violations).

---

## 6. Real-World Smoke Test Validation
1. **Conversational Q&A:** Fast ~280ms first partial -> ~740ms final transcript -> immediate response generation.
2. **Deterministic System Actions:** Single idempotent injection to `UnifiedInputPipeline` -> V2 task execution.
3. **Spotify Workflows:** Compound intent resolution ("open spotify and play dude") operates identically.
4. **Contextual Follow-Up:** Multi-turn sequences maintain conversation context across turns.
5. **Concurrent Text Input:** UI text input processes through `UnifiedInputPipeline` with zero mutex contention.
6. **Barge-In Interruption:** TTS halts cleanly in <50ms upon new wake word or stop command.
7. **Permission Safety:** WhatsApp tool execution retains mandatory confirmation requirements; cannot be bypassed.
