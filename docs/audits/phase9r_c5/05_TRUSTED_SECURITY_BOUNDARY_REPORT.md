# Phase 9R-C5 Trusted Security Boundary Report

**Phase:** 9R-C5.3  

---

## 1. Elimination of `security/` -> `execution/` Coupling

Previously, [security/approval_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py) imported `execution.tools.registry.get_tool_registry` and `execution.tools.builtins.create_default_tool_registry` inside `record_human_decision()` to fill omitted optional schema defaults (e.g., `site="google"`) during argument digest verification. Those two edges kept `security/` coupled to `execution/` and contributed to the 105-module giant dependency cycle.

**Resolution:**
- Added thread-safe callback registration (`register_tool_defaults_resolver`, `get_tool_defaults_resolver`) and constructor dependency injection (`tool_defaults_resolver`) on [ApprovalManager](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py).
- Wired `_resolve_tool_schema_defaults` inside [execution/tools/registry.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/registry.py) on `ToolRegistry.__init__` and `set_tool_registry`, so any runtime or test using `ToolRegistry` supplies schema defaults automatically without `security/` importing `execution/`.
- Emptied `allowed_security_exec_edges = frozenset()` in `test_security_boundary_purity_ast` ([test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py)).
- Removed duplicate unreachable `conn.close()` in `security/approval_manager.py`.

Result: **0** `execution.*` imports across all `security/*.py` modules; the largest AST dependency SCC dropped from **105** to **58** modules (in rule scope).

---

## 2. WhatsApp Identity Precedence & Nested Metadata Safety

1. **Identity Provenance Precedence:**
   Aligned [WhatsAppSendMessageTool._do_execute](file:///c:/Users/kvred/projects/ai-assistant/execution/adapters/whatsapp.py) (`params.get("_resolved_identity") or params.get("pre_resolved_identity")`) with [PermissionManager._evaluate_whatsapp_send_policy](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py) so authoritative `_resolved_identity` always takes precedence over `pre_resolved_identity`. Added an explicit conflict check in `PermissionManager._evaluate_whatsapp_send_policy`: when both keys are supplied and disagree on `is_group` or `group_jid`, evaluation fails safe to `RiskLevel.CONFIRMATION_REQUIRED`.
2. **Nested Depth Fail-Closed Verification:**
   Verified `_find_forbidden_key` in [contracts/agents/execution.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/execution.py) raises `ValueError("Security violation: Nested mapping exceeds security validation depth")` when `depth <= 0`, invoked both on `StepExecutionRequest` validation and re-validated inside `to_tool_call_request()`.

Verified by [test_phase9r_c5_security_boundary.py](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_phase9r_c5_security_boundary.py) (`3 passed`) and probe scenarios `S14`–`S17`.
