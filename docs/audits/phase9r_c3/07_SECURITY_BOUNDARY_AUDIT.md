# Phase 9R-C3 Security Boundary Audit

**Phase:** 9R-C3
**Date:** 2026-11-26
**Work Package:** WP7

---

## 1. Scope

This report covers security boundary hardening changes made in Phase 9R-C3:

1. WhatsApp group_jid trust boundary — `security/permission_manager.py`
2. WhatsApp group identity in `evaluate_dynamic_risk()` — `execution/adapters/whatsapp.py`
3. Contract purity invariant for `security/` modules
4. `StepExecutionRequest` metadata guard (documented separately in report 05)

---

## 2. WhatsApp Group Trust Boundary

### 2.1 Problem

Prior to 9R-C3, the `PermissionManager._evaluate_risk("whatsapp_send", ...)` only checked `params.get("is_group")` for group message detection. A caller could bypass group confirmation by omitting `is_group=True` while supplying `group_jid=`.

Similarly, `WhatsAppSendMessageTool.evaluate_dynamic_risk()` only inspected raw caller-supplied parameters. A spoofed resolution path that set `is_group=False` but left `group_jid` populated could bypass the confirmation gate.

### 2.2 Fix: `security/permission_manager.py`

```python
# Added group_jid check independent of is_group flag
has_group_jid = bool(str(params.get("group_jid") or "").strip())
if params.get("is_group") or has_group_jid:
    return PermissionResult(
        is_allowed=True,
        risk=RiskLevel.CONFIRMATION_REQUIRED,
        reason=f"Sending WhatsApp message to group '{contact}' requires user confirmation.",
    )
```

This ensures that any caller-supplied `group_jid` string — even if `is_group` is absent or `False` — triggers `CONFIRMATION_REQUIRED`.

### 2.3 Fix: `execution/adapters/whatsapp.py`

```python
# evaluate_dynamic_risk() now reads from canonically resolved object
resolved_obj = params.get("_resolved_identity") or resolved_identity
if resolved_obj:
    if resolved_obj.group_jid or resolved_obj.is_group:
        return RiskLevel.CONFIRMATION_REQUIRED
# Also preserve existing caller-param check
if params.get("group_jid") or params.get("is_group"):
    return RiskLevel.CONFIRMATION_REQUIRED
```

This double-layer check ensures that even if the caller omits the resolved identity, the existing param check still applies.

---

## 3. Security Module Purity

`security/permission_manager.py` and `security/terminal_policy.py` and `security/approval_manager.py` continue to satisfy the architecture rule: **no imports of `execution/drivers/` or desktop/WhatsApp automation modules**.

The `test_security_boundary_purity_ast` test verifies this. Only two allowed edges exist in the security boundary:
- `security/approval_manager.py` → `execution.tools.registry` (allow-listed)
- `security/approval_manager.py` → `execution.tools.builtins` (allow-listed)

---

## 4. `StepExecutionRequest` Metadata Guard

Documented in [05_EXECUTION_REPORT_HARDENING.md](05_EXECUTION_REPORT_HARDENING.md). Summary:

Forbidden keys: `{bypass_approval, confirmed, _confirmed, approved, is_confirmed, tool_verified, tool_reported_verified}`. ValidationError raised at construction time.

---

## 5. Test Coverage

| Test | File | Status |
|------|------|--------|
| `test_permission_manager_caller_group_jid_triggers_confirmation` | `tests/security/test_phase9r_c3_whatsapp_group_jid.py` | ✅ PASSED |
| `test_permission_manager_resolved_group_jid_overrides_is_group_false` | `tests/security/test_phase9r_c3_whatsapp_group_jid.py` | ✅ PASSED |
| `test_permission_manager_individual_contact_no_group_jid` | `tests/security/test_phase9r_c3_whatsapp_group_jid.py` | ✅ PASSED |
| `test_whatsapp_evaluate_dynamic_risk_resolved_group_object` | `tests/security/test_phase9r_c3_whatsapp_group_jid.py` | ✅ PASSED |
| `test_whatsapp_evaluate_dynamic_risk_caller_group_jid_param` | `tests/security/test_phase9r_c3_whatsapp_group_jid.py` | ✅ PASSED |
| `test_step_execution_request_rejects_tool_verified_in_metadata` | `tests/contracts/test_phase9r_c3_contract_neutrality.py` | ✅ PASSED |
| `test_step_execution_request_rejects_bypass_approval_in_metadata` | `tests/contracts/test_phase9r_c3_contract_neutrality.py` | ✅ PASSED |
| `test_step_execution_request_rejects_confirmed_in_metadata` | `tests/contracts/test_phase9r_c3_contract_neutrality.py` | ✅ PASSED |
| `test_security_boundary_purity_ast` | `tests/architecture/test_architecture_rules.py` | ✅ PASSED (full suite) |

---

## 6. No Regressions in Existing Security Tests

The following existing security test files were not modified but their `BaseTool` imports were updated to `execution.tools.base`:

- `tests/security/test_phase9b_fail_closed_execution.py`
- `tests/security/test_phase9c_security_verification.py`
- `tests/security/test_trusted_approvals_slice1.py`
- `tests/security/test_trusted_approvals_slice2.py`
- `tests/security/test_trusted_approvals_subphase_b.py`
