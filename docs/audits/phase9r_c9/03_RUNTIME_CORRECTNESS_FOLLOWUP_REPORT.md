# Phase 9R-C9 — Runtime & C8 Correctness Follow-Up Report (`03`)

This report documents all Wave `9R-C9.1` correctness, provenance, lifecycle isolation, and UI resynchronization fixes verified in `tests/security/test_phase9r_c9_followups.py` and `frontend/src/hooks/useTaskActivity.test.tsx`.

---

## 1. Terminal Execution & Verification Hardening

- **Files Modified:** `capabilities/terminal/verification.py`, `capabilities/terminal/tools.py`, `tests/capabilities/test_phase9r_c8_capabilities.py`.
- **Changes:**
  - `TerminalVerifier.verify` fails closed (`VerificationStatus.UNAVAILABLE`, reason `missing_completion_evidence`) if process output exists without completion `exit_code`/`returncode`.
  - Rejects conflicting `exit_code` vs `returncode` (`conflicting_exit_codes`), non-integer or `bool` exit codes, nonzero exit codes, timeouts, cancellations, unmet `postcondition_verified`/`postcondition_check`, and forged tool-reported verification flags (`forged_verification_metadata`).
  - `TerminalExecuteTool._do_execute` attaches explicit `exit_code`, `returncode`, and boolean `completed` fields cleanly.
- **Verification:** `test_terminal_verifier_all_10_correctness_scenarios` covers all 10 outcomes deterministically.

---

## 2. WhatsApp Provenance & Single-Execution Approval Binding

- **Files Modified:** `capabilities/whatsapp/tools.py`, `capabilities/whatsapp/verification.py`, `execution/tools/calling_layer.py`, `execution/tools/base.py`, `bootstrap/composition.py`.
- **Fixes Applied:**
  - `WhatsAppSendMessageTool._do_execute` rejects contradictory `_resolved_identity` vs `pre_resolved_identity` (`InvalidRecipientError`, `0` driver invocations).
  - `WhatsAppVerifier.verify` enforces destination provenance matching (`DESTINATION_MISMATCH`) against expected recipient/group JID context.
  - `bootstrap/composition.py` injects runtime-owned `approval_manager`, `capability_signer`, and `task_store` into `ToolCallingLayer`; `ToolCallingLayer.execute_call` preserves `session_id`, `turn_id`, and `metadata` across `ToolCallRequest -> StructuredAction`; `BaseTool.execute` threads `task_ctx.capability_signer`.
- **Verification:** `test_whatsapp_verifier_rejects_destination_mismatch_and_tools_reject_contradiction` and `test_whatsapp_end_to_end_approved_resource_and_single_execution` pass cleanly (tampered payloads rejected, single approved dispatch verified, duplicate replay blocked).

---

## 3. Shared-DB Runtime Isolation & EventBus Async Propagation

- **Files Modified:** `bootstrap/composition.py`, `bootstrap/lifecycle.py`, `events/bus.py`.
- **Changes:**
  - Tracked active `AppRuntime` instances (`_ACTIVE_RUNTIMES`) and checked active peer runtimes sharing the same database path before tearing down shared singletons (`reset_memory_singletons`), preventing Runtime A shutdown from breaking live peer Runtime B.
  - Propagated `contextvars.copy_context()` into `EventBus` async worker callbacks and exposed `overflow_detected` in `EventBus.get_stats()`.
- **Verification:** `test_shared_db_peer_runtime_shutdown_preserves_peer_memory` and `test_eventbus_async_propagates_contextvars_and_signals_overflow` pass cleanly.

---

## 4. EventBus Overflow `SYNC_REQUIRED` & Voice Turn Race Cancellation

- **Files Modified:** `server/ws.py`, `frontend/src/App.tsx`, `frontend/src/hooks/useTaskActivity.ts`.
- **Changes:**
  - `WebSocketConnectionManager._on_event_bus_event` detects increases in `EventBus` `async_dropped_count` and broadcasts `SYNC_REQUIRED` so UI clients resynchronize authoritative task/approval snapshots via HTTP.
  - `App.tsx`, `useTaskActivity.ts`, and `useTaskActivity.test.tsx` handle `SYNC_REQUIRED` snapshot reconciliation cleanly while rejecting stale out-of-order task versions.
- **Verification:** `test_ws_manager_emits_sync_required_when_eventbus_drops`, `test_voice_session_pre_admission_races_discard_stale_turns`, and Vitest `useTaskActivity.test.tsx` pass cleanly.
