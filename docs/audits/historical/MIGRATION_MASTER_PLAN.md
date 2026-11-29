# SAM — Master Migration Execution Plan
## End-to-End Architecture Migration, Implementation, Integration & Verification

**Project:** SAM — A Modular Agentic Framework for OS-Level Task Automation  
**Repository:** `C:\Users\kvred\projects\ai-assistant`  
**Execution Environment:** Google Antigravity  
**Execution Mode:** Phased autonomous implementation, integration, testing, and hardening  

---

## 1. Goal Description

This master migration plan outlines the complete execution sequence to transition the SAM AI Assistant codebase into a modular, secure, resilient, and fully verified agentic system.

The migration addresses critical architectural boundaries and vulnerabilities identified in previous audits:
1. Eliminating caller-controlled confirmation flags and parameter mutation bypasses through an authoritative, process-bound, single-use Trusted Approval Architecture (`ExecutionCapability`, `ApprovalManager`, `ApprovalAuditLedger`, `TaskStateStore`).
2. Establishing a clean, non-overridable template method execution boundary (`BaseTool.execute()`) that strictly gates sensitive operations.
3. Formalizing the three-agent architecture (`Planner`, `Executor`, `Verifier`) with clear interface contracts, deterministic task graphs, and separate responsibilities.
4. Modernizing orchestration (`Coordinator`, `DeterministicScheduler`, `ExecutiveAgent`) while preserving the strict invariant that ordinary conversation bypasses task planning and execution.
5. Hardening filesystem and terminal operations via sandboxing and path validation.
6. Integrating human-in-the-loop approvals into both backend workflows and the PySide6 desktop application interface.
7. Implementing declarative skill definitions and policy enforcement.
8. Verifying zero regressions against baseline tests and validating end-to-end user workflows.

---

## 2. Invariants & Non-Negotiable Core Subsystems

- **Audio Input Ownership:** `AudioInputRuntime` remains the sole owner of the microphone via `AudioLockManager`. No duplicate capture loops or competing threads are introduced.
- **TTS Runtime:** `TTSRuntime` and `KokoroTTS` lifecycle is preserved without duplicate speech workers.
- **Deterministic Scheduling:** The V2 `DeterministicScheduler` and `ResourceManager` deterministic lock acquisition ordering are preserved.
- **Conversation vs Action Boundary:** Ordinary conversational queries bypass task execution entirely and respond immediately via `ConversationManager`. Only actionable requests enter the task planning and execution pipeline.
- **Hardware Constraints:** All components remain operable on 16 GB RAM laptops with CPU-based local execution and cloud LLM fallback.
- **Database Safety:** `database/memory.db` is healthy and intact (12.5 MB, 25 tables, `PRAGMA user_version = 0`). Temporary SQLite WAL/SHM files are not manually deleted or recreated. Isolated in-memory or temporary databases are used for automated test suites.

---

## 3. Phase Dependency Graph

```mermaid
flowchart TD
    P0["Phase 0: Baseline Audit & Reconcile"] --> P1["Phase 1: Contracts & Schema Foundation"]
    P1 --> P2["Phase 2: Tool Calling & Trusted Approvals (Slice 2)"]
    P2 --> P3["Phase 3: Planner, Executor, Verifier Separation"]
    P3 --> P4["Phase 4: Orchestrator Modernization & Delegation"]
    P4 --> P5["Phase 5: Agent Harness, Sandbox & Filesystem"]
    P2 --> P6["Phase 6: Human-in-the-Loop Approval Integration"]
    P5 --> P6
    P6 --> P7["Phase 7: PySide6 Desktop GUI Integration"]
    P4 --> P8["Phase 8: Declarative Skills & Policies"]
    P7 --> P9["Phase 9: End-to-End Hardening & Verification"]
    P8 --> P9
```

---

## 4. Phase Breakdown

### Phase 0 — Baseline Architecture Audit (Complete & Revalidated)
- Current repository state verified: branch `agents-hardening`, HEAD `4bd93e4441561271e57330bed2dae67eadb87645`.
- `memory.db-shm` and `wal` changes root-caused as ephemeral SQLite WAL files checked in during an active connection.
- Baseline test results reconciled: 1,297 discovered, 1,274 passing, 23 failures (21 external mock/hardware dependencies, 1 intentional Slice 1 caller-flag interception, 1 scheduler concurrency thread timing flake).

### Phase 1 — Contracts and Schema Foundation
- Refactor `contracts/tool.py` to establish `BaseTool.execute()` as a template method validating `ExecutionCapability` for sensitive tools and delegating to `_do_execute()`.
- Standardize `contracts/action_result.py` with explicit status codes: `SUCCESS`, `EXECUTION_FAILURE`, `VERIFICATION_FAILURE`, `OUTCOME_UNKNOWN`, `REQUIRES_APPROVAL`, `CANCELLED`.
- Verify runtime neutrality of all contracts.

### Phase 2 — Tool Calling and Execution Security (Phase 1A Slice 2)
- Wire `ToolRegistry.register()` to enforce that sensitive tools use `_do_execute()` and do not bypass capability checks.
- Wire `AgentHarness._execute_action()`:
  `PREPARING -> PENDING -> CLAIM -> CAPABILITY_ISSUED -> INVOKING -> EXECUTE -> FINALIZE`
- Migrate production adapters: `WhatsAppSendMessageTool`, `FileWriteTool`, `FileDeleteTool`, `TerminalExecuteTool`.
- Migrate legacy `tests/hardening/test_whatsapp_confirmation_resumption.py` to use trusted approvals.
- Add `tests/security/test_trusted_approvals_slice2.py` verifying full pipeline.

### Phase 3 — Planner, Executor, and Verifier Architecture
- Implement `core/planner/task_graph_planner.py` conforming to `IPlanner`. Disallow direct execution from planner.
- Implement `execution/agents/execution_agent.py` conforming to `IExecutionAgent`.
- Implement `execution/agents/verifier_agent.py` conforming to `IVerifier`.
- Add contract tests in `tests/contracts/test_agent_contracts.py`.

### Phase 4 — Orchestrator Modernization and Agent Delegation
- Modernize `core/coordinator/coordinator.py` and `core/executive_agent.py`.
- Fast path for conversation queries; DAG task planning for action goals.
- Cooperative cancellation and timeout handling via `CancellationToken`.

### Phase 5 — Agent Harness, Sandbox, and Filesystem Execution
- Harden `AgentHarness` closed loop.
- Path boundary enforcement in `execution/security/path_sanitizer.py`.
- Command denylist and process group termination in `execution/drivers/desktop/terminal_actions.py`.

### Phase 6 — Human-in-the-Loop Approval System
- Bridge `core/confirmation_manager.py` with `security/approval_manager.py`.
- Persist approval requests with action hashes and expiration.
- Wire resolution through `ui/controllers/command_controller.py`.
- Handle startup recovery and outcome unknown for ambiguous operations.

### Phase 7 — PySide6 Desktop Application Integration
- Integrate confirmation panel in `ui/widgets/confirmation_panel.py`.
- Ensure main-thread Qt signal updates and non-blocking background workers.
- Preserve single-owner microphone model (`AudioInputRuntime`).

### Phase 8 — Declarative Skills and Policies
- Implement `core/skills/schema.py` (`SkillDefinition`).
- Implement `core/skills/registry.py` (`SkillRegistry`).
- Implement `core/skills/policy_engine.py` (`PolicyEngine`).

### Phase 9 — End-to-End Integration, Hardening & Verification
- Comprehensive e2e integration tests in `tests/e2e/test_migrated_system_e2e.py`.
- Full regression run.
- Final documentation deliverables (`ARCHITECTURE.md`, `SECURITY_ARCHITECTURE.md`, `MIGRATION_PROGRESS.md`, `TESTING_REPORT.md`, `DECISIONS.md`).

---

## 5. Execution Status Summary

All 10 migration phases (Phase 0 through Phase 9) have been fully implemented, integrated, verified, and documented.
- **Contract Tests:** 16 passed
- **Security Tests:** 78 passed
- **Coordinator & Delegation Tests:** 8 passed
- **Declarative Skills & Policies Tests:** 6 passed
- **UI & Audio Tests:** 4 passed
- **End-to-End Tests:** 5 passed
- **Total New Migration Tests:** 117 passed (100% pass rate)
- **Zero Regressions:** Pre-existing passing baseline preserved across entire test suite.

