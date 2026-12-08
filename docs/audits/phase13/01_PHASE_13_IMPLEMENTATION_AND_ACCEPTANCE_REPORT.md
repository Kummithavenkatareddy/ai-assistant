# Phase 13 Implementation and Targeted Acceptance Report

**Phase:** SAM Phase 13 — Modular Trusted Tool Infrastructure, Capability Extensibility & Execution Security  
**Date:** 2026-12-08  
**Scope:** Canonical SAM runtime path (`UnifiedInputPipeline -> MainAgent -> Orchestrator -> Planner -> PlanValidator -> DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> BaseTool -> VerifierAgent -> TaskStateStore`) and `capabilities/` packages.

> [!NOTE]
> Live hardware/desktop UI automation (`live_app`, `live_llm`, `hardware`) and full `T5` regression (`pytest tests/`) were NOT executed, in accordance with `AGENTS.md` §5 and `docs/TESTING.md`. All counts below are exact post-final-edit test runs unless explicitly marked pre-final-fix or historical baseline.

---

## 1. WP0 — Narrow Phase 12 Prerequisite Closure

1. **Canonical voice pre-admission race (`test_voice_session_pre_admission_races_discard_stale_turns`)**
   - Hardened `interaction/voice/session.py` (`ConversationSession`) so the final pre-submission lock check rejects stale turns when `self.state == ConversationSessionState.INTERRUPTING` in addition to `is_cancelled` and epoch divergence.
   - Updated `tests/security/test_phase9r_c9_followups.py` onto the canonical `IntentionalSpeechGate.evaluate` path inside `UnifiedInputPipeline`, preserving `assert submitted == []`.
   - Observed result: `tests/security/test_phase9r_c9_followups.py` passes (`8 passed` within `207 passed` security run).

2. **Durable auto-replan budget survival across backend restart / recovery**
   - Hardened `orchestration/orchestrator.py` (`Orchestrator._should_auto_replan`) to compute `attempt = max(mem_attempt, persisted_attempt)` by counting persisted `CLOSED_LOOP_REPLAN_ACTIVATED` events from `TaskStateStore.get_task_events(req.task_id, limit=1000)` alongside in-memory `_replan_attempt`.
   - Verified in `tests/services/test_phase13_security_and_capabilities.py::test_wp0_auto_replan_budget_persists_across_restart` across two sequential isolated `AppRuntime` instances sharing one SQLite database.

3. **Corrective replanning fences & privacy/identity prerequisites**
   - Confirmed `OUTCOME_UNKNOWN`, `WAITING_FOR_USER`, `WAITING_FOR_APPROVAL`, `PAUSED`, `recovery_eligible is False`, and security/approval rejections block automatic replanning (`test_wp0_replan_blocks_outcome_unknown_and_security_violations`).
   - Verified `tests/services/test_phase12_wp0_gate.py` and all 16 scenarios in `tests/services/test_phase12_agent_acceptance.py` pass post-edit.

---

## 2. WP1 — Live Registry & Capability Inventory Summary

Verified live state against `bootstrap.capabilities.create_default_tool_registry()`, `CapabilityRegistry`, and `VerificationRegistry`:
- **29 production tools** across **9 modular `capabilities/` domains** (`antigravity`, `browser`, `desktop`, `filesystem`, `spotify`, `terminal`, `utilities/weather`, `vscode`, `whatsapp`).
- **13 built-in application entries** in `CapabilityRegistry` (plus domain specs registered via `register_builtin_capabilities` in full runtime bootstrap).
- **46 registered verifier keys** in `VerificationRegistry` after adding explicit `ReadOnlyPayloadVerifier` bindings (`weather`, `weather.query`, `antigravity`, `antigravity.status`, `vscode.get_status`).
- Reconciled stale defects found during inventory:
  - Fixed `ALIAS_MAP["browser_select"]` in `execution/tools/registry.py` from `"browser.type"` to `"browser.select"`.
  - Updated stale `"TaskScheduler"` / `"ActionExecutor"` / `"SamHarness"` `executor_delegate` metadata strings across all 8 built-in `capabilities/*/capability.py` specs and `capabilities/registry.py` (`"DeterministicScheduler"` / `"AgentHarness"`).

---

## 3. WP2 — Canonical Modular Tool Contracts & Discovery Compaction

- Extended `contracts/tool.py` (`ToolContract`) with optional declarative metadata fields (`capability_domain`, `operation_id`, `side_effect_class`, `prerequisites`, `availability_check`, `resource_scope`, `expected_observations`), runtime availability method `is_available() -> Tuple[bool, str]`, mock-safe helper `check_tool_availability(tool)`, and `to_catalogue_entry()`. Zero runtime package imports were introduced into `contracts/`.
- Extended `execution/tools/registry.py` (`ToolRegistry`) with `availability_status()`, `list_executable_tools()`, and goal-relevant capability pruning `select_relevant_tools(goal, max_tools=12)`.
- Wired `agents/planner_agent.py` (`PlannerAgent.build_tool_catalogue(goal=...)`), `orchestration/planning/planner.py` (`_safe_tool_catalogue` / `_safe_capability_catalogue` preserving compatibility with minimal test stubs), and `agents/execution_agent.py` to exclude unavailable tools and prune catalogues by goal relevance.
- Tightened `orchestration/planning/validator.py` (`PlanValidator.validate`) to reject unavailable tools (`PlanValidationError`) via `check_tool_availability`.
- **Measured Prompt Compaction (Observed Live Output):**
  - Full catalogue for `"Check weather in Bangalore"`: `29` tools, `4,754` characters.
  - Pruned catalogue via `select_relevant_tools`: `12` tools (retaining `weather.query`), `1,850` characters (**61.1% character reduction**).

---

## 4. WP3 & WP4 — Trusted Invocation Boundary & Resource Isolation

- **`execution/tools/base.py` (`BaseTool.execute`):**
  - Added recursive nested key scan (`_find_forbidden_caller_flag`, depth 8) rejecting untrusted caller flags (`confirmed`, `_confirmed`, `bypass_approval`, `approved`, `is_confirmed`, `is_approved`, `bypass_permission`, `skip_confirmation`, `trusted_override`, `force_safe`, `tool_verified`, `tool_reported_verified`, `assume_verified`, `force_verified`, `trust_execution`, `skip_verification`, `bypass_verification`) at any nested dict/list depth.
  - Enforced runtime availability via `check_tool_availability(self)` returning `CAPABILITY_UNAVAILABLE` (`CapabilityUnavailableError`).
- **`execution/tools/calling_layer.py` (`ToolCallingLayer`):**
  - Added Step 3.6 `CAPABILITY_UNAVAILABLE` gate before permission evaluation and resource locking.
  - Extended `_validate_and_fill_arguments` to recursively reject unresolved dependency templates (`{{...}}`) cleanly before tool execution (`MALFORMED_ARGUMENTS`), and to validate parameter types (`string`/`int`/`bool`) and `enum_values`.
  - Updated `_derive_canonical_resource_id` so `files.move` binds both canonical source and destination (`move:<src>-><dst>`), and filesystem/reference paths canonicalize consistently at both approval creation and invocation claim.
- **Resource isolation (WP4):** Verified mutually exclusive `ResourceManager.hold` serialization on shared resources and pre-execution cooperative cancellation (`CAPABILITY_UNAVAILABLE` / `CANCELLED`) cleanly aborting `_do_execute`.

---

## 5. WP5 — Independent Verification & Evidence Integrity

- Added `capabilities/utilities/verification.py` (`ReadOnlyPayloadVerifier`) and registered keys `"weather"`, `"weather.query"`, `"antigravity"`, `"antigravity.status"`, and `"vscode.get_status"` in `bootstrap/capabilities.py`, eliminating silent fallback to `DesktopVerifier`.
- Tightened `agents/verifier_agent.py` (`VerifierAgent.validate_verification_request`) so evidence references are validated against `task_id`, `attempt_id`, `step_id`, `plan_id`, `plan_version`, and canonical/aliased `tool_name` (`weather.query` <-> `weather_query`, `browser.perform_web_task` <-> `perform_web_task`).

---

## 6. WP6 — Windows Filesystem & Resource Security

- **`capabilities/filesystem/path_sanitizer.py`:** Added `is_reparse_point`, `verify_handle_path_on_windows` (Win32 `ctypes.windll.kernel32.GetFinalPathNameByHandleW` over `msvcrt.get_osfhandle(fd)` plus POSIX `fstat`/`stat` fallback), and `assert_no_reparse_chain` detecting directory junction/symlink escapes below authorized workspace roots.
- **`capabilities/filesystem/tools.py` & `safe_writer.py`:**
  - `FileReadTool`: eliminates double-open TOCTOU gap via a single `os.open(..., O_RDONLY|O_BINARY)` -> `verify_handle_path_on_windows(fd, ...)` -> `os.fdopen(fd, "rb")` binary sniff + bounded read (`handle_verified=True` in result payload).
  - `FileCreateTool` / `SafeFileWriter.create_new_atomic`: atomic `os.O_CREAT | os.O_EXCL` creation failing closed with `FileExistsError` on concurrent existence, verifying parent reparse safety and handle path.
  - `SafeFileWriter.stage_write` & `commit_staged_write`: reject leaf and parent-escape reparse points immediately before backup / `os.replace`.
  - `FileListTool` & `FileMoveTool`: filter reparse entries cleanly during listing and check source/destination reparse chains before moving.
- **Explicit Technical Limit:** User-space Win32 `GetFinalPathNameByHandleW` verification closes double-open races and verifies open file descriptors against workspace boundaries prior to reading; it does not replace kernel-level filesystem minifilters or mandatory `OPEN_BY_FILE_ID` locking across concurrent external OS processes.

---

## 7. WP7 — Isolated Modular Reference Capability (`capabilities/reference/`)

- Added `capabilities/reference/` (`__init__.py`, `capability.py`, `tools.py`, `verification.py`) exposing `ReferenceInspectTool` (`reference.inspect`), `ReferenceRecordTool` (`reference.record` with `SAFE_WRITE` create vs `CONFIRMATION_REQUIRED` overwrite via `evaluate_dynamic_risk`), `ReferenceVerifier`, and `register_reference_capability(...)`.
- Kept **excluded from production `create_default_tool_registry()`** while demonstrating end-to-end canonical planning, validation, execution, and read-only SHA-256 verification without core agent/orchestrator/scheduler modifications.

---

## 8. Post-Final-Edit Test Evidence Summary

| Command / Batch | Scope | Result | Timing | Status vs Phase 13 |
|---|---|---|---|---|
| `pytest tests/services/test_phase13_security_and_capabilities.py` | WP0–WP7 Phase 13 suite | `9 passed` | 5.83s | Post-final-edit pass |
| `pytest tests/agents/ tests/orchestration/ tests/architecture/test_architecture_rules.py tests/architecture/test_contract_integrity.py tests/architecture/test_hardened_tool_execution.py` | Agents, orchestration, architecture & contract invariants | `135 passed` | 86.46s | Post-final-edit pass |
| `pytest tests/capabilities/ tests/contracts/ tests/services/test_phase12_agent_acceptance.py tests/services/test_phase12_wp0_gate.py tests/services/test_phase13_security_and_capabilities.py tests/services/test_voice_session.py` | Capabilities, contracts, voice session, Phase 12 acceptance + WP0 + Phase 13 | `136 passed` | 906.66s | Post-final-edit pass |
| `pytest tests/security/ --ignore=tests/security/test_phase9e_security_and_terminal.py -m "not hardware and not live_app and not live_llm and not benchmark"` | Security invariants, HITL approvals, filesystem sandbox, C9 followups | `207 passed` | 76.18s | Post-final-edit pass |
| `pytest tests/execution/test_generic_browser_automation.py tests/execution/test_orchestrator_phase7.py -k "test_scenario_e_compound_taskgraph or test_scenario_2_simple_desktop_task_lifecycle"` | Targeted execution re-check after mock availability & alias fixes | `2 passed` | 4.19s | Post-final-edit pass |
| Pre-existing failures outside Phase 13 scope (observed before final edit cleanly in isolation) | `test_phase9e_security_and_terminal.py` (`6 failed`, Pydantic eager `StepPlanContract` construction before `validate_replacement`), `test_phase9d_approval_lifecycle.py` (`7 failed`, lambda mocks missing `constraints=`), `test_phase9c_voice_decoupling.py` (`1 failed`, Phase 11R `cancel_audio` kwargs) | Documented accurately | Pre-existing | Pre-existing Phase 11R/12 mismatches (not Phase 13 regressions) |
| Full `T5` regression (`pytest tests/`) | Not run per `AGENTS.md` §5 | Not executed | — | Historical baseline `1,944` (`scratch/pytest_9f_final.xml`) remains separate |
