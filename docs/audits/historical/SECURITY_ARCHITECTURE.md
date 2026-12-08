# SAM — Security Architecture & Trusted Approval Lifecycle

**Project:** SAM AI Assistant  
**Date:** 2026-11-05  

---

## 1. Threat Model & Security Objectives

The SAM security architecture protects system integrity and user resources against:
1. **Prompt Injection & Caller Bypass:** Untrusted LLM outputs or callers injecting flags (`confirmed: True`, `_confirmed: True`) to trigger privileged operations.
2. **Parameter Mutation & Tampering:** Altering operation arguments after approval has been granted by the human user.
3. **Approval Replay:** Reusing an approved confirmation token across multiple attempts or distinct tasks.
4. **Direct Adapter Bypass:** Directly invoking adapter methods (`WhatsAppSendMessageTool.execute()`, `TerminalExecuteTool.execute()`, `FileDeleteTool.execute()`) without passing through orchestrator and calling-layer gates.
5. **State Inconsistency & Race Conditions:** Concurrent double-execution attempts racing to claim a single approval.

---

## 2. Core Security Primitives

### 2.1 Cryptographic Execution Capability (`security/capability.py`)
- **HMAC-SHA256 Signature:** Created with an ephemeral in-memory signing key held exclusively by the server process.
- **Payload Hash Integrity:** `action_payload_hash` computed over canonical JSON representation of tool name, operation, and parameters.
- **Process & Attempt Binding:** Bound to specific `task_id`, `attempt_id`, and `approval_id`. Expiring within short time window (default 60s).

### 2.2 Authoritative Approval Manager (`security/approval_manager.py`)
- Records human approval decisions with verified operator identity (`user_id`).
- Atomically binds approval to execution attempt via `claim_approval_for_attempt()`.
- Rejects caller-supplied flags (`confirmed`, `_confirmed`, `approved`).

### 2.3 Tamper-Evident Audit Ledger (`security/audit_ledger.py`)
- Append-only audit trail in SQLite (`approval_audit_log`).
- Cryptographic hash chaining (`prev_entry_hash` -> `entry_hash`) guaranteeing non-repudiation and detecting tampering.

### 2.4 Atomic State Store (`core/task_state_store.py`)
- SQLite transaction isolation (`BEGIN IMMEDIATE`).
- Foreign keys enforced (`PRAGMA foreign_keys = ON`).
- Atomic finalization of execution attempt and approval state (`finalize_execution_and_approval`).

### 2.5 Filesystem Sandbox Guard (`execution/security/path_sanitizer.py`)
- Canonical path resolution protecting workspace boundaries against path traversal attempts (`../` escape sequences, relative path exploits).
- Null-byte injection rejection across all filesystem adapters.
- OS-level system directory shielding (`PROTECTED_SYSTEM_PATHS` defending `Windows`, `System32`, `/etc`, `/usr`).

### 2.6 Declarative Policy Engine (`core/skills/policy_engine.py`)
- Centralized policy enforcement evaluating requests against ordered declarative rules before adapter execution.
- Enforces disabled skill blocks and fine-grained rule conditions.
- Fails closed on unauthorized operations.

---

## 3. Sensitive Execution Lifecycle

```
[AgentHarness]
       │
       ▼
 1. Create Attempt (PREPARING)
       │
       ▼
 2. Check Permission & Dynamic Risk
       │
       ├─► Non-Sensitive ─────────────► Direct Execution (_do_execute)
       │
       ▼ (Sensitive / Confirmation Required)
 3. Is Approved?
       │
       ├─► NO ──► Request Approval (PENDING) ──► Suspend Task (WAITING_FOR_CONFIRMATION)
       │                                                    │
       │                                                    ▼ (User clicks Confirm)
       │                                         Record Decision (APPROVED)
       │                                                    │
       │◄───────────────────────────────────────────────────┘
       │
       ▼ (YES)
 4. Atomic Claim (CLAIMED, claimed_attempt_id=attempt_id)
       │
       ▼
 5. Persist State (CAPABILITY_ISSUED)
       │
       ▼
 6. Issue In-Memory ExecutionCapability
       │
       ▼
 7. Persist State (INVOKING)
       │
       ▼
 8. Tool Execution Boundary (BaseTool.execute)
       │
       ├─► Verify Capability Signature, Expiration, Hash
       │
       ▼
 9. Adapter Execution (_do_execute)
       │
       ▼
 10. Atomic Finalize (Attempt=SUCCESS/FAILED, Approval=CONSUMED)
```

