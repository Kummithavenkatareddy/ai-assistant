# Dependency Architecture Rules & Cycle Analysis Report (`9R-C8`)

**Phase:** `9R-C8`
**Enforcement Test:** [`test_dependency_direction_phase9r_c8_boundaries`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py)
**Measured Graph Snapshot:** `scratch/metrics_9rc8.json`

---

## 1. AST Dependency & SCC Reduction (`9R-C7` Baseline vs `9R-C8`)

Measured via AST import parsing across Python module roots:

| Graph Scope | Phase `9R-C7` Baseline | Phase `9R-C8` Measured | Change / Outcome |
|---|---|---|---|
| `rule_runtime` (Core 12 roots, excl. `capabilities`) | `max_scc = 44` | `nodes = 364`, `edges = 807`, `scc_count = 3`, `scc_sizes = [35, 2, 2]`, **`max_scc = 35`** | Reduced `44 -> 35` (`-20.5%`) |
| `rule_runtime + capabilities` (13 roots) | N/A (`capabilities/` new) | `nodes = 491`, `edges = 1215`, `scc_count = 5`, `scc_sizes = [35, 29, 5, 2, 2]`, **`max_scc = 35`** | `capabilities/` adds `0` nodes to core `35`-node SCC |
| `full_runtime` (All 18 runtime roots) | `max_scc = 103` | `nodes = 582`, `edges = 1452`, `scc_count = 6`, `scc_sizes = [48, 29, 5, 3, 2, 2]`, **`max_scc = 48`** | Reduced `103 -> 48` (`-53.4%`) |
| `full_with_type_checking` (18 roots incl. `TYPE_CHECKING`) | N/A | `nodes = 582`, `edges = 1455`, `scc_count = 6`, `scc_sizes = [48, 29, 5, 3, 2, 2]`, **`max_scc = 48`** | Identical `max_scc = 48` |

---

## 2. Cycles Eliminated in Phase `9R-C8`

1. **Scheduler <-> Tool Builtins:** Updated [`orchestration/scheduling/scheduler.py`](file:///c:/Users/kvred/projects/ai-assistant/orchestration/scheduling/scheduler.py) & `bootstrap/` wiring so scheduling no longer couples into concrete `execution.tools.builtins` / tool adapters.
2. **Capabilities <-> Interaction (`confirmation_manager`, `capability_registry`):** Extracted `CONFIRMATION_TOKENS` and capability specs into runtime-neutral [`contracts/capability.py`](file:///c:/Users/kvred/projects/ai-assistant/contracts/capability.py), eliminating upward imports from capabilities into interaction.
3. **Browser <-> Speech Service:** Decoupled `capabilities/browser/drivers/controller.py` via `register_browser_speech_provider` wired in `bootstrap/capabilities.py`.
4. **Browser Verifier <-> Execution Desktop Verifier:** Fixed `capabilities/browser/verification.py:138` to import `capabilities.desktop.verification` instead of `execution.verification.desktop`.
5. **WhatsApp `driver <-> verification` & `contact_index <-> contacts_db`:** Extracted `capabilities/whatsapp/chat_verification.py` and broke internal contact cycle.
6. **Spotify `controller <-> shortcuts`:** Decoupled shortcut/controller circular imports (`0` Spotify SCCs).
7. **Desktop 5-Node Cycle:** Decoupled `capabilities/desktop/router.py` dynamic discovery (`0` standalone desktop SCCs).
8. **`workflow_state_machine` & `canonical_task <-> builtins` Cycles:** Eliminated via shimming and capability registry separation.

---

## 3. Remaining Bounded SCCs (Documented For Future `9R-C9+` Cleanup)

- **Core Orchestration / Interaction / Voice SCC (`35` nodes in core; `48` in full runtime):** Driven by runtime orchestration <-> interaction/session/voice callbacks and legacy core compatibility bridges.
- **Browser Subsystem Internal SCCs (`29` nodes across browser drivers/search/adapters + `desktop.app_actions`, and `5` nodes across browser discovery/generic engine/lifecycle/task manager):** Scoped inside browser automation ahead of future flagship browser refactoring (beyond `9R-C8`).
- **Two 2-Node Pairs (`2`):** `memory.episodic_memory <-> memory.memory_manager`, `core.desktop_context_manager <-> core.vision_manager` (+ `3`-node `interaction.voice.tts <-> services.audio.{audio_output,audio_runtime}` in `full_runtime`).
- **Architectural Gate Verified:** [`tests/architecture/test_architecture_rules.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) (including `test_dependency_direction_phase9r_c8_boundaries`) passed cleanly after all edits.
