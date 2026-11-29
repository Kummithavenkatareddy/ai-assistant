# Phase 9R-D — Runtime Architecture & Call Path Audit (`03`)

---

## 1. Canonical Composition & Authoritative Execution Flow

Verified directly across source modules and clean-snapshot execution:

`UnifiedInputPipeline` (`interaction/input_pipeline.py`)  
`-> MainAgent` (`agents/main_agent.py`)  
`-> Orchestrator` (`orchestration/orchestrator.py`)  
`-> PlannerAgent` (`agents/planner_agent.py`) + `DeterministicTaskGraphBuilder` (`orchestration/planning/graph_builder.py`)  
`-> TaskStateStore` (`persistence/task_state_store.py`)  
`-> DeterministicScheduler` (`orchestration/scheduling/scheduler.py`)  
`-> PydanticAIExecutionAgent` (`agents/execution_agent.py`)  
`-> AgentHarness.execute_assigned_step` (`execution/harness.py`)  
`-> ToolCallingLayer` (`execution/tools/calling_layer.py`)  
`-> BaseTool.execute` -> `_do_execute` (`execution/tools/base.py`)  
`-> VerifierAgent` (`agents/verifier_agent.py`).

`bootstrap/composition.py` (`build_runtime(..., isolated=True|False)`) is the sole composition authority injecting runtime-owned `TaskStateStore`, `ApprovalManager`, `CapabilitySigner`, `ToolRegistry`, `ToolCallingLayer`, `DeterministicScheduler`, `Orchestrator`, `UnifiedInputPipeline`, `EventBus`, `RuntimeState`, `TelemetryCollector`, and `SessionManager`.

---

## 2. AST Dependency Edge Classification (`scratch/rd_ast_edges.json`)

Executed against all `408` production Python modules (excluding tests/vendor/scratch):

| Metric | Value | Architectural Implication |
| :--- | :---: | :--- |
| Production Python Modules | **408** | Single consolidated namespace layout |
| Total Internal AST Import Edges | **1,321** | Measured identically to C9 metrics baseline |
| `module_runtime` (top-level imports) | **698** | Loaded eagerly at module import |
| `package_init` (`__init__.py` exports) | **184** | Loaded eagerly on package import |
| `dynamic` (function/method-deferred imports) | **466** | Deferred runtime resolution |
| `TYPE_CHECKING` (static annotation-only) | **5** | Zero runtime import effect |
| **Union-Graph AST SCCs (including `dynamic`)** | **6** (`max_scc = 45`) | Matches C9 baseline ceiling (`<= 46`) |
| **Top-Level Runtime SCCs (`module_runtime` + `package_init`)** | **0 (`max_scc = 0`)** | **100% acyclic module initialization order across all 408 modules** |

*Critical Finding Resolved During Phase 9R-D:* Cold-importing `services.audio.audio_output` prior to `interaction.voice` exposed a live circular import (`services.audio.audio_output` -> `interaction.voice.__init__` -> `interaction.voice.tts` -> `services.audio.audio_runtime` -> `services.audio.audio_output`). Moving `get_audio_runtime` import inside `TTSRuntime.__init__` resolved the crash completely (`COLD_AUDIO_IMPORT_OK`, protected by `test_cold_audio_output_import_without_circular_import_error`).

---

## 3. Canonical Call-Path & State-Ownership Verification

| End-to-End Flow | Verified Code Path | Observed Proof |
| :--- | :--- | :--- |
| **Casual chat / question** | `UnifiedInputPipeline.submit` -> `MainAgent` (`CHAT`) -> `ConversationManager` (bypasses planner/scheduler) | `test_concurrent_http_chat_avoids_task_pipeline`, `test_canonical_input_routing.py` |
| **Actionable task admission & DAG schedule** | `Orchestrator.submit_task` -> `TaskGraph` identity binding -> `DeterministicScheduler.submit_graph` -> live `_claim_worker_slot` | `test_05_real_scheduler_worker_saturation_and_drain`, `SNAPSHOT_9RD_OK 29 VERIFIED` |
| **Approval suspend -> resume -> single dispatch** | `ToolCallingLayer` (`CONFIRMATION_REQUIRED`) -> `ApprovalManager.record_human_decision` -> capability sign -> `BaseTool.execute` -> replay blocked | `test_whatsapp_end_to_end_approved_resource_and_single_execution` |
| **Task cancellation** | `TaskCancellationCoordinator` + `CancellationToken` cooperative check -> `OUTCOME_UNKNOWN`/terminal cleanup | `test_approval_resumption_cross_session_and_argument_tamper_rejected`, `test_04_cancelled_task_clears_active_projection` |
| **Crash recovery sweep** | `bootstrap.lifecycle.startup`: `approval_manager.startup_crash_recovery_sweep()` strictly precedes `orchestrator.recover_durable_queue()` | `test_killed_process_preserves_attempt_and_audit` (`4/4` states) |
