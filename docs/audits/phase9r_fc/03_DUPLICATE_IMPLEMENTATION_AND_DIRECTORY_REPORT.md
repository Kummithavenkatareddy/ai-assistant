# Phase 9R-FC — Duplicate Implementation & Directory Investigation Report (`03`)

---

## 1. Owner-Reported Directory Check: `agents/` vs `core/agents/`

- **`core/agents/` Physical Status:** **Physically absent** (`Path('core/agents').exists() == False`). No Python files, stubs, or `__pycache__` directories remain under `core/agents/`.
- **Canonical Authoritative Directory (`agents/`):** Active with `6` first-party files: `__init__.py`, `_concurrency.py`, `main_agent.py`, `planner_agent.py`, `execution_agent.py`, `verifier_agent.py`.
- **Same-Named `"agents"` Folders Verified Non-Duplicate (`Category D — Distinct Responsibilities`):**
  - `contracts/agents/` — Pydantic & ABC interface contracts (`intent.py`, `planning.py`, `execution.py`, `executor.py`, `orchestration.py`, `planner.py`, `verifier.py`).
  - `frontend/src/components/agents/` — React TypeScript agent panel UI components.
  - `tests/agents/` — Agent unit/concurrency tests.

---

## 2. Investigation of All Other Duplicate-Named Directory Groups (`34` Name Collisions)

All `34` directory name collisions discovered across the tree fall cleanly into two non-overlapping groups:

1. **Source Package vs Matching Test / Frontend Component Mirrors (`Category D`):**
   - `capabilities/` vs `tests/capabilities/` vs `src-tauri/capabilities/` (Tauri v2 capability JSON ACLs!)
   - `contracts/`, `core/`, `events/`, `execution/`, `interaction/`, `memory/`, `orchestration/`, `providers/`, `security/`, `server/`, `services/`, `workflows/` vs `tests/*/`
   - `frontend/src/` vs `src-tauri/src/` (TypeScript React UI vs Rust Tauri host)
   - `frontend/src/services/audio` vs `services/audio`, `frontend/src/components/voice` vs `interaction/voice`, `frontend/src/services` vs `services`
   - `tools/` (`wakeword_testing`/`training`) vs `execution/tools/` (`BaseTool`, `ToolCallingLayer`, `ToolRegistry`)
2. **Same-Name Subpackages Across Architecture Layers (`Category D — Verified Distinct`):**
   - **`core/cancellation/` vs `orchestration/cancellation/`:** `core/cancellation/token.py` holds runtime-neutral `CancellationToken` / `CancellationError` (`21` prod importers including drivers & `providers/`); `orchestration/cancellation/__init__.py` re-exports `TaskCancellationCoordinator` cleanly without circular dependencies.
   - **`capabilities/browser/adapters/` vs `capabilities/browser/search/adapters/`:** Both actively consumed (`task_planner.py` + `automation_manager.py` resolve website aliases via `browser.adapters.registry`; multi-site search adapters live in `browser.search.adapters`).
   - **`providers/vision/` vs `services/vision/`:** `providers/vision/` houses model transport (`gemini_provider`, `ollama_provider`, `base_provider`); `services/vision/` houses desktop screen capture, UI grounding, ambiguity resolution, and spatial reasoning.
   - **`providers/wakeword/` vs `services/wakeword/`:** `providers/wakeword/` wraps OpenWakeWord inference; `services/wakeword/` houses runtime engine, speaker verification, diagnostics, and supervisor.
   - **`providers/voice/` vs `interaction/voice/`:** `providers/voice/` houses external STT/TTS voice providers (`cloud_voice`, `local_voice`, `sarvam_voice`); `interaction/voice/` houses turn state, `ConversationSession`, `TurnManager`, `TTSRuntime`, and speech gates.

---

## 3. Exact Content-Hash Duplicates Detected (`2` Groups)

| Identical Hash Group | Status | Disposition |
| :--- | :--- | :--- |
| `models/resource_manager/requests.py` == `providers/resource_manager/requests.py` | Ignored historical mirror vs canonical file | **`PROTECTED`** — preserved temporarily until canonical `providers/resource_manager/` is committed |
| `models/resource_manager/results.py` == `providers/resource_manager/results.py` | Ignored historical mirror vs canonical file | **`PROTECTED`** — preserved temporarily until canonical `providers/resource_manager/` is committed |

*(Zero unintended duplicate Python source implementations remain in active packages.)*

---

## 4. Semantic Duplicates & Dormant/Obsolete Modules Removed

1. **`core/execution_failure.py` -> `DELETE_OBSOLETE`:** Dormant `ExecutionFailure` dataclass (`46` LOC, `0` prod/test/script/spec callers), semantically superseded by `contracts/action_result.py:ActionResult.execution_failure`.
2. **`core/task_lifecycle.py` -> `DELETE_OBSOLETE`:** Legacy `AgentPool`/`TaskScheduler` event enum module (`172` LOC, `0` prod callers), semantically superseded by `core/system_events/event_types.py:SystemEventType` and `orchestration/decision_models.py:ExecutionRoute`.
3. **`providers/tts/kokoro_tts.py` + `providers/tts/__init__.py` -> `DELETE_OBSOLETE`:** Legacy `TextToSpeechEngine` (`748` LOC, self-marked `[LEGACY / TEST ONLY]`, `0` callers anywhere), superseded by `interaction/voice/tts.py:TTSRuntime` + `services/audio/audio_runtime.py`.
4. **`frontend/src/components/voice/VoiceStateLabel.tsx` -> `DELETE_OBSOLETE`:** Unused pre-Orb React voice status component (`136` LOC, `0` imports), superseded by `frontend/src/components/voice/OperationalOrb.tsx`.
5. **`build.py` -> `DELETE_OBSOLETE`:** Legacy root PyInstaller build script (`46` LOC) copying `.env` into `dist/`, superseded by `build_packaging/build_sidecar.py` & `build_packaging/sam-backend.spec`.
6. **`app-icon.png` -> `DELETE_OBSOLETE`:** Unreferenced root PNG leftover superseded by `assets/icon.ico` & `src-tauri/icons/`.
