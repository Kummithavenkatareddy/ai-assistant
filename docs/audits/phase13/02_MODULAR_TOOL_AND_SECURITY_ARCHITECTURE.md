# Modular Tool & Security Architecture (Phase 13)

## 1. Authoritative Boundary Architecture

```mermaid
flowchart LR
    U["UnifiedInputPipeline / MainAgent"] --> O["Orchestrator"]
    O --> P["Planner / PlannerAgent<br/>(Goal-pruned, available tools only)"]
    P --> V["PlanValidator<br/>(Schema, DAG, is_available gate)"]
    V --> S["DeterministicScheduler<br/>(TaskGraph + ResourceManager)"]
    S --> EA["ExecutionAgent / AgentHarness"]
    EA --> TCL["ToolCallingLayer<br/>(9 Pre-Invocation Security Checks)"]
    TCL --> BT["BaseTool.execute()<br/>(Recursive flag & capability verify)"]
    BT --> DO["_do_execute()<br/>(Handle / Atomic OS Guard)"]
    DO --> VA["VerifierAgent + VerificationRegistry<br/>(Read-only independent verification)"]
```

## 2. Registry & Separation Responsibilities

| Component | Module | Responsibility | Forbidden Coupling |
|---|---|---|---|
| **Contract Layer** | `contracts/tool.py`, `contracts/capability.py` | Declarative metadata (`capability_domain`, `operation_id`, `side_effect_class`, `prerequisites`, `resource_scope`, `expected_observations`), `is_available()`, `to_catalogue_entry()` | Zero runtime imports from `execution/`, `security/`, `agents/`, `orchestration/`, `capabilities/` |
| **Tool Registry** | `execution/tools/registry.py` | Tool lookup, alias normalization (`browser_select` -> `browser.select`), availability filtering (`list_executable_tools`), goal-scoped pruning (`select_relevant_tools`) | Does not store credentials, UI state, or approval state |
| **Capability Registry** | `capabilities/registry.py` | Declarative app specifications (`ApplicationCapability`) for UI/application semantics and action prerequisites | Does not execute OS automation or own locks |
| **Verification Registry** | `execution/verification/registry.py` | Read-only verifier lookup (`BaseVerifier` per tool/domain, including `ReadOnlyPayloadVerifier`) | Never mutates state or re-executes mutating tools |
| **Bootstrap Wiring** | `bootstrap/capabilities.py` | Sole production wiring uniting `ToolRegistry`, `CapabilityRegistry`, and `VerificationRegistry` | Does not embed policy logic; excludes isolated `capabilities/reference/` from production defaults |

## 3. Nine-Layer Pre-Invocation Enforcement Boundary

Across `AgentHarness -> ToolCallingLayer -> BaseTool.execute`, tool calls traverse these fail-closed gates:

1. **Forged flag & bypass rejection:** `StepExecutionRequest` Pydantic validators, `validate_caller_security`, and `BaseTool._find_forbidden_caller_flag` recursively reject untrusted caller flags (`confirmed`, `_confirmed`, `bypass_approval`, `force_verified`, etc.).
2. **Task identity match:** `ToolCallingLayer` rejects cross-task actions (`context.task_id != action.task_id` -> `TaskMismatchError`).
3. **Observation freshness:** Stale visual/DOM observation IDs fail closed (`STALE_OBSERVATION`).
4. **Canonical tool & operation resolution:** Unknown tools/operations reject cleanly without fuzzy execution.
5. **VerifierAgent read-only isolation:** `VerifierAgent` callers are rejected on any non-`READ_ONLY` tool (`VERIFIER_MUTATION_FORBIDDEN`).
6. **Runtime availability prerequisite:** `check_tool_availability(tool)` rejects unavailable tools in both `ToolCallingLayer` (Step 3.6) and `BaseTool.execute` (`CAPABILITY_UNAVAILABLE`), matching `PlanValidator`.
7. **Argument schema & unresolved template rejection:** `_validate_and_fill_arguments` resolves aliases/defaults, recursively rejects unresolved `{{...}}` dependency templates, and enforces scalar types/enums (`MALFORMED_ARGUMENTS`).
8. **Dynamic risk, HITL approval & HMAC capability binding:** `PermissionManager` + `ApprovalManager` + `CapabilitySigner` bind `task_id`, `attempt_id`, `tool_name`, `operation`, canonical `canonical_resource_id` (including `move:<src>-><dst>` for `files.move` and canonical filesystem/reference paths), and SHA-256 argument digest; single-use capability consumption occurs deterministically on `BaseTool.execute`.
9. **Resource lock & cancellation checks:** `ResourceManager.hold` serializes conflicting resource claims while `CancellationToken` aborts pre-execution work cleanly (`CANCELLED`).

## 4. Windows Filesystem Security Model

| Vector | Guard Implemented | Location |
|---|---|---|
| Path traversal / UNC / DOS device (`CON`, `NUL`) / protected OS & SAM DB paths | `ScopedFileSystemPolicy` + `PathSanitizer.sanitize_path` | `security/filesystem_policy.py`, `capabilities/filesystem/path_sanitizer.py` |
| NTFS junctions & symlinks below workspace roots | `is_reparse_point` + `assert_no_reparse_chain` | `capabilities/filesystem/path_sanitizer.py` |
| Double-open read race / redirected handle | Single `os.open(O_RDONLY\|O_BINARY)` -> `verify_handle_path_on_windows` (`kernel32!GetFinalPathNameByHandleW`) -> `os.fdopen` sniff + bounded read | `capabilities/filesystem/tools.py` (`FileReadTool`) |
| Concurrent file creation race (`files.create`) | Atomic `os.O_CREAT \| os.O_EXCL` + handle verify | `capabilities/filesystem/safe_writer.py` (`create_new_atomic`) |
| Reparse/symlink swap between stage & commit | Leaf `is_reparse_point` & parent root-containment check immediately prior to `os.replace` | `capabilities/filesystem/safe_writer.py` (`commit_staged_write`) |
| Reparse leakage in directory listing / move | `is_reparse_point` skip in `FileListTool`; `assert_no_reparse_chain` on source/dest/parent in `FileMoveTool` | `capabilities/filesystem/tools.py` |

**Residual OS Boundary Honesty:** Win32 `GetFinalPathNameByHandleW` operates at user-mode file descriptor verification time. While eliminating check-then-open double-open gaps and rejecting redirected handles/reparse chains before I/O, kernel-level minifilter/exclusive `OPEN_BY_FILE_ID` arbitration across hostile external OS processes remains outside pure Python user-space enforcement.
