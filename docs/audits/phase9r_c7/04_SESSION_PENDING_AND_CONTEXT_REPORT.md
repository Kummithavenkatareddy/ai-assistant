# Session, Pending Interaction & Role-Separated Context Report (`9R-C7`)

## 1. Session & Generation Lifecycle (`interaction/sessions/`)

- `SessionManager` (`interaction/sessions/manager.py`) is explicitly created by `bootstrap/composition.py:build_runtime()`, bound via `set_session_manager()` in non-isolated runs, and torn down in `bootstrap/lifecycle.py:shutdown()` & `tests/conftest.py`.
- `SessionContext` (`interaction/sessions/context.py`) separates `TurnContext` dialogue history from background task lifecycles (`active_task_ids`) and provides per-turn cooperative cancellation generation tokens (`create_generation()`, `invalidate_generation()`, `is_generation_valid()`), preventing stale LLM responses from being spoken after voice barge-in.
- `interaction/sessions/contracts.py` (`CANONICAL_OWNERS`) was updated to reflect canonical `interaction.*` and `orchestration.*` owners.

## 2. Pending Clarifications vs Trusted Approvals (`interaction/pending/`)

- `PendingInteractionManager` (`interaction/pending/pending_interaction.py`) tracks non-security user clarifications (e.g., ambiguous WhatsApp contacts, missing parameters) scoped per `session_id` / `task_id` with deadline sync.
- `ConfirmationManager` (`interaction/pending/confirmation_manager.py`) provides UI/voice confirmation prompts cleanly subordinate to `security/approval_manager.py:ApprovalManager` (zero authorization bypasses).
- `server/ws.py` `RESOLVE_APPROVAL` binds to the authenticated WebSocket's session (`self._client_bound_sessions.get(websocket) or self._client_sessions.get(websocket)`) before calling `Orchestrator.resolve_approval()`.

## 3. Explicit Role Separation: `ContextManager` vs `ContextAssembler`

The two context builders solve distinct architectural layers and remain intentionally separate under `interaction/context/`:

1. **`ContextManager` (`interaction/context/manager.py`):** Builds a provider-independent **`ContextPackage`** for conversational and turn-level inference (`UnifiedInputPipeline` CHAT fast-path, optional Gemini prompt context via `build_gemini_prompt_context`), governed by `ContextPolicy` (e.g., excluding execution tools on `CHAT`).
2. **`ContextAssembler` (`interaction/context/assembler.py`):** Builds the 9-layer **`DecisionContext`** (`goal_context`, `task_state_context`, `conversation_context`, `observation_context`, `relevant_memory_context`, `user_preference_context`, `tool_capability_context`, `constraint_context`, `recovery_context`) consumed by `AgentHarness` during task execution, isolating observation-scoped UI element IDs and historical memory from live ground truth.
