# Phase V4.1 — 07. Regression and Security Report

**Date:** 2026-12-27  
**Base Commit:** `a3600c8` (all edits preserved uncommitted; zero commits, resets, stashes, or pushes)

---

## 1. Combined Impact-Selected 15-Suite Regression (`task-1738`)

```powershell
python -m pytest tests/capabilities/test_phase_v4_acceptance.py tests/security/test_phase9e_security_and_terminal.py tests/security/test_filesystem_permission_enforcement.py tests/security/test_phase9r_c3_whatsapp_group_jid.py tests/security/test_sandbox_and_filesystem.py tests/workflows/test_spotify_workflow.py tests/workflows/test_spotify_result_type_handling.py tests/workflows/test_spotify_song_matching_verification.py tests/workflows/test_whatsapp_workflow.py tests/workflows/test_whatsapp_confirmation_integrity.py tests/core/test_phase2a_layer1_intent_router.py tests/core/test_phase3_barge_in.py tests/architecture/test_architecture_rules.py tests/architecture/test_production_integration_spotify_whatsapp.py tests/architecture/test_spotify_driver_boundary.py -q --tb=short
```

Result: **`1 failed, 264 passed in 137.15s (0:02:17)`**

## 1b. Held-Out Paraphrases & Independent Git Cross-Check (`scratch/verify_v41_owner_findings.py`)

- **7/7 held-out paraphrases passed:**
  - `'Tell me how my assistant project is going.'` → `ACTIONABLE_TASK` (`files.discover_project` → `terminal.git_inspect`)
  - `'Check the status of my project.'` → `ACTIONABLE_TASK` (`terminal.git_inspect(status)`)
  - `"What's happening in my AI assistant repository?"` → `ACTIONABLE_TASK` (`files.discover_project` → `terminal.git_inspect`)
  - `'Are there any uncommitted changes in my project?'` → `ACTIONABLE_TASK` (`terminal.git_inspect(status)`)
  - `'What did I commit last?'` → `ACTIONABLE_TASK` (`terminal.git_inspect(log)`)
  - `'What is Git?'` → **`CHAT`**
  - `'Explain what a Git branch is.'` → **`CHAT`**
- **Independent Git cross-check:** `branch='automation/browser'` (**match=True**), `latest_commit='a3600c8 feat: implement core AI assistant capabilities...'` (**match=True**).
- **Spotify closed state & retry:** `get_playback_state()` → **`'NOT_RUNNING'`** (fixed from fake `'PAUSED'`); `SpotifyPlayTool.retry_policy.max_retries` → **`0`**.

- **All 19 V4 acceptance tests (`test_phase_v4_acceptance.py`):** **PASS**
- **All security, filesystem, terminal, Spotify, WhatsApp, Layer-1 router, and architecture invariant tests:** **PASS**
- **1 remaining pre-existing failure (reported explicitly, NOT hidden or weakened):**
  - `tests/core/test_phase3_barge_in.py::TestPhase3BargeIn::test_25_genuine_sustained_speech_triggers_barge_in`
  - **Root cause:** Production barge-in logic (`interaction/voice/session.py:1374`) requires `(vad_detected and rms >= 0.020) or (rms >= 0.035)`. The test supplies a synthetic non-speech waveform at `rms=0.030–0.032` (`< 0.035`), which real neural VAD rejects (both flat DC and pure dual-tone sine wave). Production safety thresholds were intentionally **not** lowered.

- **Historical baselines not re-run:** `T5` (`1,944 passed` in `scratch/pytest_9f_final.xml`) and `native_audio_closure` (`97 passed in 71.86s`).

---

## 2. Security Verification Preserved

- `MainAgent` has zero execution authority (`is_authorization=False`).
- `PlannerAgent` enforces registry-only tool names, DAG cycle checks, and `extra="forbid"`.
- `SamGatewayModel` preserves `msg.instructions`, retry schema-validation feedback, and `response_format={"type": "json_object"}` without leaking credentials.
- `files.discover_project` uses dynamic `Path.home()`, skips junctions/symlinks/caches/secrets, and marks README metadata untrusted.
- `terminal.git_inspect` executes structured `argv` with `shell=False`, disables external diff/textconv/fsmonitor, and blocks mutating/network Git subcommands.
- `whatsapp.driver.open_conversation()` **no longer** substitutes `contact_name` when active chat header is unreadable — fails closed with `WHATSAPP_ACCESSIBILITY_UNAVAILABLE`.
- Contextual WhatsApp replies require mandatory approval bound to `sha256(recipient + draft + context_hash)`.
- No third-party WhatsApp sends were performed.
- `SAM_VISUAL_ESCALATION_ENABLED=0` and `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0` remain disabled.
