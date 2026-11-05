# SAM — Architectural Decision Records (ADR)

**Repository:** `C:\Users\kvred\projects\ai-assistant`  
**Date:** 2026-11-05  

---

## ADR 1: BaseTool Template Method Pattern for Sensitive Execution

### Context
In the legacy codebase, `BaseTool.execute()` was an abstract method directly implemented by subclasses. This allowed callers or adapters to bypass `ToolCallingLayer` and execute sensitive operations without verifying authorization.

### Decision
Implement the Template Method Pattern in `BaseTool`:
1. `BaseTool.execute(params, context, cancellation_token) -> ActionResult` is a concrete method.
2. For sensitive tools (`permission_level >= CONFIRMATION_REQUIRED` or dynamic risk escalation), it verifies that an authentic, unexpired `ExecutionCapability` is provided in `context` or `params`.
3. If verification succeeds (or if the tool is non-sensitive), execution delegates to `_do_execute(params, context, cancellation_token)`.
4. Non-sensitive tools (`READ_ONLY`, `SAFE_WRITE` without dynamic risk) execute without requiring a capability token, preserving backward compatibility.

### Consequences
- Callers cannot bypass authorization by invoking tool adapters directly.
- Over 1,200 existing tests and non-sensitive tools continue functioning without disruption.

---

## ADR 2: Dynamic Risk Escalation in Common Execution Boundary

### Context
Certain tools (e.g., `TerminalExecuteTool`) have a static permission level of `SAFE_WRITE`, but can receive arbitrary commands (e.g., `rm -rf`, `sudo`, destructive scripts) that represent high risk (`CONFIRMATION_REQUIRED` or `DANGEROUS`).

### Decision
Incorporate a dynamic risk hook (`evaluate_dynamic_risk(params) -> RiskLevel`) into `BaseTool`. When evaluating whether an `ExecutionCapability` is required, `BaseTool.execute()` checks both the static `permission_level` and the dynamic risk evaluation. If either indicates confirmation is required, a trusted approval capability is mandatory.

### Consequences
- Dangerous terminal commands cannot bypass approvals under the guise of `SAFE_WRITE`.
- Read-only or safe commands (`git status`, `dir`) execute smoothly.

---

## ADR 3: Atomic Approval Claim and Finalization via TaskStateStore

### Context
Caller-supplied confirmation flags (`confirmed: True`, `_confirmed: True`) permitted replay attacks and parameter tampering. Furthermore, non-atomic approval updates could allow double-execution races.

### Decision
1. Approvals are persisted in `trusted_approvals` with an action payload hash (`SHA-256`) and expiration timestamp.
2. An attempt must be created in `execution_attempts` before capability issuance.
3. The approval is claimed atomically for that specific attempt:
   `UPDATE trusted_approvals SET status='CLAIMED', claimed_attempt_id=? WHERE approval_id=? AND status='APPROVED' AND action_payload_hash=?`
4. Capabilities are signed in-memory using HMAC-SHA256 and bound to the specific `attempt_id`.
5. Upon completion or failure, `TaskStateStore.finalize_execution_and_approval()` updates both the attempt and the approval (marking it `CONSUMED`) in a single SQLite transaction with immediate isolation.

### Consequences
- Eliminates confirmation replay and parameter mutation vulnerabilities.
- Guarantees single-use execution tokens.

---

## ADR 4: Filesystem Sandbox Path Sanitization and Process Tree Termination

### Context
Arbitrary file operations (`FileListTool`, `FileReadTool`, `FileWriteTool`, `FileDeleteTool`) were vulnerable to path traversal attacks (`../`, null-byte injections, absolute path traversals into critical OS directories). Additionally, long-running or stalled terminal child commands could leave zombie processes or unresponsive shells upon timeout or cancellation.

### Decision
1. Implement a centralized `PathSanitizer` in `execution/security/path_sanitizer.py` verifying real canonical paths against allowed root boundaries (`Path.cwd()`, temporary directories), rejecting null bytes, and defending forbidden system paths (`PROTECTED_SYSTEM_PATHS` such as `Windows`, `System32`, `/etc`, `/usr`).
2. Enforce `PathSanitizer` across all filesystem tools prior to any OS filesystem access.
3. Harden terminal process management in `execution/drivers/desktop/terminal_actions.py` with `kill_process_tree` (`taskkill /F /T /PID` on Windows with `stdin=subprocess.DEVNULL` and `proc.kill()`) and bind child process lifecycles to `CancellationToken`.

### Consequences
- Path traversal attacks and system file corruption are blocked deterministically even if capabilities are acquired.
- Child processes are terminated cleanly on cancellation and timeout without resource leaks or Windows IO errors.

---

## ADR 5: Declarative Skills Registry and Deterministic Policy Engine

### Context
SAM required a structured, extensible architecture for defining capabilities (skills) and security boundaries (policies) declaratively, without scattering conditional checks across adapters.

### Decision
1. Define declarative Pydantic schemas (`SkillDefinition`, `PolicyRule`, `PolicyEvaluationResult`) with priority ordering, condition predicates, and deterministic effects (`ALLOW`, `DENY`, `REQUIRE_APPROVAL`).
2. Implement `SkillRegistry` managing built-in skills (`files`, `terminal`, `spotify`, `whatsapp`) and dynamic user-defined skills with enablement lifecycle.
3. Implement `PolicyEngine` evaluating operations deterministically: disabled skills are immediately blocked; highest-priority matching rules take precedence; default policy permits standard execution when no conflicting rule matches.

### Consequences
- Extensible, auditable capability and policy evaluation decoupled from core orchestration and execution logic.
- Consistent governance over all tools and adapters with zero runtime overhead on standard operations.

