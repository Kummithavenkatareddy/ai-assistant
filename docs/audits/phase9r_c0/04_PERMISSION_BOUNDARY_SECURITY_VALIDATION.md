# Phase 9R-C0 — Permission Boundary Security Validation (`04_PERMISSION_BOUNDARY_SECURITY_VALIDATION.md`)

**Date:** 2026-11-25  
**Target Modules:** [`security/permission_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py), [`security/terminal_policy.py`](file:///c:/Users/kvred/projects/ai-assistant/security/terminal_policy.py), [`execution/drivers/desktop/terminal_actions.py`](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/desktop/terminal_actions.py)

---

## 1. Vulnerability Remediated

| Aspect | Before (`9R-B` Finding) | After (`9R-C0`) |
|---|---|---|
| **WhatsApp UIA Side Effect** | `PermissionManager._evaluate_risk()` lazily imported `execution.drivers.whatsapp.driver.WhatsAppAutomation` (`L197-220`) and called `wa_auto.resolve_recipient(clean_c)`, focusing/launching Windows WhatsApp Desktop UIA during policy checks. | Removed `WhatsAppAutomation` import and `resolve_recipient()` call completely. Evaluates risk strictly from pure policy rules & pre-resolved metadata. |
| **Terminal Driver Coupling** | `security/permission_manager.py:15` imported `from execution.drivers.desktop import terminal_actions`. | Pure policy constants (`DENYLIST`, `SHELL_ESCAPE_PREFIXES`, `ALLOWLIST`, `RiskLevel`) and `evaluate_risk()` extracted into [`security/terminal_policy.py`](file:///c:/Users/kvred/projects/ai-assistant/security/terminal_policy.py) with `0` subprocess/driver imports; `terminal_actions.py` re-exports from `security.terminal_policy` (no duplicate logic). |
| **Forged / Missing Identity Handling** | Empty/forged caller flags were not checked consistently inside `PermissionManager`; untrusted provenance could slip through if unflagged. | Missing recipient fails closed (`is_allowed=False, RiskLevel.DANGEROUS`); forged override flags (`bypass_permission`, `skip_recipient_check`, `force_safe`, etc.) fail closed (`is_allowed=False`); untrusted provenance (`TOOL`, `WEB_CONTENT`, etc.), unverified bare labels, demo contacts, or `_resolved_identity` mismatches/groups require `CONFIRMATION_REQUIRED`. |

---

## 2. Driver & Subprocess Side-Effect Verification Evidence

1. **Static AST Boundary Verification ([`tests/security/test_permission_boundary_9rc0.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_permission_boundary_9rc0.py)):**
   - AST scan of `security/permission_manager.py` and `security/terminal_policy.py` confirms **0 imports** starting with `execution.`.
2. **Spy-Guarded Policy Execution (`5/5` passed in `test_permission_boundary_9rc0.py`):**
   - `WhatsAppAutomation.__init__` and `WhatsAppAutomation.resolve_recipient` armed to raise `AssertionError` -> **0 invocations** across `whatsapp_send` / `whatsapp.send_message` evaluations.
   - `subprocess.Popen` and `subprocess.run` armed to raise `AssertionError` -> **0 launches** across `git status`, `mkdir`, `rm -rf /`, `powershell -c whoami`, `echo hi && del secret.txt`, and `git push`.
   - Mutated post-approval WhatsApp `canonical_resource_id` (`Rahul` -> `Eve`) and mutated message digest (`Meet at 5` -> `Transfer money now`) raise `ApprovalAttemptBindingMismatchError` inside `ApprovalManager.claim_approval_for_attempt()`.
3. **Live Controlled Probe (`task-785`):**
   - Executed 15 end-to-end scenarios (including 3 real WhatsApp approval flows via REST, WebSocket, and Voice) with `WhatsAppAutomation.resolve_recipient` patched to raise `AssertionError`: completed all 3 approvals & executions with **0 calls** to `resolve_recipient()`.
4. **Compatibility Verification (`task-786` & security suite):**
   - `tests/execution/test_desktop_drivers.py` and `tests/whatsapp/test_whatsapp_desktop_fixes.py` passed (`54 passed` combined with `9R-C0` suites).
