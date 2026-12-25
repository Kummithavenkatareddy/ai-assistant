# 09 — UML Validation Report, Confirmed Defects & Unresolved Gaps

---

## 1. Validation Checklist Results

| Check | Result | Details |
|---|---|---|
| Every diagrammed class exists in source | **PASS** | Verified directly via file reads and Python AST checks (`02_CLASS_INVENTORY.md`). Zero fabricated classes or interfaces. |
| Exact identifiers & module paths | **PASS** | Corrected prompt shorthand `ModificationCoordinator` → `PlanModificationCoordinator` (`orchestration/lifecycle/modification_coordinator.py:84`). Disambiguated `orchestration.planning.interfaces.IPlanner` vs `contracts.agents.planner.IPlanner`. |
| Relationships & multiplicities evidence-backed | **PASS** | Composition (`*--`), aggregation (`o--`), and per-call dependencies (`..>`) strictly separated (`03_CLASS_RELATIONSHIPS.md`). |
| REST & WebSocket routes match registered code | **PASS** | All 33 REST endpoints + `WS /ws` + binary `SAM1`/`SAM2` protocols verified line-by-line against `server/router.py`, `server/ws.py`, and `frontend/src/services/api.ts`. |
| Database schemas match migrations | **PASS** | All 14 `task_approval` tables, 1 `contacts` table, 17 `memory` tables, Chroma collection `persistent_memories`, and 1 unmigrated ad-hoc table (`task_context_embeddings`) verified directly. |
| State transitions match source code | **PASS** | All 3 task enums (`TaskStateEnum`, `orchestration.task_graph.states.TaskStatus`, `contracts.task_graph.TaskStatus`) plus `SafetyState`, `ConversationSessionState`, and `VoiceSessionState` extracted verbatim. |
| Legacy modules excluded from active UML | **PASS** | Retired modules (`ActionExecutor`, `ExecutiveAgent`, `SamHarness`, `Coordinator`, `AgentPool`) and partial/legacy modules (`WorkflowCompiler`, `models/resource_manager/`, `capabilities/reference/`) are excluded from the active class diagram and documented separately. |
| No secrets or private records exposed | **PASS** | Environment variable names only; zero values printed from `.env`, `config/settings.json`, or SQLite files. |
| Vector/raster diagram export (`.svg`, `.png`) | **SKIPPED (Tooling Unavailable)** | `dot`, `plantuml`, `mmdc`, `inkscape`, `rsvg-convert`, and `cairosvg` are **not installed** on this machine. Per instructions, no tools were installed; valid `SAM_Class_Diagram.puml` and `SAM_Class_Diagram.mmd` source files are provided. |

---

## 2. Confirmed Static Code Defects Discovered During Audit

1. **`agents/verifier_agent.py:934-942` (`VerifierAgent._evaluate_with_llm`):** Passes legacy `result_type=LLMVerificationAssessment` (PydanticAI `2.66.0` uses `output_type=`) and calls `get_agent_call_runner().run_coroutine(..., timeout=12.0, label=...)`, whereas `BoundedAgentCallRunner` only defines `run_coro_sync(..., timeout_s=..., operation_name=...)`. Will raise `AttributeError` if invoked without `mock_inference`.
2. **`services/assistant_manager.py:415-471` vs `:981-1019`:** Duplicate `def stop(self)` method — the second definition silently shadows the first, skipping shutdown of `DesktopContextManager`, episodic/session summaries, `lifecycle`, `conversation_session`, `audio_runtime`, and `voice_pipeline`.
3. **`contracts/agents/planning.py:305` (`PlanProposalContract.to_task_graph_contract`):** References `contracts.task_graph.TaskStatus.WAITING_FOR_DEPENDENCY`, which does **not** exist in `contracts/task_graph.py:48-88` (only in `orchestration/task_graph/states.py:35`). Raises `AttributeError` when a step has dependencies.
4. **`config/settings.py:550,561,752,793,823,831`:** Uses `Optional[str]` / `List[str]` in return annotations with **no `from typing import Optional, List`** and **no `from __future__ import annotations`**. Works only on Python 3.14 (PEP 649); breaks on Python 3.10–3.13.
5. **`frontend/src/components/settings/SettingsView.tsx:186-200,356-367`:** Sends lowercase `"kokoro"`, `"cloud"`, `"sarvam"` for `voice_provider`, while backend `ConfigManager.set_voice_provider()` (`services/config_manager.py:206-211`) accepts only `("LOCAL", "SARVAM", "GEMINI")`. Also omits `"OPENROUTER"` from `llm_provider`.
6. **`server/router.py:823` & `server/schemas.py:79-81`:** `cancel_task_endpoint` reads `getattr(req, "session_id", None)`, but `CancelTaskRequest` lacks a `session_id` field (always `None`).
7. **`server/router.py:920`:** `GET /api/files/permissions` queries `trusted_audit_ledger`, which does not exist in `v001_task_approval_schema.py` (table is `approval_audit_log`); exception is silently swallowed.
8. **`server/ws.py:1252,1261` (`MODIFY_TASK`):** Ignores `_client_bound_sessions` mismatch check and passes `constraints=list(...)` where `Orchestrator.modify_task_detailed` annotates `Optional[Dict[str, Any]]`.
9. **`providers/llm/gateway.py:944-966` (`query_multiple`):** Passes `*kwargs.values()` positionally into `query_multiple_sync(...)`.
10. **`orchestration/lifecycle/cancellation_coordinator.py:309,331`:** Instantiates fresh `PlanModificationCoordinator` instances (new `ThreadPoolExecutor(2)` pools) instead of reusing `Orchestrator._modification_coordinator`.
11. **`contracts/task_state.py:160-161` vs `:333-339`:** `is_valid_task_transition(s, s)` permits non-terminal self-loops, whereas `CanonicalTaskState.can_transition_to(s)` returns `False`.
12. **`security/approval_manager.py:730-731`:** `claim_approval_for_attempt` catches `sqlite3.OperationalError: pass` during Phase 9E plan-fencing check (fail-open).

---

## 3. Contradictions Between Documentation / UI and Code

| Location | Documented / Displayed Claim | Actual Code Reality |
|---|---|---|
| `README.md` | `Python 3.10+` | Locked to Python 3.14 (`config/settings.py` PEP 649 dependency + `src-tauri/src/backend.rs:67-76` checks `python314.dll`). |
| `README.md` | Direct `pytest tests/` example | `AGENTS.md` Section 5 mandates impact-based selection via `scripts/select_tests.py` and forbids automatic full regression. |
| `AGENTS.md` Section 1 vs 2 | Section 1 calls compatibility shims "present"; Section 2 says deleted in `9R-C9` | All 15 sampled shim paths are **deleted** on disk. `AGENTS.md` also lists non-existent `capabilities/utilities/tools.py`. |
| `docs/design.md:1140` | References `ActionExecutor` | Retired/deleted in Phase `9R-C2`–`9R-C4`. |
| `frontend/src/components/agents/AgentsView.tsx:152-160` | Displays `Coordinator → Planner (DAG) → AgentPool Workers → Verifier` | `Coordinator` and `AgentPool` are deleted; active architecture is `Orchestrator` + `DeterministicScheduler` workers. |
| `frontend/src/components/diagnostics/SystemDiagnostics.tsx:169-225` | Static health rows (`AudioInputRuntime (Exclusive)`, `Kokoro TTS`, `database/memory.db`) | Hardcoded strings not queried from backend; mic capture is client-owned in browser/WebView WebAudio. |
| Background context | "OpenAI active LLM", "ORM", "user auth" | OpenAI disabled by default (`SAM_ALLOW_PAID_FALLBACK=false`); raw `sqlite3` (no ORM); loopback + optional shared token (no user accounts/RBAC). |
| `interaction/sessions/contracts.py` | References `core.task_context.OrchestrationTaskContext` | Actual class is `core.task_context.TaskContext`. |
| `memory/models.py:42-45` | Default `EmbeddingMetadata` says `"local-dense-v1"` / `"gateway"` | `DefaultEmbeddingProvider` reports `"sam-dense-v1"` / `"local_dense"`. |
| `providers/llm/gateway.py:742` | Docstring says embeddings queue is "Gemini → OpenAI → OpenRouter" | `_get_fallback_queue()` excludes `openai` from `EMBEDDING` unless explicitly requested with `paid_allowed=True`. |

---

## 4. Duplicate / Overlapping Constructs (Documented, Not Unified)

- **2 incompatible `IPlanner` ABCs:** `contracts/agents/planner.py:16` vs `orchestration/planning/interfaces.py:12`.
- **3 task status enums:** `contracts/task_state.py:22` (`TaskStateEnum`, 15), `orchestration/task_graph/states.py:29` (`TaskStatus`, 18, ACTIVE), `contracts/task_graph.py:48` (`TaskStatus`, 18, PARTIAL).
- **2 `FailureClassification` enums:** `contracts/task_state.py:41` and `execution/harness.py:95`.
- **2 `PlanValidationError` classes & 2 `TaskPriority` enums.**
- **3 SQLite memory subsystems** writing to `memory.db`, plus duplicate `contacts` table names across `memory.db` and `contacts.db`.
- **`models/resource_manager/` mirror:** all 7 files identical to `providers/resource_manager/` after import-path rewrite.
- **Fake test doubles inside production files:** `FakeSarvamClient` (`providers/voice/sarvam_voice.py:42`) and `FakeGeminiLiveSession`/`FakeGeminiClient` (`providers/voice/cloud_voice.py:48,132`).

---

## 5. `NOT RUNTIME-VERIFIED` Items

Per the read-only task mandate, no backend server, GUI automation, model inference, or external API workflow was executed. The following remain **NOT RUNTIME-VERIFIED**:

1. Live execution of local Qwen3-4B / Qwen3-VL-4B (`:8101/v1` or OpenVINO INT4), OpenRouter, Gemini, OpenAI, Sarvam, or Whisper/Kokoro models.
2. Live Windows UIA / Win32 `SendInput` / `PrintWindow` / `WH_KEYBOARD_LL` / `WH_MOUSE_LL` hook behavior and Double-Escape latency.
3. End-to-end Tauri 2 NSIS packaged sidecar launch (especially given `resource_dir: None` in `src-tauri/src/lib.rs`).
4. Live prompt-injection resistance against adversarial web DOM / WhatsApp / file contents.
5. Current pass/fail status of the `235` backend pytest files and `13` frontend Vitest files (not re-run in this read-only audit).
6. PlantUML/Mermaid visual rendering (no local renderer installed).

---

## 6. How to Render the Generated UML Diagrams Locally

- **PlantUML (`SAM_Class_Diagram.puml`):** Use any PlantUML IDE plugin (VS Code PlantUML extension) or upload/run with `java -jar plantuml.jar -tsvg SAM_Class_Diagram.puml` and `-tpng`.
- **Mermaid (`SAM_Class_Diagram.mmd`):** Render via GitHub/Markdown preview, Mermaid Live Editor, or `npx @mermaid-js/mermaid-cli -i SAM_Class_Diagram.mmd -o SAM_Class_Diagram.svg`.
