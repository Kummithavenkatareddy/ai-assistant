# Dependency Rules, Scope Comparison & Cycle Report (`9R-C7`)

## 1. Phase `9R-C5` vs `9R-C6` vs `9R-C7` Normalized Dependency Metrics

Analysis conducted under identical AST scope filters separates why the external `9R-C6` review saw `largest_scc = 122` when `capabilities/` and `full_scope` edges were included vs `58` under `9R-C5`/`9R-C6` `rule_runtime` scope:

| Metric Scope | `9R-C6` Reported Baseline | `9R-C7` Final Measured | Change |
|---|---:|---:|---|
| **`rule_runtime`** (excludes `capabilities/`, excludes `TYPE_CHECKING`) | `max_scc = 58` | **`max_scc = 44`** (`411` nodes, `1,260` edges) | **-14 nodes (-24.1%)** |
| **`full_runtime`** (includes `capabilities/`, excludes `TYPE_CHECKING`) | `max_scc = 122` (`~1,620` edges) | **`max_scc = 103`** (`492` nodes, `1,646` edges) | **-19 nodes (-15.6%)** |
| **`full_with_type_checking`** | — | **`max_scc = 103`** (`492` nodes, `1,649` edges) | Only `3` `TYPE_CHECKING`-only edges |

## 2. Structural Bridges Broken in Phase `9R-C7`

Breaking the upward edges below pulled `orchestration`, `agents.planner_agent`, `agents.execution_agent`, `agents.verifier_agent`, `memory`, `pipelines`, and `server` cleanly out of the giant SCC:

1. `interaction/voice/tts.py` (`pipelines/voice/tts_runtime.py`) `-> server.ws` broken via `register_audio_egress_handler()`.
2. `orchestration/planning/graph_builder.py` `-> providers.llm.gemini_client` broken via `providers.llm.gateway.generate_chat()`.
3. `providers/llm/gemini_client.py` `-> services.assistant_manager / core.context.manager / core.vision_manager` broken via `register_gemini_context_builder()`.
4. `memory/episodic_memory.py` `-> services.assistant_manager / services.proactive_suggestion_engine` broken via `register_active_project_resolver()` and direct `providers.llm.gateway.generate_chat()`.
5. `services/greeting_engine.py` `-> core.llm_providers.ollama_client` removed (unused import).

## 3. Small SCC Breakdown (`rule_runtime`)

Under `rule_runtime`, all SCCs > 1 node are strictly `<= 44` (`[44, 5, 4, 4, 3, 2, 2, 2, 2]`):
- **44-node residual SCC:** Primarily `providers.voice.* <-> interaction.input_pipeline / interaction.voice` and `execution.drivers.browser.*` + `core.{slot_types,task_context,deadline_manager,proactive_engine}`.
- **Isolated small SCCs (< 10 nodes):**
  - `execution.drivers.desktop.*` (5 nodes)
  - `core.canonical_task <-> execution.{adapters.browser,tools.builtins,tools.registry}` (4 nodes)
  - `core.workflow_state_machine <-> workflows.{browser,spotify,whatsapp}` (4 nodes)
  - `interaction.voice.tts <-> services.audio.{audio_output,audio_runtime}` (3 nodes, newly decoupled from giant SCC)
  - `memory.episodic_memory <-> memory.memory_manager` (2 nodes, newly isolated inside `memory/`)
  - `core.desktop_context_manager <-> core.vision_manager` (2 nodes)
  - `execution.drivers.spotify.{controller,shortcuts}` (2 nodes)
  - `execution.drivers.whatsapp.driver <-> execution.verification.whatsapp` (2 nodes)

## 4. Enforced Architecture Guardrails (`tests/architecture/test_architecture_rules.py`)

`test_dependency_direction_phase9r_c7_boundaries` enforces via AST:
1. `memory/` has `0` imports from `services`, `orchestration`, `agents`, `execution`, `server`, `ui`, `capabilities`, `workflows`.
2. `providers/` has `0` imports from `orchestration`, `workflows`, `services.assistant_manager`, `core.context`, `core.vision_manager`.
3. `interaction/voice/tts.py` has `0` imports from `server.*`.
4. `0` non-shim production imports to relocated `9R-C7` shims (`core.{unified_input_pipeline,pending_interaction,confirmation_manager,conversation_manager,context_assembler,task_ownership_resolver,context,session,interaction,llm_providers}`, `services.voice.*`, `pipelines.voice.*`) or `core.conversation_task_router`.
5. Unique canonical definitions under `interaction/` for `UnifiedInputPipeline`, `SessionManager`, `ContextManager`, `ContextAssembler`, `PendingInteractionManager`, `ConfirmationManager`, `Layer1IntentRouter`, `ConversationSession`, `TTSRuntime`.
6. Zero `contracts.*`, `bootstrap.*`, or `events.*` modules in any dependency cycle.
