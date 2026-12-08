# Phase 9R-D — Voice & Real-Time Audio Certification (`07`)

---

## 1. Circular Import Resolution Caught & Fixed in Phase 9R-D

- **Observed Defect:** Running `pytest tests/services/test_voice_session.py` standalone failed at collection time with:
  `ImportError: cannot import name 'AudioOutput' from partially initialized module 'services.audio.audio_output' (most likely due to a circular import)`
  caused by eager package re-exports in `interaction/voice/__init__.py` importing `interaction/voice/tts.py`, whose module-level `from services.audio.audio_runtime import get_audio_runtime` imported `services/audio/audio_output.py` before `AudioOutput` existed.
- **Fix Applied (`interaction/voice/tts.py`):** Moved `get_audio_runtime` import inside `TTSRuntime.__init__`.
- **Verification:** `from services.audio.audio_output import AudioOutput` succeeds in a cold Python subprocess (`COLD_AUDIO_IMPORT_OK`, protected permanently by `tests/services/test_phase9c_voice_decoupling.py::test_cold_audio_output_import_without_circular_import_error` and `ACC-16`), and `tests/services/test_voice_session.py`, `test_voice_foundation.py`, and `test_phase9c_voice_decoupling.py` all pass cleanly.

---

## 2. Lock Discipline, Turn-Epoch Races & Hardware Boundary

- **ConversationSession Lock Safety (`interaction/voice/session.py`):** Non-blocking lock handling around TTS & pipeline submission; pre-admission `_turn_epoch` re-check discards stale voice turns across lock-free `Layer1IntentRouter` classification (`test_voice_session_pre_admission_races_discard_stale_turns`).
- **Transport Decoupling:** `interaction/voice/tts.py` has zero `server.*` imports; WebSocket audio egress binds via `register_audio_egress_handler` (`test_phase9c_voice_decoupling.py`).
- **Debug Audio Privacy:** `SAM_DEBUG_AUDIO_DUMP=1` required for debug WAV capture (`ROOT_WAV_CLUTTER=[]` verified post-run).
- **Hardware Exclusion (Category D/E):** Physical microphone PortAudio capture, WakeWord NPU live audio, and live speaker playback remain excluded under `TESTING=1` (`DEFERRED_LIVE_ENV`).
