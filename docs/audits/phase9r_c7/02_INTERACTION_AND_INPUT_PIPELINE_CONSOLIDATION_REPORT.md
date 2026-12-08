# Canonical `interaction/` & `UnifiedInputPipeline` Consolidation Report (`9R-C7`)

## 1. Authoritative Ingestion Flow

All interactive text and finalized voice utterances enter exclusively through `interaction/input_pipeline.py:UnifiedInputPipeline`:

- **Text & WebSocket Ingress:** `server/router.py` and `server/ws.py` submit directly to `interaction.input_pipeline.get_unified_pipeline()`.
- **Voice Ingress:** `interaction/voice/session.py:ConversationSession`, `interaction/voice/turn_manager.py:VoiceSessionManager`, `interaction/voice/speech_input.py`, and voice providers route finalized transcripts only (partial transcripts never enter `UnifiedInputPipeline`).
- **Triage & Execution:** `UnifiedInputPipeline` strips `_UNTRUSTED_CONTROL_METADATA_KEYS` (`_resolved_identity`, `pre_resolved_identity`, `_recipient_validated`, `bypass_approval`, `skip_verification`, etc.), tracks bounded per-session `PipelineRoutingRecord` telemetry (`clear_session_routing()`), triages via `MainAgent` (`BoundedAgentCallRunner`), fast-paths `CHAT` / `CLARIFICATION_REQUIRED`, and hands actionable tasks exclusively to `Orchestrator` -> `DeterministicScheduler`.

## 2. Package Organization (`interaction/`)

| Canonical Module | Legacy Origin | Responsibility |
|---|---|---|
| `interaction/input_pipeline.py` | `core/unified_input_pipeline.py` | Unique user input ingress, metadata trust stripping, MainAgent triage dispatch |
| `interaction/conversation/manager.py` | `core/conversation_manager.py` | Conversational prompt state & dialogue history persistence |
| `interaction/context/{types,policies,manager,adapter,assembler}.py` | `core/context/*`, `core/context_assembler.py` | Role-separated turn `ContextPackage` & 9-layer execution `DecisionContext` |
| `interaction/sessions/{context,contracts,manager}.py` | `core/session/*` | Session/Turn/Task context containers, cancellation generation tokens, owner map |
| `interaction/pending/{pending_interaction,confirmation_manager}.py` | `core/pending_interaction.py`, `core/confirmation_manager.py` | Clarification state & non-authoritative UI confirmation view |
| `interaction/routing/{types,layer1_router,laya_classifier,pending_resolver,task_ownership}.py` | `core/interaction/*`, `core/task_ownership_resolver.py` | System-1 deterministic + Laya routing & task ownership resolution |
| `interaction/voice/*` | `services/voice/*`, `pipelines/voice/*` | Voice turn/session state machine, TTS runtime, speech gates |

## 3. Compatibility Shims

All relocated `core/` files remain as zero-logic PEP 562 compatibility shims pending Phase `9R-C9` cleanup. Every non-shim production caller across `agents/`, `bootstrap/`, `capabilities/`, `core/`, `execution/`, `memory/`, `orchestration/`, `persistence/`, `providers/`, `security/`, `server/`, `services/`, `tools/`, `workflows/`, and `main.py` now imports canonical `interaction.*` directly (AST-enforced by `test_dependency_direction_phase9r_c7_boundaries`).
