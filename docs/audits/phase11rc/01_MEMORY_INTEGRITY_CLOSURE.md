# Phase 11R-C Memory Integrity, Multi-Target Recall & Final Closure Report

**Date:** 2026-12-08  
**Phase 11 Live Runtime Status:** **`FAILED / PENDING_LIVE_MEMORY_INTEGRITY_REACCEPTANCE`** *(Phase 11R-B verified implicit preference storage, paraphrased single recall, actual restart persistence for `editor` + `programming_language`, and selective deletion in the December 8 live session; however, the December 8 trace (`15:19:45–15:30:16`) exposed a P0 cross-category corruption bug (`preference.editor` overwritten by `"rest for program"`) and missing multi-target recall (`"which editor and program language I prefer"`). Phase 11R-C fixes are implemented and verified offline (`160/160` impacted backend tests + live GPU `Qwen3-4B` semantic check); owner live browser re-verification is required before closing Phase 11.)*  
**Phase 12 Status:** **NOT STARTED**

---

## 1. Confirmed Source-Level Root Causes (`logs/sam.log`, `2026-12-08 15:19:45–15:30:16`, 17,071 Lines)

| Defect Area | Live Trace Evidence | Confirmed Source Root Cause |
|---|---|---|
| **WP1 — Cross-Category Memory Corruption (`preference.editor` overwritten)** | At `15:27:05.674`, ASR transcribed `"Actually, I prefer Rust for programming"` as `"actually I prefer rest for program"`. MainAgent L1 emitted `MEMORY_OPERATION / UPDATE (conf=0.98)` and superseded `mem_d64d920a67f8` (`VS Code`) with `mem_9f2f98f2bdc8` (`key='preference.editor', value='rest for program'`), speaking `"Updated your editor preference to rest for program."` | 1. `_classify_memory_operation` (`m_upd2`) in [main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py) found `infer_preference_slot_from_value("rest for program") is None` and unconditionally fell back to `_infer_recent_memory_slot(context)`, inheriting `"editor"` from recent turns despite contradictory/ambiguous `"for program"` evidence.<br>2. `D. REMEMBER` extracted `inner` from lowercased `low` (`dedup_norm.lower()`), lowercasing `"VS Code"` -> `"vs code"`.<br>3. [UnifiedInputPipeline](file:///c:/Users/kvred/projects/ai-assistant/interaction/input_pipeline.py) passed `slot_hint="editor"` into [MemoryPolicy](file:///c:/Users/kvred/projects/ai-assistant/memory/policy/memory_policy.py) which trusted `slot_hint` without conflict/qualifier checks, and did not call `start_turn()` for non-voice turns so `SessionManager.turns` missed context turns.<br>4. [MemoryService.remember](file:///c:/Users/kvred/projects/ai-assistant/memory/service/memory_service.py) executed `mark_superseded()` (`15:27:05.720`) and `insert()` (`15:27:05.783`) in **two separate SQLite transactions** (risking permanent data loss if `insert()` fails after supersession). |
| **WP2 — Missing Multi-Target Recall** | At `15:26:11.968`, `"which editor and program language I prefer"` routed to `MEMORY_OPERATION / RECALL` and replied `"I don't know your editor and program language yet — it isn't stored in memory."` despite both existing in SQLite. | `_classify_memory_operation`, [intent.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/intent.py), and [input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/input_pipeline.py) modeled only a single `memory_slot` string and lacked `"program language"` alias normalization and conjunction splitting. |
| **WP3 — Whisper ASR Distortion** | Trace showed ASR substitutions `"rest for program"`, `"program language"`, `"preferred data"` (`15:28:21`), and `"for the week editor and program manager, I prefer."` (`15:26:47`). | Empirical probe (`task-13298`) against OpenVINO GenAI `2026.3.0.0` `WhisperPipeline(device='NPU')` proved both `initial_prompt` and `hotwords` raise `RuntimeError: Check '*roi_end <= *max_dim' failed at src\inference\src\dev\make_tensor.cpp:35`. Prompts/hotwords are unsupported on the compiled NPU graph; conservative downstream handling in `MainAgent` + `MemoryPolicy` is therefore required. |

---

## 2. Exact Modified & Added Files

- **Contracts:** [contracts/agents/intent.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/intent.py) (`MemoryTargetSpec`, `MemoryDecisionPayload`, `IntentDecisionContract.memory_decision`, preserving `contracts/` purity).
- **SQLite Atomicity:** [memory/storage/sqlite_store.py](file:///c:/Users/kvred/projects/ai-assistant/memory/storage/sqlite_store.py) (`_insert_with_conn`, single-transaction `replace_superseded_atomic(old_memory_id, new_item)` checking active status, key, and user before committing both `UPDATE` and `INSERT`).
- **Memory Policy:** [memory/policy/memory_policy.py](file:///c:/Users/kvred/projects/ai-assistant/memory/policy/memory_policy.py) (`extract_value_and_category_from_preference`, `has_category_conflict`, `parse_multi_target_recall_slots`, `<slot> preference is <val>`, `"program language"` alias, anaphoric correction `CLARIFY` guard when `slot_hint` is missing/conflicting).
- **Memory Service:** [memory/service/memory_service.py](file:///c:/Users/kvred/projects/ai-assistant/memory/service/memory_service.py) (uses `replace_superseded_atomic`, deletes stale Chroma vector strictly *after* SQLite commit succeeds, verifies replacement active key & old `SUPERSEDED` state).
- **Main Agent:** [agents/main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py) (separates operation classification from target-category/value validation; current-utterance qualifiers override history; genuine anaphoric inheritance limited to unambiguous single-slot context + unconflicted phrases; preserves casing on `REMEMBER`; Layer 3 `_validate_decision` blocks conflicting/truncated mutations independently of confidence and converts them to `CLARIFICATION_REQUIRED`; Qwen3-4B local routing prompt supports `memory_targets` and refuses guessing on `"rest for program"`; added `_classify_pending_memory_clarification`).
- **Input Pipeline:** [interaction/input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/input_pipeline.py) (ensures `SessionManager.start_turn` so TEXT/VOICE turns share history cleanly; passes active `PendingInteraction` into `MainAgentContext`; binds `MEMORY_CLARIFICATION` pending interaction without mutating DB; executes deduplicated, bounded `<=6` multi-target `RECALL` across authoritative `ACTIVE` records).
- **Tests:** [tests/services/test_phase11rc_memory_integrity.py](file:///c:/Users/kvred/projects/ai-assistant/tests/services/test_phase11rc_memory_integrity.py) (new, `13` tests covering all `14` WP4 scenarios) and [tests/services/test_phase11r_remediation.py](file:///c:/Users/kvred/projects/ai-assistant/tests/services/test_phase11r_remediation.py) (`stdin=subprocess.DEVNULL` compatibility in subprocess test).

---

## 3. Before / After Evidence & Record Snapshots

1. **Cross-Category Corruption Reproduction (`"actually I prefer rest for program"`):**
   - *Before:* Overwrote `preference.editor` (`"VS Code"` -> `"rest for program"`) via unchecked contextual slot inheritance.
   - *After (`test_03` & live `Qwen3-4B` check `task-13363`):* With `preference.editor = "VS Code"` and `preference.programming_language = "Python"` active, submitting `"actually I prefer rest for program"` triggers `CLARIFICATION_REQUIRED` (`memory_clarification=True`) and binds `PendingInteraction(workflow_type="MEMORY_CLARIFICATION", original_request="actually I prefer rest for program")`. **SQLite snapshot shows `0` writes and `0` supersessions**; both `"VS Code"` (`ACTIVE`) and `"Python"` (`ACTIVE`) remain untouched. Following up with `"my programming language to Rust"` resolves the pending interaction, keeps `preference.editor = "VS Code"` untouched, supersedes `"Python"` -> `SUPERSEDED`, and stores `preference.programming_language = "Rust"`.
2. **Atomic Transaction Rollback Evidence (`test_12`):**
   - Injecting `sqlite3.IntegrityError` inside `_insert_with_conn` during `"Actually, I prefer Rust for programming"` rolls back the transaction cleanly: `orig` (`"Python"`) remains `status='ACTIVE'`, `superseded_by=None`, Chroma `delete()` is never called, and `_last_policy_decision.reason` reports `ATOMIC_REPLACEMENT_FAILED`.
3. **Multi-Target Recall Results (`test_07_08`, `test_09`, `test_10_11`, `test_14`):**
   - `"which editor and program language I prefer"` -> recalls both `"VS Code"` and `"Python"` locally (also verified after fresh Python subprocess restart).
   - `"What editor, programming language, editor, and color do I prefer?"` -> deduplicates `editor`, returns `"VS Code"` & `"Python"`, and identifies `"color"` as missing.
   - Open-ended held-out categories (`"What database, os, and browser do I prefer?"` -> PostgreSQL + Firefox + missing `os`; `"framework and terminal preferences"` -> `Litestar` + `WezTerm`) succeed without hardcoded product lists.
4. **Non-Mocked Model Checks (`task-13298` & `task-13363`):**
   - `WhisperPipeline` on Intel NPU: `baseline` `OK`; `initial_prompt` and `hotwords` both failed with NPU tensor ROI `RuntimeError` -> NPU baseline preserved.
   - Real `Qwen3-4B-Instruct-2507` (`GPU`, `load=6.83s`): `'actually I prefer rest for program'` with editor context classified as `CLARIFICATION_REQUIRED (memory_clarification=True, slot=None)` in `2838.18ms`.

---

## 4. Non-Blocking Side Observations Recorded from Dec 8 Log

1. **Single logged voice barge-in & short fragments:** `15:28:11.979` logged `VOICE_BARGE_IN_DETECTED` (`gen=7` during `SPEAKING`), followed by subtitle-filtered `"Thank you."` (`15:28:13.500`); short turn fragments occurred at `15:26:35` (`"my preferred editor is"`), `15:26:47` (`"for the week editor and program manager, I prefer."`), and `15:27:53` (`"remember"`).
2. **Shutdown sequence:** Exit logged two idempotent `shutdown_episodic_background` invocations (`15:30:16.375` `generation=1` and `15:30:16.797` `generation=2` during `main.py` `STEP=6_STOP_WORKER_THREADS`) with `0` post-shutdown DB writes.

---

## 5. Verification & Remaining Limitations

- **Impact-Selected Backend Suites (`task-13377`):** **`160 passed, 0 failed, 0 skipped`** in `108.68s` across `14` directly impacted T1–T3 suites (`TESTING=1`, isolated temporary DBs), including all `13` tests (`14` scenarios) in [test_phase11rc_memory_integrity.py](file:///c:/Users/kvred/projects/ai-assistant/tests/services/test_phase11rc_memory_integrity.py). Full offline regression (`T5`) was **not** run (`1,944 passed` historical baseline in `scratch/pytest_9f_final.xml` kept strictly separate).
- **Production Database Hygiene:** `database/memory.db` (`2026-12-08 15:28:22`) and `database/chroma` (`2026-12-08 15:28:09`) remained completely untouched (no automatic repair or wipe performed).
- **Remaining Limitations:** Live browser re-acceptance via `python main.py --server` is required for `"Actually, I prefer Rust for programming"`, noisy/corrupted transcript handling, and multi-target recall; production `database/memory.db` retains the owner's prior December 8 `preference.editor` row until manually corrected by the user; native Tauri (`src-tauri`) runtime and 16 GB RAM envelope remain uncertified.
