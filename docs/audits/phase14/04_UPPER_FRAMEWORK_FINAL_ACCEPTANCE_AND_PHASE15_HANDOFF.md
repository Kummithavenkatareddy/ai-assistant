# Upper-Framework Final Acceptance & Phase 15 Handoff

**Date:** 2026-12-08  
**Phase Status:** Phase 14 (`WP0`–`WP8`) **CONDITIONALLY ACCEPTED** pending short owner-operated live desktop/hardware checks below.

---

## 1. Go / No-Go Verdict for Phases 15–20 (Application Workflows)

**Decision: GO for Phase 15+ application workflow work**, on top of the verified canonical upper framework (`UnifiedInputPipeline` -> `MainAgent` -> `Orchestrator` -> `PlannerAgent` -> `TaskStateStore` -> `DeterministicScheduler` -> `PydanticAIExecutionAgent` -> `AgentHarness` -> `ToolCallingLayer` -> `BaseTool` -> `VerifierAgent`), subject to these explicit operating conditions and known boundaries:

1. **Production Code & Contracts Ready:**
   - All WP0 (`14` previously failing tests), WP1 (`A–F` security/concurrency/durability invariants), WP2 (`ToolContract` fail-closed default, 29-tool audit, goal-scoped pruning + `expand_tool_catalogue()`), and WP4 (`Sc01`–`Sc20`) acceptance invariants passed after final code edits (`219` security, `185` contracts/capabilities/architecture, `77` services/acceptance/memory/voice, `171/172` agents/orchestration/interaction/events/execution).
   - Several real integration defects exposed during Phase 14 were permanently fixed (`ActionResult` `data` preservation, `TaskStateStore.try_activate_corrective_replan` SQL schema columns, `ResourceLock` thread-aware re-entrancy depth, `MainAgent` pending clarification preamble stripping & Layer-3 reported-speech guard, Windows terminal pipe teardown).
2. **Known Residual Caveats Documented Honestly:**
   - **Pre-existing Legacy / T4 Test Caveats:** `tests/events/test_phase9r_c8_followups.py::test_conversation_session_discards_stale_turn_across_lock_free_gap` still patches an old `Layer1IntentRouter.classify` call removed from `ConversationSession` in Phase 11R/12; `tests/orchestration/test_phase_c_orchestration.py` (`5` legacy tests) lacks isolated DB fixture cleanup; `T4` crash recovery (`test_phase9e_offline_and_recovery.py`, `test_phase9_recovery.py`) hits `WAITING_FOR_USER` on `desktop.open_app` confirmation enforcement and Windows pipe handle duplication when invoked under redirected harness pipes.
   - **Local GPU Latency & `16 GiB` Disclaimer:** Measurements (`~3.05 GiB` Python RSS with `Qwen3-4B` resident, `0.70–1.75s` `LocalSemanticRouter` classification vs `6.5–15s` full PydanticAI fallback hitting OpenVINO `ContinuousBatchingPipeline` concurrency error on immediate back-to-back calls after a `12.0s` timeout) were collected on a `31.63 GiB` machine. **`16 GiB` compatibility is not claimed.** Phases 15–20 should avoid triggering back-to-back `12s`-timed-out `_classify_with_model` calls on OpenVINO without serializing or waiting for active pipeline completion.
   - **Historical Database Hygiene:** `database/memory.db` (`15,351,808` bytes, read-only checked) contains `111` stale historical `WAITING_FOR_USER` `canonical_tasks` rows (`0` `PENDING` `trusted_approvals`), `0` `RUNNING`, `0` `OUTCOME_UNKNOWN`. `database/` was left completely untouched; schedule an owner-approved database cleanup/archival before live multi-workflow dogfooding.
   - **Tool Output Schemas & Native Bundled Sidecar:** None of the `29` production tools declare `output_schema` yet; adding typed output schemas can be phased cleanly into Phases 15–20. For Tauri desktop dev runs, launch with `src-tauri/tauri.dev.conf.json` (`TAURI_CONFIG='{"bundle":{"resources":null}}'`) unless `src-tauri/binaries/sam-backend/sam-backend.exe` is built for release packaging.

---

## 2. Short Owner Live Acceptance Checklist (Desktop GUI & Hardware Only)

Because headless sandbox automation cannot speak into a physical microphone or inspect visual rendering on a real desktop window, complete these concise live checks before starting Phase 15 feature implementation:

- [ ] **1. Source-Mode Tauri Launch:** Run desktop dev mode (`npx tauri dev --config src-tauri/tauri.dev.conf.json`) and confirm the window renders cleanly (`1280x840`), `/health` transitions to ready, and WS shows connected state without console errors.
- [ ] **2. Hardware Microphone, Wakeword & Barge-In:** Speak the wakeword from idle, issue `"Remember my preferred IDE is Cursor"`, interrupt SAM mid-TTS with a follow-up speech turn, and confirm audio capture recovers cleanly on the next turn without speaker feedback loop.
- [ ] **3. Live Approval & Desktop Card Flow:** Trigger a `CONFIRMATION_REQUIRED` desktop/file action via the Tauri UI, approve once via UI button (verifying execution completes cleanly), and reject a second prompt (verifying zero execution).
- [ ] **4. Historical DB Stale-Task Archival Decision:** Confirm whether to archive/cancel the `111` historical `WAITING_FOR_USER` tasks (`0` pending approvals) in `database/memory.db` prior to live Phase 15 sessions.

---

## 3. Recommended Phase 15 Starting Priorities

1. Owner signs off the 4-item live checklist above and approves optional archival of stale `WAITING_FOR_USER` records in `database/memory.db`.
2. Serialize or drain in-flight OpenVINO `LocalConversationRuntime` generation across `12.0s` cancellation boundaries so back-to-back fallback classifications never collide on `ContinuousBatchingPipeline::add_request`.
3. Begin Phase 15 domain workflow expansion inside `capabilities/browser/`, `capabilities/whatsapp/`, `capabilities/terminal/`, or `capabilities/spotify/` using explicit `permission_level`, `output_schema`, and independent `VerificationRegistry` verifiers (`LEVEL_2`) without duplicating orchestrator/scheduler logic.
