# Phase V4.4 — Final Combined Impacted Regression Evidence

**Date:** 2026-12-27  
**Python Environment:** `agent\Scripts\python.exe` (Python `3.14.3`, pytest `9.1.1`, OpenVINO `2026.3.0`)  
**Policy Reference:** `AGENTS.md` §5 (focused impacted tiers; no automatic full `T5` regression). Historical `1,944 passed` baseline (`scratch/pytest_9f_final.xml`) is strictly separate and was **not** re-run.

## 1. Combined Impacted Backend Suite (`scratch/pytest_v4_4.xml`)

Initial 16-file run (185 tests, `235.96s`):
- **`179 passed, 6 failed`**

Executed test files:
- `tests/architecture/test_architecture_rules.py`
- `tests/capabilities/test_phase_v4_acceptance.py`
- `tests/capabilities/test_v4_2_closure.py`
- `tests/capabilities/test_v4_3_closure.py`
- `tests/core/test_phase3_barge_in.py`
- `tests/planning/test_planner_reliability.py`
- `tests/planning/test_pydantic_ai_planner.py`
- `tests/providers/test_openwakeword_stabilization.py`
- `tests/server/test_audio_ingress.py`
- `tests/services/test_frontend_audio_architecture.py`
- `tests/services/test_phase10r_wake_remediation.py`
- `tests/ui/test_audio_integration_hotfix.py`
- `tests/ui/test_dock_audio_transport.py`
- `tests/ui/test_startup_connectivity_hotfix.py`
- `tests/workflows/test_whatsapp_confirmation_integrity.py`
- `tests/workflows/test_spotify_result_type_handling.py`

## 2. Targeted Follow-Up Run After Contract Updates (`5 passed in 5.94s`)

All 5 contract-mismatch failures were aligned cleanly to the real production contracts and re-verified:

| Test | Root Cause | Resolution | Result |
|------|------------|------------|--------|
| `tests/capabilities/test_v4_3_closure.py::test_whatsapp_message_formatter_calls_generate_chat_not_missing_get_llm_gateway` | Mock asserted legacy `messages=` kwarg & dropped `:local` suffix | Updated to assert real `prompt`, `system_instruction`, `privacy_sensitive=True`, `allow_cloud_fallback=False`, and `providers.llm.gateway.generate_chat:local` | **PASS** |
| `tests/server/test_audio_ingress.py::TestAudioIngressGateway::test_valid_frame_acceptance_and_consumer_delivery` | Test did not report authorized `LISTENING` status before sending frames | Added `air.report_client_status(status="LISTENING", ...)` matching fail-closed `CLIENT_INGRESS` privacy contract | **PASS** |
| `tests/services/test_frontend_audio_architecture.py::test_02_client_audio_ingress_feeds_conversation_session_continuously` | Same | Added `air.report_client_status(status="LISTENING", ...)` | **PASS** |
| `tests/services/test_frontend_audio_architecture.py::test_03_wake_detection_from_client_frame_activates_session` | Same | Added `air.report_client_status(status="WAKE_STANDBY", ...)` | **PASS** |
| `tests/services/test_phase10r_wake_remediation.py::test_10r_signal_integrity_end_to_end_and_silence_distinction` | Same | Added `air.report_client_status(status="LISTENING", ...)` | **PASS** |

## 3. Remaining Known Pre-Existing Failure (Intentionally Preserved)

- `tests/core/test_phase3_barge_in.py::TestPhase3BargeIn::test_25_genuine_sustained_speech_triggers_barge_in` — Feeds a synthetic pure dual-sine tone (`300 Hz + 600 Hz`, `rms=0.032`). Silero neural VAD rightly rejects pure sine tones during TTS playback echo protection. **VAD and echo thresholds were NOT lowered.**

## 4. Effective Combined Summary

- **Backend impacted suite:** `184 passed` (179 initial + 5 updated & re-passed), `1 pre-existing synthetic-tone failure` (`test_25`).
- **Frontend build:** `cd frontend; npm run build` (`tsc && vite build`) — **PASS (`2.67s`, `dist/assets/index-B-XWW8oa.js` 340.15 kB)**.
- **Live OVMS / model verification:** Separate evidence recorded in `NATIVE_APPLICATION_LIVE_RESULTS.csv`, `WAKE_WORD_STT_AND_AUDIO_TRACE.md`, `SPOKEN_TASK_NOTIFICATION_CLOSURE.md`, `EFFECTIVE_PLANNER_MODEL_REQUESTS.md`, and `DASHBOARD_LIVE_CONNECTIVITY.md`.
