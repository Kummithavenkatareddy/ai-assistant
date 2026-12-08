# Phase 9R-C7 Test & Regression Verification Report

## 1. Authoritative Final Verification Runs (Post-Final-Edit)

All source and test edits ended cleanly prior to these final verification gates:

| Verification Gate | Exact Command | Outcome | Notes |
|---|---|---|---|
| **Full Offline Backend `pytest` Suite** (`TESTING=1`) | `$env:TESTING='1'; .\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" --junitxml=scratch/pytest_9rc7_full.xml -q --tb=short` | **1885 passed, 0 failed, 0 errors, 0 skipped** (`2` deselected, `1028.63s`) | Net **+13** new tests over C6 baseline (`1872` -> `1885`) across `tests/interaction/` (`7` tests) and `tests/memory/` (`6` tests) + C7 architecture test |
| **50-Scenario Cumulative Production Probe** | `.\agent\Scripts\python.exe scratch\run_probe_9rc7.py` | **50 / 50 PASS** (`0` failed) | `PROD_DB_TOUCHES=0`, `LIVE_LLM_CALLS=0`, `EXTERNAL_APP_LAUNCHES=0` |
| **Frontend Unit Tests & Production Build** | `cd frontend; npm test -- --run; npm run build` | **9 test files / 55 tests PASS**, `tsc && vite build` OK (`3.62s`) | Reconciles `INITIAL_STATE` & `INITIAL_SNAPSHOT` in `useTaskActivity.ts` |
| **Fresh Subprocess Package Imports** | `$env:TESTING='1'; .\agent\Scripts\python.exe -c "import interaction, interaction.voice, ..."` | **11 / 11 package imports OK** | Zero circular import failures across fresh interpreter |

## 2. Key Bugs Caught & Resolved During Verification

1. **`interaction/voice/__init__.py` Submodule Namespace Shadowing:** Re-exporting `speak` and `listen` functions at `interaction.voice` shadowed the submodules `interaction.voice.speak` and `interaction.voice.listen` during `pytest.monkeypatch.setattr("interaction.voice.speak.speak", ...)`. Fixed by exporting only non-colliding helpers from `interaction/voice/__init__.py` (`interrupt_speech`, `cancel_speech`, `replace_speech`, `listen_quick`, `cancel_listening`, `reset_cancel_listening`).
2. **Leaked `ConversationSession` Timer & Re-Entrant `_cs_lock` Deadlock (`interaction/voice/session.py`):** Non-singleton `ConversationSession` instances spawned in unit tests left 12-second `threading.Timer` callbacks active that mutated `st.system_state` to `SESSION_STATE_CHANGED` during later E2E WebSocket tests. Fixed by tracking active sessions via `_ACTIVE_CONVERSATION_SESSIONS` (`WeakSet`), unsubscribing `owner_id` listeners and cancelling timers in `stop()`, stopping all tracked instances in `reset_conversation_session()`, and switching `_cs_lock` to `threading.RLock()` to prevent re-entrant lock acquisition during `ConversationSession.__init__()`.
3. **Latent `TaskGraphPlanner._plan_with_llm` `TypeError`:** Replaced broken `ask_gemini(prompt, system_instruction=system_prompt)` call in `orchestration/planning/graph_builder.py` with `providers.llm.gateway.generate_chat()`.
4. **Recipient Provenance Trust Tests (`ToolCallingLayer`):** Preserved `FORBIDDEN_CALLER_FLAGS` strictness on authorization/verification bypass keys (`bypass_approval`, `skip_confirmation`, etc.) while keeping `PermissionManager._evaluate_risk` `CONFIRMATION_REQUIRED` handling intact for untrusted caller `_recipient_validated` and `_resolved_identity`.
