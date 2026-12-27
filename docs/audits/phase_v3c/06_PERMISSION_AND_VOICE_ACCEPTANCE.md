# Phase V3-C — 06. Permission and Voice Acceptance

## 1. Permission-to-Execution Continuation (`05_COMPLETE_CANONICAL_TASK_TRACES.csv`)

Verified in `task_v3c_03_perm` using SAM's real persistent SQLite stores (`persistence.task_state_store.TaskStateStore` + `security.approval_manager.ApprovalManager`):

- **Approval ID:** `appr-bf77ba99f01c427e88553e0d6c9f5351`
- **Flow verified:** `PENDING` → explicit decision `APPROVED` (`owner_dock_sim`) → atomic two-sided `claim_approval_for_attempt()` (`attempt 1`, `lease l1`, `CLAIMED`) → second concurrent attempt (`attempt 2`, `lease l2`) **blocked** (`dup_blocked=True`) → authorized temp-file write executed → file content read back & verified (`file_verified=True`).
- **Session isolation & expiry:** Enforced and verified in `tests/ui/test_v3b_annotations_and_lifecycle.py` (other session sees `0` pending items; expired approvals transition to `EXPIRED`).

### Honest Boundary
- This run exercised the real SQLite `TaskStateStore` and `ApprovalManager` directly with `owner_dock_sim` supplying the approval decision.
- It must **not** be represented as a physical human clicking a live desktop Permission Centre card in an interactive end-to-end Orchestrator/Scheduler session. Full live desktop human approval continuation remains part of owner acceptance.

## 2. Voice Approval Guards (`interaction/routing/pending_resolver.py`)

Verified fail-closed behavior before any voice confirmation can approve a pending request:
- TTS echo (`is_tts_echo=True` or `source in ("TTS", "TTS_ECHO")`) → `tts_echo_cannot_approve` (left pending).
- Untrusted sources (`TOOL`, `WEB`, `DOCUMENT`, `ASSISTANT`, `SYSTEM`, etc.) → `untrusted_source_cannot_approve` (left pending).
- Missing `stt_confidence` on `VOICE` → `missing_stt_confidence_voice_approval_left_pending` (left pending).
- Invalid / low `< 0.70` `stt_confidence` → rejected and left pending.
- Stale `expected_revision` mismatch → `stale_approval_revision` (left pending).
- Cross-store ambiguity (`total_pending > 1`) → clarifies rather than silently approving.
- `tests/services/test_voice_session.py` (`16` tests) covers session, barge-in, single-mic ownership, and `UnifiedInputPipeline` convergence.

### Honest Boundary
- `task_v3c_02_audio_text` exercised automated transcript injection (`automated_transcript_not_physical_mic`).
- **Physical microphone acceptance remains PENDING owner execution.**
